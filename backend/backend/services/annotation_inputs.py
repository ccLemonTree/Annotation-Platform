"""Latest annotation selection shared by navigation, workflow snapshots and trial runs."""
from fastapi import HTTPException
from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from models import Annotation, Asset
from services.image_library import annotation_label_condition


def keypoint_condition(db, names, status):
    data = Annotation.annotation_data
    if db.bind.dialect.name == 'sqlite':
        boxes = func.json_each(data, '$.boxes').table_valued('key', 'value').alias('kp_boxes')
        points = func.json_each(boxes.c.value, '$.keypoints').table_valued('value').alias('kp_points')
        name = func.json_extract(points.c.value, '$.name')
        visibility = func.json_extract(points.c.value, '$.visibility')
    else:
        boxes = func.jsonb_array_elements(data['boxes']).table_valued('value').alias('kp_boxes')
        points = func.jsonb_array_elements(cast(boxes.c.value, JSONB)['keypoints']).table_valued('value').alias('kp_points')
        point = cast(points.c.value, JSONB)
        name, visibility = point['name'].as_string(), point['visibility'].as_integer()
    point_count = select(func.count(func.distinct(name))).select_from(points).where(
        name.in_(names), visibility.in_((1, 2))).correlate(boxes).scalar_subquery()
    boxed = select(1).select_from(boxes).correlate(Annotation)
    latest = select(1).where(Annotation.asset_id == Asset.id, Annotation.is_latest.is_(True), boxed.exists())
    missing = boxed.where(point_count < len(names)).exists()
    return latest.where(missing if status == 'missing_keypoints' else ~missing).exists()


def annotation_conditions(db, project, status='all', label=None, keypoint_status='all'):
    conditions = []
    if status and status != 'all':
        detection = project.task_type == 'detection'
        latest = select(1).where(Annotation.asset_id == Asset.id, Annotation.is_latest.is_(True),
                                 Annotation.has_project_format(project.task_type))
        state = Annotation.status_for_query('detection' if detection else 'image')
        if status == 'unannotated':
            match = ~latest.exists()
        elif status == 'annotated':
            match = latest.exists()
        elif status in ('pending','approved','rejected'):
            match = latest.where(state == status).exists()
        elif status in ('negative','ai_empty','unannotated_or_ai_empty'):
            if not detection:
                raise HTTPException(400, '负样本筛选仅用于检测项目')
            data = Annotation.annotation_data
            negative = latest.where(data['negative'].as_boolean().is_(True), data['boxes'].as_string() == '[]')
            if status == 'negative':
                match = negative.exists()
            else:
                source = func.coalesce(Annotation.review_by_kind['detection_source'].as_string(), Annotation.annotation_source)
                match = negative.where(state == 'pending', Annotation.reviewer_id.is_(None), Annotation.reviewed_at.is_(None),
                                       source.in_(('auto','model','ai'))).exists()
                if status == 'unannotated_or_ai_empty':
                    match = ~latest.exists() | match
        else:
            raise HTTPException(400, '无效标注筛选')
        conditions.append(match)
    if label:
        conditions.append(select(1).where(Annotation.asset_id==Asset.id,Annotation.is_latest.is_(True),
            annotation_label_condition(db,label)).exists())
    if keypoint_status != 'all':
        names = (project.label_schema or {}).get('keypoints')
        if project.task_type != 'detection' or not names:
            raise HTTPException(400, '项目未配置检测关键点')
        conditions.append(keypoint_condition(db, names, keypoint_status))
    return conditions


def workflow_conditions(db, project, filters):
    return annotation_conditions(db, project, **(filters or {}))


def pending_model_negative(annotation):
    if not annotation:
        return False
    source = (annotation.review_by_kind or {}).get('detection_source') or annotation.annotation_source
    data = annotation.annotation_data
    return (source in ('auto','model','ai') and annotation.status_for('detection') == 'pending'
            and annotation.reviewer_id is None and annotation.reviewed_at is None and data.get('negative') is True and data.get('boxes') == [])
