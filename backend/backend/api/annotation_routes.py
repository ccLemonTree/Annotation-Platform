"""Scoped annotation versions, review and business history."""
import logging
from uuid import UUID
from datetime import timezone
from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, or_, select, func, true, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db_session as get_db
from models import Annotation, Asset, Project, User, AnnotationEvent
from api.deps import get_current_user
from api.asset_routes import scoped_asset
from schemas.annotation import AnnotationCreate, AnnotationUpdate, AnnotationReview, AnnotationResponse
from schemas.common import PaginatedResponse, PaginationParams
from api.review_claim_routes import router as claims_router, reserve
from schemas.annotation import ReviewResult
from services.project_work import prioritize_review
from services.annotations import last_review, check_decision, undo_review, check_claim, locked_annotation, save_annotation, review, remove
from services.annotation_scope import in_manual_queue, eligible_assets
from services.project_read_counts import project_counts
from services.project_access import project_condition, reviewer_scope, visible_annotation, visible_asset
from typing import Literal
from copy import deepcopy
import httpx
from PIL import Image
from fastapi import HTTPException
from schemas.annotation import CurrentImageAnalysis

router = APIRouter(dependencies=[Depends(get_current_user)])
router.include_router(claims_router)


async def analysis_context(db,asset_id,user_tenant):
    from api.asset_routes import scoped_project
    from services.annotation_scope import require_annotation_asset
    asset=await scoped_asset(db,asset_id,user_tenant)
    project=await scoped_project(db,asset.project_id,user_tenant)
    require_annotation_asset(project,asset)
    return asset,project


@router.get('/assets/{asset_id}/analysis-models')
async def analysis_models(asset_id:UUID,mode:Literal['attributes','description']='attributes',db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    from models import ModelService
    from services.model_inference import reject_offline_model,supports_prompt
    from schemas.model_service import ModelServiceConfig
    from schemas.prompts import ATTRIBUTES_PROMPT
    _,project=await analysis_context(db,asset_id,user.tenant_id)
    schema=(project.label_schema or {}).get('object_attributes') if mode=='attributes' else None
    protocols=('openai_chat',) if schema else ('openai_chat','model_service')
    rows=await db.scalars(select(ModelService).where(ModelService.tenant_id==user.tenant_id,
        ModelService.enabled.is_(True),ModelService.kind=='caption',ModelService.protocol.in_(protocols)).order_by(ModelService.name,ModelService.id))
    result=[]
    for row in rows:
        reason=None
        try:
            reject_offline_model(row)
        except HTTPException as exc:reason=str(exc.detail)
        editable=supports_prompt(row)
        result.append(dict(id=str(row.id),name=row.name,revision=row.revision,unavailable_reason=reason,
            supports_prompt=editable,prompt=(ATTRIBUTES_PROMPT if schema else ModelServiceConfig.model_validate(row).chat_prompts.caption) if editable else ''))
    return result


@router.post('/assets/{asset_id}/analyze')
async def analyze_current_image(asset_id:UUID,request:CurrentImageAnalysis,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    from config.settings import settings
    from services.image_semantics import model_snapshot,caption
    from services.project_work import read_content
    from services.object_attributes import analyze
    from schemas.model_service import ModelServiceConfig
    from services.model_inference import supports_prompt
    tenant_id=user.tenant_id
    asset,project=await analysis_context(db,asset_id,tenant_id)
    snapshot=await model_snapshot(db,tenant_id,request.model_id,'caption')
    if snapshot['revision']!=request.model_revision:raise HTTPException(409,'模型配置已变更，请重新选择模型')
    schema=deepcopy((project.label_schema or {}).get('object_attributes')) if request.mode=='attributes' else None
    if request.attribute_prompt and not schema:raise HTTPException(400,'属性核心提示词仅适用于已配置项目属性的分析模式')
    if snapshot['config']['protocol'] not in (('openai_chat',) if schema else ('openai_chat','model_service')):
        raise HTTPException(400,'请选择支持当前分析内容的视觉模型；JEV请使用目标属性预标注以保留只读概率')
    config=ModelServiceConfig(**snapshot['config'])
    if request.prompt and not supports_prompt(config):raise HTTPException(400,'所选模型不支持自由提示词，请选择OpenAI视觉对话模型')
    if asset.file_size>settings.MAX_UPLOAD_SIZE:raise HTTPException(413,'图片超过单图分析大小限制')
    content_hash=asset.content_hash
    try:content=await read_content(asset)
    except (OSError,ValueError,Image.DecompressionBombError):raise HTTPException(400,'图片文件无法读取，请检查图片后重试') from None
    await db.rollback()
    async with httpx.AsyncClient(timeout=config.timeout_seconds,follow_redirects=False) as client:
        result=dict(attribute_schema=schema,attributes=await analyze(config,content,schema,client,
            prompt=request.prompt,attribute_prompt=request.attribute_prompt)) if schema else dict(description=await caption(config,content,request.prompt,client))
    asset,project=await analysis_context(db,asset_id,tenant_id)
    if asset.content_hash!=content_hash or request.mode=='attributes' and (project.label_schema or {}).get('object_attributes')!=schema:
        raise HTTPException(409,'分析期间图片或项目属性已变更，请重新分析')
    if await model_snapshot(db,tenant_id,request.model_id,'caption')!=snapshot:
        raise HTTPException(409,'分析期间模型配置已变更，请重新分析')
    return dict(asset_id=str(asset_id),model_id=snapshot['id'],model_revision=snapshot['revision'],**result)

async def scoped_annotation(db, annotation_id, tenant_id):
    from fastapi import HTTPException
    result = await db.scalar(select(Annotation).join(Project,Annotation.project_id==Project.id).where(
        Annotation.id == annotation_id, Project.tenant_id == tenant_id,project_condition(db),
        visible_annotation(db), visible_asset(db, Annotation.asset_id)))
    if result is None:
        raise HTTPException(404, '标注不存在')
    return result

async def _annotation_page(db, matches, pagination, after_id, reverse_total=None):
    order = (Annotation.created_at.desc(), Annotation.version.desc(), Annotation.id)
    skip, size = pagination.skip, pagination.limit
    if after_id and skip:
        # A reviewed or removed anchor may no longer match. Fall back to the requested page.
        anchor = (await db.execute(matches.where(Annotation.id == after_id))).first()
        if anchor:
            # Imported rows often share the same timestamp and version. Seek directly in the id range.
            same = matches.where(Annotation.created_at == anchor.created_at, Annotation.version == anchor.version,
                                 Annotation.id > anchor.id)
            ids = list(await db.scalars(same.order_by(*order).limit(size)))
            if len(ids) < size:
                older = matches.where(tuple_(Annotation.created_at, Annotation.version) <
                                      tuple_(anchor.created_at, anchor.version))
                ids.extend(await db.scalars(older.order_by(*order).limit(size - len(ids))))
            if ids:
                return matches.where(Annotation.id.in_(ids)).limit(size)
    if reverse_total is not None:
        # Only an uncached count is safe for computing an offset from the end.
        size = min(size, reverse_total - skip)
        if size <= 0:
            return matches.limit(0)
        skip = reverse_total - skip - size
        order = (Annotation.created_at, Annotation.version, Annotation.id.desc())
    return matches.order_by(*order).offset(skip).limit(size)


def _box_count(db):
    data = Annotation.annotation_data
    if db.bind.dialect.name == 'sqlite':
        return case((func.json_type(data, '$.boxes') == 'array', func.json_array_length(data, '$.boxes')))
    boxes = data['boxes']
    return case((func.jsonb_typeof(boxes) == 'array', func.jsonb_array_length(boxes)))


@router.get('', response_model=PaginatedResponse[AnnotationResponse])
async def list_annotations(asset_id: UUID | None = None, project_id: UUID | None = None,
    reviewer_id: int | None = Query(None, gt=0),
    review_status: str | None = Query(None, pattern='^(pending|approved|rejected)$'),
    q: str | None = Query(None, max_length=255),
    label: str | None = Query(None, min_length=1, max_length=100),
    annotation_source: str | None = Query(None, max_length=50),
    latest_only: bool = True, pagination: PaginationParams = Depends(),
    summary_only: bool = False, after_id: UUID | None = None,
    scope:Literal['all','annotation']='all',
    kind:Literal['detection','image','all']='all',
    ai_pending:bool=False,
    work_job_id:UUID|None=None,image_kind:Literal['all','originals','crops']='all',
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    conditions = [Project.tenant_id == current_user.tenant_id,project_condition(db)]
    reviewer = reviewer_scope(db, reviewer_id)
    if reviewer is not None and (reviewer_id is not None or review_status in ('approved', 'rejected')):
        conditions.append(Annotation.reviewer_id == reviewer)
    else:
        conditions.append(visible_annotation(db))
    if not latest_only:
        conditions.append(visible_asset(db, Annotation.asset_id))
    project=None
    if project_id:
        from api.asset_routes import scoped_project
        project=await scoped_project(db,project_id,current_user.tenant_id)
    if asset_id:await scoped_asset(db,asset_id,current_user.tenant_id)
    if asset_id: conditions.append(Annotation.asset_id == asset_id)
    if project_id: conditions.append(Annotation.project_id == project_id)
    if scope=='annotation':conditions.append(in_manual_queue(Annotation.asset_id))
    if project is not None and scope=='annotation':
        project_format=Annotation.has_project_format(project.task_type)
        if not review_status and not ai_pending and kind=='all' and ((label and label.strip()) or annotation_source=='import_json'):
            conditions.append(or_(project_format,Annotation.annotation_data['import_source']['source'].as_string()=='json_labels'))
        else:
            kind='detection' if project.task_type=='detection' else 'image'
            conditions.append(project_format)
    elif kind!='all':conditions.append(Annotation.has_kind(kind))
    if work_job_id or image_kind!='all':
        if not project:raise HTTPException(422,'按批次或图片类型筛选时需要选择项目')
        from services.project_workflow import dataset_scope
        conditions.extend(await dataset_scope(db,project,work_job_id,image_kind,pending_review=review_status=='pending'))
    needs_asset_filter = bool(
        (q and q.strip())
        or (project and (work_job_id or image_kind!='all' or scope=='annotation' and (project.label_schema or {}).get('annotation_scope')=='crops'))
    )
    if project and scope=='annotation' and (work_job_id or image_kind!='all' or (project.label_schema or {}).get('annotation_scope')=='crops'):
        conditions.append(eligible_assets(project))
    if q and q.strip():
        conditions.append(Asset.original_name.icontains(q.strip(), autoescape=True))
    if label and label.strip():
        from services.image_library import annotation_label_condition
        conditions.append(annotation_label_condition(db, label.strip()))
    if annotation_source and annotation_source.strip():
        conditions.append(Annotation.annotation_source == annotation_source.strip())
    if review_status:
        state=Annotation.review_status if kind=='all' else Annotation.status_for_query(kind)
        conditions.append(state==review_status)
    if ai_pending and kind!='image':conditions.append(Annotation.ai_pending())
    if latest_only: conditions.append((Annotation.is_latest == true()))
    matches = select(Annotation.id, Annotation.created_at, Annotation.version).join(
        Project, Annotation.project_id == Project.id).where(*conditions)
    if needs_asset_filter:
        matches = matches.outerjoin(Asset, Asset.id == Annotation.asset_id)
    count_query = matches.with_only_columns(func.count(Annotation.id))
    total = None
    if project and latest_only and not asset_id and not after_id and pagination.skip > project.total_assets // 2:
        total = await db.scalar(count_query)
    # Apply access filters, sorting and pagination before fetching names or large JSON payloads.
    if latest_only and review_status in ('approved','rejected'):
        matches = matches.add_columns(Annotation.review_time().label('review_time'), Annotation.asset_id)
        skip = pagination.skip
        if after_id and skip:
            anchor = (await db.execute(matches.where(Annotation.id == after_id))).first()
            if anchor:
                matches = matches.where(tuple_(Annotation.review_time(), Annotation.asset_id) <
                                        tuple_(anchor.review_time, anchor.asset_id))
                skip = 0
        page = matches.order_by(Annotation.review_time().desc(), Annotation.asset_id.desc()).offset(skip).limit(pagination.limit).subquery()
        order = (page.c.review_time.desc(), page.c.asset_id.desc())
    else:
        page = (await _annotation_page(db, matches, pagination, after_id, total)).subquery()
        order = (page.c.created_at.desc(), page.c.version.desc(), page.c.id)
    history = summary_only and asset_id is not None and not latest_only
    compact = summary_only and not history and project is not None and project.task_type == 'detection'
    columns = list(Annotation.__table__.columns)
    if history or compact:
        columns.remove(Annotation.__table__.c.annotation_data)
    if compact:
        columns.extend([_box_count(db).label('box_count'), Annotation.annotation_data['skipped'].as_boolean().label('skipped')])
    query = (select(*columns, Asset.original_name.label('asset_original_name'), Asset.source_type.label('asset_source_type'))
        .select_from(page).join(Annotation, Annotation.id == page.c.id)
        .outerjoin(Asset, Asset.id == Annotation.asset_id)
        .order_by(*order))
    items = []
    for row in (await db.execute(query)).mappings():
        if history:
            row = dict(row, annotation_data={})
        elif compact:
            data = {'box_count': row.box_count} if row.box_count is not None else {}
            if row.skipped:
                data['skipped'] = True
            row = dict(row, annotation_data=data)
        items.append(AnnotationResponse.model_validate(row))
    end = pagination.skip + len(items)
    if total is None:
        if (len(items) < pagination.limit and (items or not pagination.skip)) or (asset_id and latest_only and not pagination.skip):
            total = end
        elif project is not None and not asset_id:
            key = ('annotations', current_user.role, reviewer, reviewer_id, scope, kind, review_status, latest_only, ai_pending,
                   work_job_id, image_kind, q, label, annotation_source)
            total, = await project_counts(db, project, key, count_query)
            total = max(total, end if items else 0)
        else:
            total = await db.scalar(count_query) or 0
    return PaginatedResponse(items=items, total=total, page=pagination.page, page_size=pagination.page_size)

@router.get('/review/last')
async def recent_decision(project_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    from api.asset_routes import scoped_project
    await scoped_project(db, project_id, user.tenant_id)
    event = await last_review(db, project_id, user.id)
    if not event or event.action == 'undo_review' or not event.detail.get('undo_state'):
        return None
    asset = await scoped_asset(db, event.asset_id, user.tenant_id)
    annotation = await db.scalar(select(Annotation).where(Annotation.asset_id == asset.id, Annotation.is_latest))
    check_decision(event, annotation, user.id)
    before = event.detail['undo_state']
    return dict(event_id=event.id, annotation_id=annotation.id, asset_id=asset.id, name=asset.original_name,
                action=event.action, reviewed_at=annotation.reviewed_at.replace(tzinfo=timezone.utc),
                restore=(before['by_kind'] or {}).get(event.detail.get('kind'), before['status']) or 'pending')


@router.post('/{annotation_id}/undo-review', response_model=AnnotationResponse)
async def undo_last_review(annotation_id: UUID, event_id: UUID, db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_user)):
    annotation, asset = await locked_annotation(db, annotation_id, user.tenant_id)
    await undo_review(db, annotation, asset, user.id, event_id)
    result = AnnotationResponse.model_validate(annotation)
    await db.commit()
    return result


@router.get('/assets/{asset_id}/events')
async def annotation_events(asset_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await scoped_asset(db, asset_id, user.tenant_id)
    conditions = [AnnotationEvent.asset_id == asset_id]
    if user.role != "admin":
        conditions.append(AnnotationEvent.user_id == user.id)
    events = await db.execute(
        select(AnnotationEvent, User.username)
        .outerjoin(User, (User.id == AnnotationEvent.user_id) & (User.tenant_id == user.tenant_id))
        .where(*conditions)
        .order_by(AnnotationEvent.created_at.desc(), AnnotationEvent.id)
    )
    return [dict(id=str(e.id), user_id=e.user_id, username=username, action=e.action,
                 detail={k:v for k,v in e.detail.items() if k != "undo_state"}, created_at=e.created_at.replace(tzinfo=timezone.utc))
            for e, username in events]

@router.post('', response_model=AnnotationResponse, status_code=201)
async def create_annotation(annotation_data: AnnotationCreate, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    asset = await scoped_asset(db, annotation_data.asset_id, current_user.tenant_id, for_update=True)
    await check_claim(db, asset.id, current_user.id, annotation_data.claim_token)
    data=annotation_data.annotation_data
    kind=annotation_data.kind or ('detection' if 'boxes' in data else 'image')
    annotation = await save_annotation(db, asset, data, annotation_data.base_version, current_user.id,
                                       kind=kind,work_session=annotation_data.work_session)
    await db.commit()
    await db.refresh(annotation)
    return annotation

@router.get('/{annotation_id}', response_model=AnnotationResponse)
async def get_annotation(annotation_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    return await scoped_annotation(db, annotation_id, current_user.tenant_id)

@router.put('/{annotation_id}', response_model=AnnotationResponse)
async def update_annotation(annotation_id: UUID, annotation_data: AnnotationUpdate,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    previous, asset = await locked_annotation(db, annotation_id, current_user.tenant_id)
    await check_claim(db, asset.id, current_user.id, annotation_data.claim_token)
    data=annotation_data.annotation_data
    kind=annotation_data.kind or ('detection' if 'boxes' in data else 'image')
    if annotation_data.expected_status and previous.status_for(kind) != annotation_data.expected_status:
        raise HTTPException(409, '审核状态已变化，请重新加载最新标注')
    annotation = await save_annotation(db, asset, data, annotation_data.base_version, current_user.id,
                                       kind=kind,work_session=annotation_data.work_session)
    await db.commit()
    await db.refresh(annotation)
    return annotation

@router.delete('/{annotation_id}', status_code=204)
async def delete_annotation(annotation_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    annotation, asset = await locked_annotation(db, annotation_id, current_user.tenant_id)
    await check_claim(db, asset.id, current_user.id)
    await remove(db, annotation, asset, current_user.id)
    await db.commit()

@router.post('/{annotation_id}/review', response_model=ReviewResult, response_model_exclude_unset=True)
async def review_annotation(annotation_id: UUID, review_data: AnnotationReview,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    annotation, asset = await locked_annotation(db, annotation_id, current_user.tenant_id)
    queue = review_data.next_queue
    if queue and (not review_data.claim_token or queue.project_id != asset.project_id):
        raise HTTPException(400, '连续审核必须使用当前项目的领取凭证')
    prioritize_review()
    if (queue or review_data.pending_only) and annotation.status_for(review_data.kind) != 'pending':
        raise HTTPException(409, '此标注已审核，请刷新待审核列表')
    await review(db, annotation, asset, review_data.approved, review_data.review_comment, current_user.id,kind=review_data.kind,
                 claim_token=review_data.claim_token,expected_status=review_data.expected_status,
                 work_session=review_data.work_session, undoable=True)
    result = ReviewResult.model_validate(annotation)
    await db.commit()
    if queue:
        # The decision is durable; a failed hand-off must only retry acquisition.
        try:
            result.next_claim = await reserve(db, current_user, queue, with_history=True)
        except Exception as exc:
            await db.rollback()
            logging.getLogger(__name__).warning('Next review reservation failed (%s)', type(exc).__name__)
    return result
