"""Convert description-only plate projects, retaining every source annotation version."""
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy import select, or_

from models import (Annotation, Asset, AutomationJob, ExportSnapshot, MatchQuery, Project,
                    ProjectWorkItem, ProjectWorkJob, TrainingTask, ValidationSet)
from models.annotation import ReviewClaim
from models.project import TaskType
from services.annotations import save_annotation
from services.plate_ocr import prepare, plate_options

CORNERS = ['左上', '右上', '右下', '左下']


async def convert_plates(db, project_id, user, *, preview=False, backup=None):
    if user.role != 'admin':
        raise HTTPException(403, '仅管理员可以转换车牌项目')
    project = await db.scalar(select(Project).where(Project.id == project_id, Project.tenant_id == user.tenant_id))
    if not project:
        raise HTTPException(404, '项目不存在')
    jobs_query = select(ProjectWorkJob).where(ProjectWorkJob.project_id == project_id).order_by(ProjectWorkJob.id)
    # Use the same job-first lock order as workflow completion.
    jobs = (await db.scalars(jobs_query if preview else jobs_query.with_for_update())).all()
    if not preview:
        await db.refresh(project, with_for_update=True)
    schema = project.label_schema or {}
    if project.task_type != 'caption' or schema.get('labels') not in (None, [], ['plate']) or schema.get('keypoints') not in (None, [], CORNERS):
        raise HTTPException(409, '仅支持无冲突类别和关键点的图片描述项目')
    plate_options(project, [])
    ocr = [job for job in jobs if job.operation == 'plate_ocr']
    if not ocr or any(job.operation not in ('crop','detect','filter','img_filter','preannotate','plate_ocr')
                      or job.options.get('save_input_boxes') or job.options.get('inherit_boxes')
                      or (job.operation == 'preannotate' and not job.options.get('workflow_id')) for job in jobs):
        raise HTTPException(409, '需要车牌识别工作流，且不能包含其他会写入标注的任务')
    dependencies = [select(model.id).where(model.project_id == project_id).exists()
                    for model in (AutomationJob, MatchQuery, ExportSnapshot, ValidationSet, TrainingTask)]
    if await db.scalar(select(or_(*dependencies))):
        raise HTTPException(409, '项目已有自动任务、检索、冻结、验证或训练记录，不能直接转换')
    # Match the exact version written by OCR. Never infer provenance from text alone.
    query = select(Asset, Annotation).join(Annotation, Annotation.asset_id == Asset.id).where(
        Asset.project_id == project_id, Annotation.is_latest.is_(True)).order_by(Asset.id)
    latest = (await db.execute(query if preview else query.with_for_update(nowait=True))).all()
    if await db.scalar(select(ReviewClaim.asset_id).join(Asset, Asset.id == ReviewClaim.asset_id).where(
            Asset.project_id == project_id, ReviewClaim.expires_at > datetime.utcnow()).limit(1)):
        raise HTTPException(409, '项目有图片正在人工审核，请释放后重试')
    items = (await db.scalars(select(ProjectWorkItem).where(
        ProjectWorkItem.job_id.in_([job.id for job in ocr]), ProjectWorkItem.status == 'completed',
        ProjectWorkItem.result['annotation_id'].as_string().is_not(None)))).all()
    by_version = {(i.asset_id, i.result['annotation_id']): i for i in items}
    options = dict(plate_kind='detection', plate_label='plate', plate_points=CORNERS, labels=['plate'])
    converted = []
    for asset, old in latest:
        item = by_version.get((asset.id, str(old.id)))
        if (not item or old.annotation_source != 'auto' or old.review_status != 'pending' or old.reviewer_id
                or old.version != 1 or set(old.annotation_data or {}) != {'description'} or item.content_hash != asset.content_hash):
            raise HTTPException(409, '存在人工标注、已审核或无法匹配的历史版本，已保留原项目，未转换')
        try:
            result = prepare(dict(width=asset.width, height=asset.height, plates=item.result['plates']),
                             asset.width, asset.height, options)
            if not result['boxes']:
                raise ValueError()
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(409, '历史车牌框或角点异常，未转换') from exc
        converted.append((asset, old, item, result['annotation']))
    report = dict(jobs=len(ocr), images=len(converted), boxes=sum(len(d['boxes']) for _,_,_,d in converted),
                  candidates=sum('plate_review' in b for _,_,_,d in converted for b in d['boxes']))
    if preview:
        return report
    if backup:
        backup(project, jobs, converted)
    project.task_type = TaskType.DETECTION
    project.label_schema = {**schema, 'labels':['plate'], 'keypoints':CORNERS}
    for job in jobs:
        if job.operation == 'plate_ocr':
            job.options = {**job.options, **options}
        elif job.operation in ('crop', 'preannotate'):
            job.options = {**job.options, 'plate_result_only':True}
    await db.flush()
    for asset, old, item, data in converted:
        new = await save_annotation(db, asset, data, old.version, user.id, source='auto', kind='detection')
        item.result = {**item.result, 'description_annotation_id':str(old.id), 'annotation_id':str(new.id)}
    await db.flush()
    return report
