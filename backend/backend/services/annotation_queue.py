"""Project-local manual queue. Workflow inputs and exports keep their original scope."""
from datetime import datetime
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy import case, func, insert, or_, select, update, true
from sqlalchemy.orm import aliased

from models import Annotation, Asset, ProjectWorkItem as Item, ProjectWorkJob as Job
from models.annotation import ReviewClaim
from models.asset import QueueExclusion as Exclusion
from schemas.project_work import WorkflowInputFilter
from services.annotation_scope import eligible_assets
from services.project_workflow import batch_jobs, output_ids, result_job, DERIVED_OPERATIONS


class QueueFilter(WorkflowInputFilter):
    state: Literal['active','excluded','all'] = 'active'
    image_kind: Literal['all','originals','crops'] = 'all'
    q: str = Field('',max_length=255)
    collection_id: UUID | None = None
    job_id: UUID | None = None
    outcome: Literal['all','output','hit','miss','skipped','failed','waiting','cancelled',
                     'accepted','review','empty_text'] = 'all'
    batch_id: UUID | None = None
    ids: list[UUID] | None = Field(None,min_length=1,max_length=200)
    page: int = Field(1,ge=1)
    reason: str = Field('',max_length=200)
    preview_token: str | None = Field(None,min_length=64,max_length=64)

    @model_validator(mode='after')
    def validate_scope(self):
        if self.outcome!='all' and not self.job_id:
            raise ValueError('按处理结果筛选需要选择工作流步骤')
        if self.batch_id and self.state!='excluded':
            raise ValueError('请在已排除范围内选择排除批次')
        return self


def plate_match(db,key,value):
    plates=Item.result['plates']
    if db.get_bind().dialect.name=='postgresql':
        return plates.contains([{key:value}])
    rows=func.json_each(Item.result,'$.plates').table_valued('value')
    return select(1).select_from(rows).where(func.json_extract(rows.c.value,'$.'+key)==value).correlate(Item).exists()


def results(db,job,outcome):
    if outcome=='output':
        return output_ids(db,job)
    items=select(Item.asset_id).where(Item.job_id.in_(batch_jobs(job)))
    if outcome=='all':
        return items
    if outcome=='waiting':
        return items.where(Item.status.in_(('running','pending','retry_wait')))
    if outcome in ('failed','cancelled'):
        return items.where(Item.status==outcome)
    items=items.where(Item.status=='completed')
    if outcome=='skipped':
        if job.operation=='preannotate':
            return items.where(Item.result['detected_count'].as_integer().is_(None))
        if job.operation=='preannotate_keypoints':
            return items.where(Item.result['annotation_id'].as_string().is_(None))
        return items.where(or_(*[Item.result[key].as_boolean().is_(True)
                                 for key in ('kept_existing','attribute_skipped','skipped')]))
    if job.operation=='plate_ocr':
        plates=Item.result['plates']
        size=func.jsonb_array_length(plates) if db.get_bind().dialect.name=='postgresql' else func.json_array_length(plates)
        if outcome=='miss':
            return items.where(size==0)
        items=items.where(size>0)
        if outcome=='hit':
            return items
        if outcome=='empty_text':
            return items.where(plate_match(db,'plate',''))
        uncertain=plate_match(db,'status','review')
        return items.where(uncertain if outcome=='review' else ~uncertain)
    if outcome in ('hit','miss') and job.operation in ('detect','filter','quality','img_filter','box_clean'):
        return items.where(Item.result['passed'].as_boolean().is_(outcome=='hit'))
    if outcome in ('hit','miss') and job.operation in (*DERIVED_OPERATIONS,'preannotate'):
        count=Item.result['detected_count'].as_integer()
        return items.where(count>0 if outcome=='hit' else count==0)
    raise HTTPException(422,'所选步骤不支持该结果筛选')


def protection(job):
    claimed=select(1).where(ReviewClaim.asset_id==Asset.id,ReviewClaim.expires_at>datetime.utcnow()).exists()
    active=select(1).join_from(Item,Job,Job.id==Item.job_id).where(Item.asset_id==Asset.id,
        Item.status.in_(('pending','running','retry_wait')),
        Job.options['workflow_cancelled'].as_boolean().is_not(True)).exists()
    manual=select(1).correlate(Asset).where(Annotation.asset_id==Asset.id,or_(
        func.coalesce(Annotation.annotation_source,'manual').not_in(('model','ai','auto')),
        Annotation.reviewer_id.is_not(None),Annotation.reviewed_at.is_not(None),
        Annotation.status_for_query('detection').in_(('approved','rejected')),
        Annotation.status_for_query('image').in_(('approved','rejected')),
        Annotation.review_status.in_(('approved','rejected')))).exists()
    rules=[(claimed,'claimed'),(active,'processing'),(manual,'manual')]
    if job:
        other=select(1).join_from(Item,Job,Job.id==Item.job_id).where(Item.asset_id==Asset.id,
            Job.project_id==job.project_id,Item.job_id.not_in(batch_jobs(job)),Item.status=='completed',
            or_(Job.options['workflow_id'].as_string().is_distinct_from(job.options.get('workflow_id')),
                Job.options['workflow_step'].as_integer()>(job.options.get('workflow_step') or 0)),
            or_(Item.result['passed'].as_boolean().is_(True),Item.result['annotation_id'].as_string().is_not(None),
                Item.result['source_annotation_id'].as_string().is_not(None),
                Item.result['detected_count'].as_integer()>0,Item.result['plates'][0]['status'].as_string().is_not(None)))
        rules.append((other.exists(),'other_hit'))
    return case(*rules,else_='allowed')


async def manage(db,project,user,action,data,conditions):
    job=None
    if data.job_id:
        job=await result_job(db,project,data.job_id)
        conditions.append(Asset.id.in_(results(db,job,data.outcome)))
    if data.ids:
        conditions.append(Asset.id.in_(data.ids))
    if data.state=='active':
        conditions.extend([eligible_assets(project),Exclusion.asset_id.is_(None)])
    elif data.state=='excluded':
        conditions.append(Exclusion.asset_id.is_not(None))
    if data.batch_id:
        conditions.append(Exclusion.batch_id==data.batch_id)
    base=select(Asset.id).outerjoin(Exclusion,(Exclusion.asset_id==Asset.id)&Exclusion.restored_at.is_(None)).where(*conditions)
    if action=='list':
        page=base.add_columns(Asset.original_name,Asset.source_type,Exclusion.reason,Exclusion.batch_id,Exclusion.created_at)
        rows=(await db.execute(page.order_by(Asset.created_at.desc(),Asset.id.desc()).limit(24).offset((data.page-1)*24))).mappings().all()
        total=await db.scalar(select(func.count()).select_from(base.subquery())) if len(rows)==24 or data.page>1 else len(rows)
        return dict(items=rows,total=total)
    if data.state=='all':
        raise HTTPException(422,'请先选择参与标注或已排除范围')
    restoring=data.state=='excluded'
    digest=sha256(f'{project.id}:{user.id}:'.encode())
    digest.update(data.model_dump_json(exclude={'preview_token','page'}).encode())
    if action=='apply':
        if not data.preview_token:
            raise HTTPException(422,'请先预览操作范围')
        # Lock in a deterministic order, then take a fresh view of claims and edits.
        locked=await db.stream_scalars(base.order_by(Asset.id).with_for_update(of=Asset))
        async for _ in locked.partitions(2000):
            pass
    # Keep the snapshot join separate from the annotation filters' correlated subqueries.
    latest=aliased(Annotation)
    query=base.outerjoin(latest,(latest.asset_id==Asset.id)&(latest.is_latest == true())).add_columns(
        Exclusion.batch_id, latest.id,latest.review_status,latest.version,
        Exclusion.reason if restoring else protection(job)).order_by(Asset.id)
    counts=dict(allowed=0,manual=0,claimed=0,processing=0,other_hit=0)
    ids=[]
    async for row in await db.stream(query.execution_options(yield_per=2000)):
        digest.update(str(tuple(row)).encode())
        rule='allowed' if restoring else row[-1]
        counts[rule]+=1
        if action=='apply' and rule=='allowed':
            ids.append(row[0])
    if action=='preview':
        return dict(total=sum(counts.values()),preview_token=digest.hexdigest(),**counts)
    if data.preview_token!=digest.hexdigest() or not ids:
        raise HTTPException(409,'图片范围或保护状态已变化，请重新预览')
    batch_id=uuid4()
    now=datetime.utcnow()
    for offset in range(0,len(ids),500):
        chunk=ids[offset:offset+500]
        if restoring:
            result=await db.execute(update(Exclusion).where(Exclusion.asset_id.in_(chunk),
                Exclusion.restored_at.is_(None)).values(restored_by=user.id,restored_at=now))
            if result.rowcount!=len(chunk):
                raise HTTPException(409,'排除状态已变化，请重新预览')
        else:
            await db.execute(insert(Exclusion),[dict(asset_id=aid,batch_id=batch_id,reason=data.reason or '人工排除',
                user_id=user.id,created_at=now) for aid in chunk])
    project.updated_at=now
    await db.commit()
    return dict(affected=len(ids),batch_id=None if restoring else batch_id)
