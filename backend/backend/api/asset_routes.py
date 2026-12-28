"""Asset CRUD and image uploads through the shared storage backend."""
import asyncio
import hashlib
import logging
from collections import OrderedDict
from contextlib import nullcontext
from services.project_read_counts import count_lock
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from uuid import UUID
from typing import Annotated, Literal
from schemas.project_work import AnnotationFilter, KeypointStatus
from services.annotation_inputs import annotation_conditions
from time import monotonic
from services.annotation_scope import in_manual_queue, eligible_assets,require_annotation_asset
from services.project_access import project_condition, reviewer_scope, visible_asset, visible_annotation
from services.scene_categories import scene_result_status

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status, Response, Request
from fastapi.responses import FileResponse, StreamingResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import tuple_, and_, select, update, func, case, cast, or_, String, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from api.deps import get_current_user, get_tenant_id
from config.settings import settings
from database import get_db_session as get_db
from models import Asset, Project, User, Annotation, LibraryImage
from models.image_collection import ImageCollection,ImageCollectionMember
from services.image_library import register_image, attach_images, get_collection, assign_collection,image_scene_condition,id_in_condition
from schemas.asset import AssetPage, AssetResponse, AssetUploadResponse
from schemas.common import PaginationParams
from schemas.object_attributes import AttributeFilters
from services.storage import get_storage, LocalStorage

router = APIRouter()
ASSET_ORDER = (Asset.created_at.desc(), Asset.id.desc())


def ordered_assets(statement, review_status):
    if review_status in ('approved', 'rejected'):
        latest = aliased(Annotation)
        return statement.join(latest, and_(latest.asset_id == Asset.id, latest.is_latest)).order_by(
            latest.review_time().desc(), Asset.id.desc())
    return statement.order_by(*ASSET_ORDER)


ASSET_TOTAL_TTL = 15
ASSET_TOTAL_CACHE_SIZE = 256
_asset_totals = OrderedDict()
IMAGE_TYPES = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"),
               "BMP": ("bmp", "image/bmp"), "WEBP": ("webp", "image/webp")}

def calculate_file_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()

async def scoped_project(db, project_id, tenant_id, for_update=False):
    query = select(Project).where(Project.id == project_id, Project.tenant_id == tenant_id,project_condition(db))
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project

async def scoped_asset(db, asset_id, tenant_id, for_update=False):
    query = select(Asset).join(Project).where(Asset.id == asset_id, Project.tenant_id == tenant_id,project_condition(db),visible_asset(db))
    if for_update:
        query = query.with_for_update(of=Asset)
    result = await db.execute(query)
    asset = result.scalar_one_or_none()
    if asset is None:
        raise HTTPException(status_code=404, detail="资产不存在")
    return asset

def upload_response(asset):
    return AssetUploadResponse(asset_id=asset.id, original_name=asset.original_name,
                               blob_path=asset.blob_path, file_size=asset.file_size)

async def validate_image_upload(file):
    name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not name or len(name) > 255 or Path(name).suffix.lower() not in (".jpg", ".jpeg", ".png", ".bmp", ".webp"):
        raise HTTPException(status_code=400, detail="请选择有效的jpg/png/bmp/webp图片")
    content = await file.read(settings.MAX_UPLOAD_SIZE + 1)
    if len(content) > settings.MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="图片超过上传大小限制")
    return await asyncio.to_thread(validate_image_bytes, name, content)

def validate_image_bytes(name, content):
    try:
        with Image.open(BytesIO(content)) as image:
            width, height, image_format = image.width, image.height, image.format
            if Image.MAX_IMAGE_PIXELS is not None and width * height > Image.MAX_IMAGE_PIXELS:
                raise Image.DecompressionBombError("Image exceeds the pixel limit")
            image.verify()
        with Image.open(BytesIO(content)) as image:
            image.load()
        if image_format not in IMAGE_TYPES:
            raise ValueError("Unsupported image format")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise HTTPException(status_code=400, detail="图片无效、损坏或分辨率过大")

    digest = calculate_file_hash(content)
    return content, dict(original_name=name, content_hash=digest, file_size=len(content),
        width=width, height=height, format=image_format, source_type='upload')

async def read_upload(file, min_long_edge=0):
    content, values = await validate_image_upload(file)
    from services.image_ingest import check_resolution
    check_resolution(values['width'],values['height'],min_long_edge)
    digest, image_format = values['content_hash'], values['format']
    key = f"images/{digest[:2]}/{digest}.{IMAGE_TYPES[image_format][0]}"
    storage = get_storage()
    if not await storage.file_exists(key):
        await storage.save_file(BytesIO(content), key)
    return dict(**values, blob_path=key)

async def register_upload(file, project_id, db, skip_filtered=False):
    project = await db.get(Project, project_id)
    from services.image_ingest import get_config,ResolutionFiltered
    group=await get_collection(db,project.tenant_id,project.project_name)
    config,_=await get_config(db,project.tenant_id,group.id)
    try:
        values=await read_upload(file,config.min_long_edge)
    except ResolutionFiltered as exc:
        if skip_filtered:return None
        raise HTTPException(422,str(exc))
    image = await register_image(db, project.tenant_id, values)
    await assign_collection(db,project.tenant_id,[image.id],group.name)
    assets, _ = await attach_images(db, project_id, project.tenant_id, [image.id])
    return assets[0]

@router.post("/upload", response_model=AssetUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_asset(project_id: UUID = Query(...), file: UploadFile = File(...),
                       tenant_id: int = Depends(get_tenant_id), db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(get_current_user)):
    await scoped_project(db, project_id, tenant_id)
    asset = await register_upload(file, project_id, db)
    await db.commit()
    return upload_response(asset)

@router.post("/batch-upload", response_model=list[AssetUploadResponse], status_code=status.HTTP_201_CREATED)
async def batch_upload_assets(response:Response,project_id: UUID = Query(...), files: list[UploadFile] = File(...),
                             tenant_id: int = Depends(get_tenant_id), db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(get_current_user)):
    await scoped_project(db, project_id, tenant_id)
    if not files:
        raise HTTPException(status_code=400, detail="请选择图片")
    assets=[];skipped=0
    for file in files:
        asset=await register_upload(file,project_id,db,skip_filtered=True)
        if asset is None:skipped+=1
        else:assets.append(upload_response(asset))
    response.headers['X-Images-Skipped']=str(skipped)
    await db.commit()
    return assets

def collection_key(value):
    return func.replace(cast(value,String),'-','')


async def asset_conditions(db,project,scope,image_kind,annotation_status=None,label=None,q=None,review_status=None,collection_id=None,*,reviewer_id=None,scene=None,attributes=None,crop_depth=None,crop_job_id=None,work_job_id=None,platform_name=None,device_name=None,include_source_collections=False,annotation_kind=None,annotation_source=None,ai_pending=False,crop_label=None,annotation_filter:AnnotationFilter='all',keypoint_status:KeypointStatus='all',seek=False):
    conditions = [Asset.project_id == project.id]
    reviewer = reviewer_scope(db, reviewer_id)
    filter_latest = bool(review_status or ai_pending or annotation_source or reviewer_id is not None)
    if not filter_latest and reviewer_scope(db) is not None:
        conditions.append(visible_asset(db))
    if crop_job_id is not None or work_job_id is not None:
        from services.project_workflow import result_job,output_ids
        job=await result_job(db,project,crop_job_id or work_job_id,crop_only=crop_job_id is not None)
        outputs=output_ids(db,job,pending_review=review_status=='pending')
        if seek and job.operation in ('preannotate','preannotate_keypoints','plate_ocr'):
            from models import ProjectWorkItem
            # Keep LIMIT 1 lookups on the (job_id, asset_id) index instead of joining the entire batch.
            outputs=outputs.where(ProjectWorkItem.asset_id==Asset.id).correlate(Asset).offset(0)
            conditions.append(outputs.exists())
        else:
            conditions.append(Asset.id.in_(outputs))
    if platform_name is not None or device_name:
        from services.image_library import image_source_condition
        conditions.append(image_source_condition(db,platform_name,device_name,Asset.device_info))
    if crop_depth is not None:
        depth=case((Asset.source_type=='model_crop',func.coalesce(Asset.device_info['crop']['depth'].as_integer(),1)),else_=0)
        conditions.append(depth==crop_depth)
    if scope=='annotation':conditions.extend([eligible_assets(project),in_manual_queue()])
    if image_kind!='all':conditions.append(Asset.source_type=='model_crop' if image_kind=='crops' else Asset.source_type!='model_crop')
    if crop_label:
        categories={label.lower().removeprefix('sam3_') for label in crop_label}
        label_value=func.lower(Asset.device_info['crop']['box']['label'].as_string())
        conditions.extend([Asset.source_type=='model_crop',label_value.in_(categories|{'sam3_'+label for label in categories})])
    if collection_id:
        members=select(ImageCollectionMember.image_id).join(ImageCollection,ImageCollection.id==ImageCollectionMember.collection_id).where(
            ImageCollectionMember.collection_id==collection_id,ImageCollection.tenant_id==project.tenant_id)
        direct=Asset.image_id.in_(members)
        if include_source_collections and image_kind!='originals':
            sources=members.with_only_columns(collection_key(ImageCollectionMember.image_id)).union_all(
                select(collection_key(Asset.id)).where(Asset.project_id==project.id,Asset.source_type!='model_crop',direct))
            direct=or_(direct,(Asset.source_type=='model_crop') & collection_key(
                Asset.device_info['parent_image_id'].as_string()).in_(sources))
        conditions.append(direct)
    if q and q.strip():conditions.append(Asset.original_name.icontains(q.strip(),autoescape=True))
    if scene:conditions.append(Asset.image_id.in_(select(LibraryImage.id).where(
        LibraryImage.tenant_id==project.tenant_id,await image_scene_condition(db,scene,project.tenant_id,collection_id))))
    if annotation_status:
        if annotation_status not in ("pending", "annotating", "completed", "reviewed"):
            raise HTTPException(status_code=400, detail="无效标注状态")
        conditions.append(Asset.annotation_status == annotation_status)
    conditions.extend(annotation_conditions(db,project,annotation_filter,label,keypoint_status))
    if filter_latest:
        latest=select(1).where(Annotation.project_id==project.id,Annotation.asset_id==Asset.id,Annotation.is_latest)
        pg_detection=annotation_kind=='detection' and db.get_bind().dialect.name=='postgresql'
        if pg_detection:
            # Test presence without serializing every box and keypoint as text for queue counts.
            latest=latest.where(func.jsonb_typeof(Annotation.annotation_data['boxes'])!='null')
        elif annotation_kind:
            latest=latest.where(Annotation.has_kind(annotation_kind))
        if review_status:
            state=Annotation.status_for_query(annotation_kind) if annotation_kind else Annotation.review_status
            # Match ix_annotations_project_review_detection without a VARCHAR cast.
            if pg_detection:
                state=func.coalesce(Annotation.review_by_kind['detection'].astext,Annotation.review_status)
            latest=latest.where(state==review_status)
        if reviewer is not None and (reviewer_id is not None or review_status in ('approved', 'rejected')):
            latest = latest.where(Annotation.reviewer_id == reviewer)
        else:
            latest = latest.where(visible_annotation(db))
        if annotation_source:latest=latest.where(Annotation.annotation_source==annotation_source)
        if ai_pending:latest=latest.where(Annotation.ai_pending())
        # Preserve the ordered index scan when asking for only the next matching asset.
        conditions.append((latest.offset(0) if seek else latest).exists())
    if attributes and (attributes.attribute_key or attributes.attribute_value is not None or attributes.attribute_state!='all'):
        from services.object_attributes import attribute_query
        query=attribute_query(project,**attributes.model_dump(exclude={'review_status'}))
        conditions.append(Asset.id.in_(query.with_only_columns(Asset.id).correlate(None)))
    return conditions

async def asset_responses(db,assets,tenant_id):
    ids={asset.image_id for asset in assets if asset.image_id is not None}
    images={image.id:image for image in (await db.scalars(select(LibraryImage).where(
        LibraryImage.tenant_id==tenant_id,LibraryImage.id.in_(ids)))).all()} if ids else {}
    result=[]
    for asset in assets:
        image=images.get(asset.image_id)
        scene={key:getattr(image,key) for key in ('scene_labels','scene_status','scene_error','scene_metadata')} if image else {}
        if image:scene['scene_status']=scene_result_status(image.scene_status,image.scene_labels)
        result.append(AssetResponse.model_validate(asset).model_copy(update=scene))
    return result

@router.get("", response_model=AssetPage)
async def list_assets(response:Response,project_id: UUID = Query(...), annotation_status: str | None = Query(None),
                      include_total: bool = Query(True, description="仅定位图片时可关闭，total 返回 null"),
                      label: str | None = Query(None,min_length=1,max_length=100),
                      crop_label: list[Annotated[str,StringConstraints(min_length=1,max_length=200)]] | None = Query(None),
                      q: str | None = Query(None,max_length=255),
                      collection_id:UUID|None=None,
                      scene:str|None=Query(None,min_length=1,max_length=60),
                      review_status:Literal['pending','approved','rejected']|None=None, reviewer_id:int|None=Query(None,gt=0),
                      annotation_kind:Literal['detection','image']|None=None,annotation_source:Annotated[str|None,Query(max_length=50)]=None,ai_pending:bool=False,annotation_filter:AnnotationFilter='all',keypoint_status:KeypointStatus='all',
                      attributes:AttributeFilters=Depends(),crop_depth:int|None=Query(None,ge=0),crop_job_id:UUID|None=None,work_job_id:UUID|None=None,
                      platform_name:str|None=Query(None,max_length=200),device_name:str|None=Query(None,max_length=200),
                      scope:Literal['all','annotation']='all',image_kind:Literal['all','originals','crops']='all',
                      pagination: PaginationParams = Depends(), tenant_id: int = Depends(get_tenant_id),
                      db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    project=await scoped_project(db, project_id, tenant_id)
    conditions=await asset_conditions(db,project,scope,image_kind,annotation_status,label,q,review_status,collection_id,reviewer_id=reviewer_id,scene=scene,attributes=attributes,crop_depth=crop_depth,crop_job_id=crop_job_id,work_job_id=work_job_id,platform_name=platform_name,device_name=device_name,include_source_collections=scope=='annotation',annotation_kind=annotation_kind,annotation_source=annotation_source,ai_pending=ai_pending,crop_label=crop_label,annotation_filter=annotation_filter,keypoint_status=keypoint_status)
    if crop_label:response.headers['X-Asset-Crop-Label-Filter']='1'
    if crop_job_id is not None:response.headers['X-Asset-Crop-Batch-Filter']='1'
    if work_job_id is not None:response.headers['X-Asset-Work-Filter']='1'
    if platform_name is not None or device_name:response.headers['X-Asset-Source-Filter']='1'
    if crop_depth is not None:response.headers['X-Asset-Crop-Depth-Filter']='1'
    if attributes.attribute_key:response.headers['X-Asset-Attribute-Filter']='1'
    if label:response.headers['X-Annotation-Label-Filter']='1'
    if annotation_source:response.headers['X-Annotation-Source-Filter']='1'
    if q:response.headers['X-Asset-Filename-Filter']='1'
    if annotation_filter!='all':response.headers['X-Annotation-Input-Filter']='1'
    if review_status:response.headers['X-Annotation-Review-Filter']='1'
    if collection_id:response.headers['X-Asset-Collection-Filter']='1'
    if scene:response.headers['X-Asset-Scene-Filter']='1'
    result = await db.execute(ordered_assets(select(Asset).where(*conditions), review_status)
                              .offset(pagination.skip).limit(pagination.limit))
    assets = result.scalars().all()
    end = pagination.skip + len(assets)
    if not include_total:
        total = None
    elif len(assets) < pagination.limit and (assets or not pagination.skip):
        total = end
    else:
        simple = scope == 'all' and len(conditions) == (1 if image_kind == 'all' else 2)
        # shortcut: project counters invalidate normal writes; out-of-band writes expire in 15 seconds.
        key = (db.get_bind(), tenant_id, project_id, image_kind)
        version = (project.total_assets, project.updated_at)
        async with count_lock(key) if simple else nullcontext():
            now = monotonic()
            cached = _asset_totals.get(key) if simple else None
            if cached and cached[0] == version and now < cached[1] and (not assets or cached[2] >= end):
                total = cached[2]
                _asset_totals.move_to_end(key)
            else:
                total = await db.scalar(select(func.count()).select_from(Asset).where(*conditions))
                if simple:
                    _asset_totals[key] = (version, monotonic() + ASSET_TOTAL_TTL, total)
                    _asset_totals.move_to_end(key)
                    if len(_asset_totals) > ASSET_TOTAL_CACHE_SIZE:
                        _asset_totals.popitem(last=False)
    return AssetPage(items=await asset_responses(db,assets,tenant_id), total=total, page=pagination.page, page_size=pagination.page_size)

class AssetSelection(AttributeFilters):
    reviewer_id: int | None = Field(None, gt=0)
    project_id: UUID
    scope: Literal['all','annotation']='all'
    image_kind: Literal['all','originals','crops']='all'
    annotation_source: str | None = Field(None,max_length=50)
    annotation_filter: AnnotationFilter='all'
    keypoint_status: KeypointStatus='all'
    q: str | None = Field(None,max_length=255)
    collection_id: UUID | None = None
    scene: str | None = Field(None,min_length=1,max_length=60)
    crop_depth: int | None = Field(None,ge=0)
    crop_job_id: UUID | None = None
    work_job_id: UUID | None = None
    platform_name: str | None = Field(None,max_length=200)
    device_name: str | None = Field(None,max_length=200)
    annotation_status: str | None = None
    label: str | None = Field(None,min_length=1,max_length=100)
    preview: bool = False
    keep_ids: list[UUID] = Field(default_factory=list,max_length=100)


class SelectionConfirmation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preview_token: str = Field(pattern=r'^[0-9a-f]{64}$')


async def selection_scope(request:Request,response:Response,filters:Annotated[AssetSelection,Query()],
                          db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    if filters.preview or request.method=='POST':
        if any(name not in AssetSelection.model_fields or (name!='keep_ids' and len(request.query_params.getlist(name))!=1)
               for name in request.query_params):
            raise HTTPException(422,'筛选条件重复或不受支持，请刷新页面后重试')
        if filters.crop_job_id and filters.work_job_id:
            raise HTTPException(422,'不能同时指定切图批次和处理批次')
    project=await scoped_project(db,filters.project_id,user.tenant_id)
    if filters.annotation_source:response.headers['X-Annotation-Source-Filter']='1'
    if filters.q:response.headers['X-Asset-Filename-Filter']='1'
    if filters.label:response.headers['X-Annotation-Label-Filter']='1'
    if filters.annotation_filter!='all':response.headers['X-Annotation-Input-Filter']='1'
    if filters.review_status:response.headers['X-Annotation-Review-Filter']='1'
    if filters.collection_id:response.headers['X-Asset-Collection-Filter']='1'
    if filters.scene:response.headers['X-Asset-Scene-Filter']='1'
    if filters.crop_job_id is not None:response.headers['X-Asset-Crop-Batch-Filter']='1'
    if filters.work_job_id is not None:response.headers['X-Asset-Work-Filter']='1'
    if filters.platform_name is not None or filters.device_name:response.headers['X-Asset-Source-Filter']='1'
    if filters.crop_depth is not None:response.headers['X-Asset-Crop-Depth-Filter']='1'
    if filters.attribute_key:response.headers['X-Asset-Attribute-Filter']='1'
    conditions=await asset_conditions(db,project,attributes=AttributeFilters(**filters.model_dump()),
        include_source_collections=filters.scope=='annotation',
        **filters.model_dump(exclude={'project_id','preview','keep_ids','attribute_key','attribute_value','attribute_state'}))
    if filters.keep_ids:
        conditions.append(Asset.id.not_in(filters.keep_ids))
        response.headers['X-Asset-Keep-Filter']='1'
    return filters,conditions


async def _selection_snapshot(db,user,filters,conditions,*,lock=False):
    digest=hashlib.sha256(f'{user.tenant_id}:{user.id}:'.encode())
    digest.update(filters.model_dump_json(exclude={'preview'}).encode())
    base=select(Asset.id).where(*conditions).order_by(Asset.id)
    ids=[]
    if lock:
        # Re-read the selection after waiting for any pending editor to commit.
        ids=list(await db.scalars(base.with_for_update(of=Asset)))
    latest=aliased(Annotation)
    # Stream unambiguous text in key order without decoding every UUID and JSON document in Python.
    array=func.json_array if db.bind.dialect.name=='sqlite' else func.json_build_array
    entry=cast(array(Asset.id,Asset.content_hash,latest.id,latest.review_status,latest.review_by_kind),String)
    query=base.outerjoin(latest,(latest.asset_id==Asset.id)&(latest.is_latest==true())).with_only_columns(entry)
    count=0
    if lock:
        async for batch in (await db.stream(query.add_columns(Asset.id))).partitions(2000):
            if ids[count:count+len(batch)]!=[row[1] for row in batch]:
                raise HTTPException(409,'筛选范围已变化，本次未删除任何图片，请重新预览')
            count+=len(batch)
            digest.update(''.join(row[0] for row in batch).encode())
        if count!=len(ids):
            raise HTTPException(409,'筛选范围已变化，本次未删除任何图片，请重新预览')
    else:
        async for batch in (await db.stream_scalars(query)).partitions(2000):
            count+=len(batch)
            digest.update(''.join(batch).encode())
    return {'total':count,'preview_token':digest.hexdigest()},ids


@router.get('/selection')
async def select_all_assets(selection=Depends(selection_scope),db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    filters,conditions=selection
    if filters.preview:
        preview,_=await _selection_snapshot(db,user,filters,conditions)
        return preview
    ids=(await db.scalars(ordered_assets(select(Asset.id).where(*conditions), filters.review_status))).all()
    return {'asset_ids':ids,'total':len(ids)}


@router.post('/selection/delete')
async def delete_selection(data:SelectionConfirmation,selection=Depends(selection_scope),
                           db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    from api.batch_routes import delete_asset_ids
    filters,conditions=selection
    snapshot,ids=await _selection_snapshot(db,user,filters,conditions,lock=True)
    if not ids or data.preview_token!=snapshot['preview_token']:
        raise HTTPException(409,'筛选范围、图片或标注已变化，本次未删除任何图片，请重新预览')
    negative_id=filters.project_id if filters.annotation_filter=='negative' else None
    return await delete_asset_ids(db,user.tenant_id,ids,negative_id,strict=True)


@router.get('/collections')
async def project_collections(project_id:UUID,include_source_collections:bool=False,tenant_id:int=Depends(get_tenant_id),
    db:AsyncSession=Depends(get_db),current_user:User=Depends(get_current_user)):
    project=await scoped_project(db,project_id,tenant_id)
    images=select(Asset.image_id).where(
        Asset.project_id==project_id,Asset.image_id.is_not(None),eligible_assets(project))
    if include_source_collections:
        parent_id=collection_key(Asset.device_info['parent_image_id'].as_string())
        if db.bind.dialect.name=='postgresql':
            # Preserve legacy hex IDs and ignore malformed metadata before casting.
            parent_id=case((parent_id.regexp_match('^[0-9a-f]{32}$'),cast(parent_id,Asset.id.type)))
        roots=select(parent_id.label('id')).where(
            Asset.project_id==project_id,Asset.source_type=='model_crop').distinct().cte()
        originals=select(Asset.image_id).join(roots,Asset.id==roots.c.id).where(
            Asset.project_id==project_id,Asset.source_type!='model_crop')
        images=images.union_all(select(roots.c.id),originals)
    images=images.subquery()
    matching=select(ImageCollectionMember.collection_id).join(
        images,ImageCollectionMember.image_id==images.c.image_id).distinct().subquery()
    rows=(await db.execute(select(ImageCollection.id,ImageCollection.name)
        .join(matching,ImageCollection.id==matching.c.collection_id)
        .where(ImageCollection.tenant_id==tenant_id).order_by(ImageCollection.name))).all()
    return [{'id':str(id),'name':name} for id,name in rows]

@router.get("/{asset_id}", response_model=AssetResponse)
async def get_asset(asset_id: UUID, tenant_id: int = Depends(get_tenant_id),
                    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    return (await asset_responses(db,[await scoped_asset(db, asset_id, tenant_id)],tenant_id))[0]

@router.get("/{asset_id}/neighbors")
async def asset_neighbors(asset_id: UUID, response:Response,quick:bool=False,
                          q:Annotated[str|None,Query(max_length=255)]=None,
                          platform_name:Annotated[str|None,Query(max_length=200)]=None,
                          device_name:Annotated[str|None,Query(max_length=200)]=None,label:str|None=Query(None,min_length=1,max_length=100),
                          crop_label:list[Annotated[str,StringConstraints(min_length=1,max_length=200)]]|None=Query(None),
                          attributes:AttributeFilters=Depends(),
                          image_kind:Literal['all','originals','crops']='all',
                          annotation_kind:Literal['detection','image']|None=None,annotation_source:Annotated[str|None,Query(max_length=50)]=None,ai_pending:bool=False,annotation_filter:AnnotationFilter='all',keypoint_status:KeypointStatus='all',
                          scene:str|None=Query(None,min_length=1,max_length=60),
                          review_status:Literal['pending','approved','rejected']|None=None,reviewer_id:int|None=Query(None,gt=0),collection_id:UUID|None=None,work_job_id:UUID|None=None,tenant_id: int = Depends(get_tenant_id),
                          db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    row=(await db.execute(select(Asset,Project).join(Project).where(
        Asset.id==asset_id,Project.tenant_id==tenant_id,project_condition(db),visible_asset(db)))).one_or_none()
    if row is None:raise HTTPException(404,'资产不存在')
    asset,project=row
    require_annotation_asset(project,asset)
    conditions=await asset_conditions(db,project,'annotation',image_kind,q=q,platform_name=platform_name,device_name=device_name,label=label,review_status=review_status,reviewer_id=reviewer_id,collection_id=collection_id,
        scene=scene,attributes=attributes,work_job_id=work_job_id,include_source_collections=True,annotation_kind=annotation_kind,annotation_source=annotation_source,ai_pending=ai_pending,crop_label=crop_label,annotation_filter=annotation_filter,keypoint_status=keypoint_status,seek=quick and review_status not in ('approved','rejected'))
    if crop_label:response.headers['X-Asset-Crop-Label-Filter']='1'
    if work_job_id:response.headers['X-Asset-Work-Filter']='1'
    if attributes.attribute_key:response.headers['X-Asset-Attribute-Filter']='1'
    if annotation_filter!='all':response.headers['X-Annotation-Input-Filter']='1'
    if review_status:response.headers['X-Annotation-Review-Filter']='1'
    if collection_id:response.headers['X-Asset-Collection-Filter']='1'
    if scene:response.headers['X-Asset-Scene-Filter']='1'
    if annotation_source:response.headers['X-Annotation-Source-Filter']='1'
    if q:response.headers['X-Asset-Filename-Filter']='1'
    if platform_name is not None or device_name:response.headers['X-Asset-Source-Filter']='1'
    # Compare against the stored timestamp, including SQLite's legacy timestamp representation.
    anchor_created = select(Asset.created_at).where(Asset.id == asset.id).correlate(None).scalar_subquery()
    # Evaluate expensive workflow and keypoint filters once for counts and both neighbors.
    if review_status in ('approved', 'rejected'):
        latest = aliased(Annotation)
        anchor_created = select(Annotation.review_time()).where(
            Annotation.asset_id == asset.id, Annotation.is_latest).correlate(None).scalar_subquery()
        queue = (select(Asset.id, latest.review_time().label('review_time'))
                 .join(latest, and_(latest.asset_id == Asset.id, latest.is_latest))
                 .where(*conditions).cte('reviewed_queue'))
        key, created = queue.c.id, queue.c.review_time
        conditions = []
    elif not quick and (work_job_id or keypoint_status != 'all'):
        queue = select(Asset.id, Asset.created_at).where(*conditions).cte('workflow_queue').prefix_with('MATERIALIZED')
        key, created = queue.c.id, queue.c.created_at
        conditions = []
    else:
        key, created = Asset.id, Asset.created_at
    # Match the composite ordering index, including ties on the creation timestamp.
    anchor = tuple_(anchor_created, asset.id)
    ahead = tuple_(created, key) > anchor
    behind = tuple_(created, key) < anchor
    order = select(key).where(*conditions)
    prev=order.where(ahead).order_by(created.asc(),key.asc()).limit(1).correlate(None).scalar_subquery()
    nxt=order.where(behind).order_by(created.desc(),key.desc()).limit(1).correlate(None).scalar_subquery()
    if quick:
        matched,previous,following=(await db.execute(select(order.where(key==asset.id).exists(),prev,nxt))).one()
        return dict(position=None,total=None,previous_id=previous,next_id=following,matched=matched)
    total, preceding, matched, previous, following = (await db.execute(
        select(func.count(key), func.count(key).filter(ahead),
            func.count(key).filter(key==asset.id),prev,nxt).where(*conditions)
    )).one()
    if not matched:
        has_filter = bool(q or annotation_source or platform_name is not None or device_name or review_status or ai_pending or label or crop_label or collection_id or scene or attributes.attribute_key or work_job_id or image_kind != 'all' or keypoint_status != 'all' or annotation_filter != 'all')
        if not has_filter:
            raise HTTPException(404, '资产不存在')
        return dict(position=0,total=total,previous_id=previous,next_id=following,matched=False)
    position = preceding + 1
    include_matched = bool(q or annotation_source or platform_name is not None or device_name or review_status or ai_pending or crop_label or collection_id or scene or attributes.attribute_key or work_job_id or image_kind != 'all' or keypoint_status != 'all' or annotation_filter != 'all')
    return {**dict(position=position, total=total, previous_id=previous, next_id=following), **({'matched': True} if include_matched else {})}

async def original_source(db, asset, tenant_id):
    if asset.source_type!='model_crop':return asset,None
    info=asset.device_info or {};crop=info.get('crop') or {};chain=info.get('crop_chain') or [crop]
    if not isinstance(crop,dict) or not isinstance(chain,list) or not chain or not all(isinstance(step,dict) for step in chain):
        raise HTTPException(404,'原图来源记录不完整，无法定位')
    first=chain[0]
    try:parent_id=UUID(first['parent_asset_id'])
    except (KeyError,ValueError,TypeError):raise HTTPException(404,'原图来源记录不完整，无法定位') from None
    original=await db.get(Asset,parent_id)
    if original is not None and reviewer_scope(db) is not None:
        await scoped_asset(db, parent_id, tenant_id)
    if original is not None and original.project_id!=asset.project_id:raise HTTPException(404,'原图不属于当前项目')
    if original is None:
        try:image_id=UUID(first['parent_image_id'])
        except (KeyError,ValueError,TypeError):raise HTTPException(404,'原图已移除，无法定位') from None
        original=await db.get(LibraryImage,image_id)
        if original is None or original.tenant_id!=tenant_id:raise HTTPException(404,'原图已移除，无法定位')
    if not first.get('parent_content_hash') or original.content_hash!=first['parent_content_hash']:
        raise HTTPException(409,'原图与裁剪来源不一致，无法定位')
    region=crop.get('root_region')
    if region is None:
        if crop.get('depth',1)>len(chain):raise HTTPException(404,'多轮裁剪来源记录不完整，无法定位')
        try:
            x=sum(step['region'][0] for step in chain[:-1]);y=sum(step['region'][1] for step in chain[:-1])
            r=crop['region'];region=[x+r[0],y+r[1],x+r[2],y+r[3]]
        except (KeyError,TypeError,IndexError):raise HTTPException(404,'裁剪坐标缺失，无法定位') from None
    if not isinstance(region,list) or len(region)!=4 or not all(type(v) is int for v in region) or not original.width or not original.height or not (0<=region[0]<region[2]<=original.width and 0<=region[1]<region[3]<=original.height):
        raise HTTPException(409,'裁剪坐标超出原图范围，无法定位')
    return original,region


@router.get('/{asset_id}/source')
async def asset_source(asset_id:UUID,tenant_id:int=Depends(get_tenant_id),db:AsyncSession=Depends(get_db),current_user:User=Depends(get_current_user)):
    original,region=await original_source(db,await scoped_asset(db,asset_id,tenant_id),tenant_id)
    return dict(original_name=original.original_name,width=original.width,height=original.height,region=region,content_url=f'/api/assets/{asset_id}/source/content')


@router.get('/{asset_id}/source/content')
async def asset_source_content(asset_id:UUID,request:Request,preview:bool=False,tenant_id:int=Depends(get_tenant_id),db:AsyncSession=Depends(get_db),current_user:User=Depends(get_current_user)):
    original,_=await original_source(db,await scoped_asset(db,asset_id,tenant_id),tenant_id)
    db.expunge(original)
    await db.rollback()
    return await image_content(original,preview,if_none_match=request.headers.get("if-none-match"))


@router.get("/{asset_id}/content")
async def asset_content(asset_id: UUID, request: Request, preview: bool = False, thumbnail: bool = False, tenant_id: int = Depends(get_tenant_id),
                        db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    asset=await scoped_asset(db, asset_id, tenant_id)
    # Release the connection before filesystem I/O and image decoding.
    db.expunge(asset)
    await db.rollback()
    return await image_content(asset,preview,thumbnail=thumbnail,if_none_match=request.headers.get("if-none-match"))

def image_preview(data, max_edge=1280):
    with Image.open(data) as picture:
        picture.thumbnail((max_edge, max_edge), reducing_gap=1.5 if max_edge == 1280 else 2.0)
        output=BytesIO()
        picture.convert('RGB').save(output,'JPEG',quality=82)
        return output.getvalue()


def local_image_path(storage, blob_path):
    try:
        path=storage.resolve_path(blob_path)
        if path.is_file():return path
    except ValueError:
        pass
    # Existing uploads may still use paths under the old, configured upload root.
    legacy=Path(blob_path).resolve()
    if legacy.is_relative_to(Path(settings.UPLOAD_DIR).resolve()) and legacy.is_file():
        return legacy
    raise HTTPException(404,"图片文件不存在")


async def image_content(asset,preview=False,*,max_edge=1280,thumbnail=False,if_none_match=None):
    if thumbnail:
        preview, max_edge = True, 256
    digest=asset.content_hash
    if len(digest)!=64 or any(char not in '0123456789abcdef' for char in digest):
        digest=hashlib.sha256(digest.encode()).hexdigest()
    etag=f'"{digest}-preview-{max_edge}"' if preview else f'"{digest}"'
    headers={"ETag":etag,"Cache-Control":"private, max-age=86400, immutable","Vary":"Authorization"}
    if if_none_match and any(tag.strip().removeprefix('W/') in (etag,'*') for tag in if_none_match.split(',')):
        return Response(status_code=304,headers=headers)

    storage=get_storage()
    media_type=IMAGE_TYPES.get(asset.format, ("", "application/octet-stream"))[1]
    cache_key=f'.previews/{digest[:2]}/{digest}_{max_edge}.jpg'
    if isinstance(storage,LocalStorage):
        if preview:
            try:
                if await storage.file_exists(cache_key):
                    return FileResponse(storage.resolve_path(cache_key),media_type='image/jpeg',headers=headers)
            except (OSError, ValueError):
                logging.getLogger(__name__).warning('Preview cache unavailable, generating from original')
        path=await asyncio.to_thread(local_image_path,storage,asset.blob_path)
        if not preview:
            headers["Content-Disposition"]="inline; filename*=UTF-8''"+quote(asset.original_name,safe="")
            return FileResponse(path,media_type=media_type,headers=headers)
        data=path
    else:
        try:
            data=await storage.get_file(asset.blob_path)
        except (FileNotFoundError,ValueError) as exc:
            raise HTTPException(404,"图片文件不存在") from exc
    if preview:
        try:
            content=await asyncio.to_thread(image_preview,data,max_edge)
        except (OSError,ValueError,Image.DecompressionBombError) as exc:
            raise HTTPException(422,'图片预览生成失败，可加载原尺寸查看') from exc
        finally:
            if not isinstance(data,Path):data.close()
        if isinstance(storage,LocalStorage):
            try:
                await storage.save_file(BytesIO(content),cache_key)
            except (OSError, ValueError):
                logging.getLogger(__name__).warning('Preview cache write failed, serving generated image')
        return Response(content,media_type='image/jpeg',headers=headers)
    headers["Content-Disposition"]="inline; filename*=UTF-8''"+quote(asset.original_name,safe="")
    return StreamingResponse(iter(lambda: data.read(65536), b""),media_type=media_type,headers=headers,
        background=BackgroundTask(data.close))

@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(asset_id: UUID, tenant_id: int = Depends(get_tenant_id),
                       db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    asset = await scoped_asset(db, asset_id, tenant_id, for_update=True)
    # shortcut: retain immutable files until SmartEye download references and garbage collection are integrated.
    await db.delete(asset)
    await db.execute(update(Project).where(Project.id == asset.project_id).values(
        total_assets=Project.total_assets - 1,
        annotated_count=Project.annotated_count - int(asset.annotation_status in ('completed', 'reviewed')),
        reviewed_count=Project.reviewed_count - int(asset.annotation_status == 'reviewed')))
    await db.commit()

