"""One project-level eligibility rule for annotation, inference and exports."""
from fastapi import HTTPException
from sqlalchemy import func, literal, or_, select, true
from models.asset import QueueExclusion
from models import Annotation, Asset


def crops_only(project):
    return (project.label_schema or {}).get('annotation_scope','all')=='crops'


def eligible_assets(project):
    return Asset.source_type=='model_crop' if crops_only(project) else true()


def require_annotation_asset(project,asset):
    if crops_only(project) and asset.source_type!='model_crop':
        raise HTTPException(409,'此项目仅标注裁剪图，原图不参与标注，请从项目的裁剪图开始')


def in_manual_queue(asset_id=Asset.id):
    return ~select(1).where(QueueExclusion.asset_id == asset_id,
                            QueueExclusion.restored_at.is_(None)).correlate_except(QueueExclusion).exists()


def queue_counts_query(projects, *, manual=True):
    """Count a scoped project or a page of already authorized projects in one query."""
    by_task = {}
    for project in projects:
        by_task.setdefault(project.task_type, []).append(project.id)
    has_format = or_(*(Asset.project_id.in_(ids) & Annotation.has_project_format(task)
                       for task, ids in by_task.items()))
    approved = or_(*(Asset.project_id.in_(ids) & (Annotation.status_for_query(
        'detection' if task == 'detection' else 'image') == 'approved') for task, ids in by_task.items()))
    crops = [p.id for p in projects if crops_only(p)]
    excluded = func.count(QueueExclusion.asset_id) if manual else literal(0)
    query = select((func.count(Asset.id) - excluded).label('total_assets'),
                   func.count(Annotation.id).label('annotated_count'),
                   func.count().filter(approved).label('reviewed_count'),
                   excluded.label('excluded_count')).select_from(Asset)
    latest = (Annotation.asset_id == Asset.id) & (Annotation.is_latest == true()) & has_format
    if manual:
        query = query.outerjoin(QueueExclusion, (QueueExclusion.asset_id == Asset.id)
                                & QueueExclusion.restored_at.is_(None))
        latest &= QueueExclusion.asset_id.is_(None)
    if crops:
        query = query.where(or_(Asset.project_id.not_in(crops), Asset.source_type == 'model_crop'))
    return query.outerjoin(Annotation, latest).where(Asset.project_id.in_([p.id for p in projects]))
