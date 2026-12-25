"""Ordered and DAG processing stages backed by the existing project work queue."""
import asyncio
import logging
from collections import defaultdict
from uuid import UUID, uuid4
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import String, Uuid, cast, func, insert, literal, or_, select, union, union_all, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from models import Asset
from models.project_work import ProjectWorkItem, ProjectWorkJob
from schemas.model_service import ModelServiceConfig
from schemas.object_attributes import AttributeSchema
from schemas.project_work import MODEL_WORKFLOW_OPERATIONS, OPERATION_TITLES, resolve_workflow_dag
from services.annotation_inputs import workflow_conditions
from services.image_semantics import model_snapshot
from services.model_inference import supports_prompt
from services.object_attributes import validate_choice_schema

logger = logging.getLogger(__name__)
INLINE_ENQUEUE_LIMIT = 500
DERIVED_OPERATIONS = ('crop', 'detect_attributes', 'img_transform')
SOURCE_PAGE_SIZE = 20


def classification_options(project, step, protocol):
    if project.task_type != 'classification' or protocol != 'openai_chat':
        raise HTTPException(400, '大模型图片分类需要图片分类项目和视觉对话模型')
    schema = project.label_schema or {}
    allowed = schema.get('labels') or []
    labels = step.labels or allowed
    if not labels or set(labels) - set(allowed):
        raise HTTPException(400, '请先在项目中配置类别，分类节点只能选择项目已有类别')
    return {'labels': labels, 'classification_mode': schema.get('classification_mode', 'single')}


def batch_jobs(job):
    root = job.options.get('batch_root')
    if not root:
        return select(ProjectWorkJob.id).where(ProjectWorkJob.id == job.id)
    return select(ProjectWorkJob.id).where(
        ProjectWorkJob.project_id == job.project_id,
        or_(ProjectWorkJob.id == UUID(root), ProjectWorkJob.options['batch_root'].as_string() == root),
    )


def _derived_asset_ids_select(db, base_items):
    if db.bind.dialect.name == 'postgresql':
        value = func.jsonb_array_elements_text(ProjectWorkItem.result['asset_ids']).column_valued('crop_asset_id', joins_implicitly=True)
        output = cast(value, Uuid)
    else:
        value = func.json_each(ProjectWorkItem.result, '$.asset_ids').table_valued('value', joins_implicitly=True).c.value
        output = func.replace(value, '-', '')
    return base_items.with_only_columns(output, maintain_column_froms=True)


def output_ids(db, job, *, pending_review=False):
    items = select(ProjectWorkItem.asset_id).where(
        ProjectWorkItem.job_id.in_(batch_jobs(job)), ProjectWorkItem.status == 'completed',
    )
    if pending_review and job.operation in ('plate_ocr', 'preannotate', 'preannotate_keypoints'):
        # A completed item may have skipped inference or preserved a different annotation version.
        from models import Annotation
        field = 'annotation_id' if job.operation != 'preannotate' else 'source_annotation_id'
        written = ProjectWorkItem.result[field].as_string()
        if db.bind.dialect.name == 'sqlite':
            written = func.replace(written, '-', '')
        return items.join(Annotation, Annotation.asset_id == ProjectWorkItem.asset_id).where(
            Annotation.is_latest.is_(True), cast(Annotation.id, String) == written).correlate(None)
    if job.operation in DERIVED_OPERATIONS:
        return _derived_asset_ids_select(db, items)
    if job.operation == 'script':
        derived_items = select(ProjectWorkItem.asset_id).where(
            ProjectWorkItem.job_id.in_(batch_jobs(job)),
            ProjectWorkItem.status == 'completed',
            ProjectWorkItem.result['asset_ids'].is_not(None),
        )
        direct_items = items.where(
            ProjectWorkItem.result['asset_ids'].is_(None),
            ProjectWorkItem.result['passed'].as_boolean().is_(True),
        )
        return select(union(_derived_asset_ids_select(db, derived_items), direct_items).subquery().c[0])
    if job.operation in ('detect', 'filter', 'quality', 'img_filter', 'box_clean'):
        return items.where(ProjectWorkItem.result['passed'].as_boolean().is_(True))
    if job.operation == 'attributes' and job.options.get('workflow_id'):
        return items.where(ProjectWorkItem.result['attribute_skipped'].as_boolean().is_not(True))
    return items


async def result_job(db, project, job_id, crop_only=False):
    job = await db.scalar(select(ProjectWorkJob).where(ProjectWorkJob.id == job_id, ProjectWorkJob.project_id == project.id))
    if not job:
        raise HTTPException(404, '处理任务不存在')
    if crop_only and job.operation not in DERIVED_OPERATIONS:
        raise HTTPException(400, '请选择产生裁剪图的任务')
    if not crop_only and 'workflow_id' not in job.options and job.operation not in DERIVED_OPERATIONS:
        raise HTTPException(400, '该任务没有可继续处理的输出')
    return job


def _active_source(job):
    from services.project_work import retrying_items
    active = ProjectWorkItem.status.in_(('pending', 'running', 'retry_wait'))
    if job.options.get('workflow_streaming') and not job.options.get('workflow_cancelled'):
        active = or_(active, retrying_items())
    return select(1).where(ProjectWorkItem.job_id.in_(batch_jobs(job)), active).exists()


def _source_blocker(job, active):
    if job.options.get('queue_deleted') or job.options.get('workflow_hidden'):
        return '来源任务已删除'
    if job.follow_uploads:
        return '请先关闭自动接收新图'
    if job.options.get('workflow_started') is False:
        return '来源任务尚未启动'
    if active:
        return '请等待来源任务完成'
    return None


async def workflow_input_scope(db, project, request):
    conditions = []
    if request.source_job_id:
        source = await result_job(db, project, request.source_job_id)
        reason = _source_blocker(source, await db.scalar(select(_active_source(source))))
        if reason:
            raise HTTPException(409, reason)
        conditions.append(Asset.id.in_(output_ids(db, source)))
    elif request.image_kind != 'all':
        conditions.append(Asset.source_type == 'model_crop' if request.image_kind == 'crops' else Asset.source_type != 'model_crop')
    if request.input_filter:
        conditions.extend(workflow_conditions(db, project, request.input_filter.model_dump()))
    return conditions


async def input_sources(db, project, page, q, selected_id, *, lightweight=False):
    job = ProjectWorkJob
    workflow = job.options['workflow_id'].as_string()
    batch = job.options['batch_root'].as_string()
    root = cast(job.id, String)
    if db.bind.dialect.name == 'sqlite':
        batch = func.replace(batch, '-', '')
    # A waiting workflow can contain a large list of pending asset IDs.
    options = job.options if db.bind.dialect.name == 'sqlite' else job.options.delete_path(['workflow_pending_assets'])
    query = select(job.id, job.project_id, job.operation, job.created_at, options.label('options'), job.follow_uploads,
                   job.model['config']['labels'].label('model_labels')).where(
        job.project_id == project.id, or_(workflow.is_not(None), job.operation.in_(DERIVED_OPERATIONS)),
        job.options['queue_deleted'].as_boolean().is_not(True), job.options['workflow_hidden'].as_boolean().is_not(True),
        job.options['parent_job_id'].as_string().is_(None), or_(batch.is_(None), batch == root))
    titles = {**OPERATION_TITLES, 'detect_attributes':'检测并分析属性'}
    search = query
    if q:
        search = search.where(or_(
            job.options['workflow_name'].as_string().icontains(q, autoescape=True),
            job.options['title'].as_string().icontains(q, autoescape=True),
            job.operation.in_([op for op, title in titles.items() if q.casefold() in title.casefold()]),
            job.operation.icontains(q, autoescape=True),
            cast(job.options['labels'], String).icontains(q, autoescape=True),
            cast(job.model['config']['labels'], String).icontains(q, autoescape=True),
            job.options['attribute_schema']['target_label'].as_string().icontains(q, autoescape=True)))
    # A history link only needs its own source, independent of the menu page.
    rows = [] if lightweight and selected_id else (await db.execute(search.order_by(job.created_at.desc(),workflow,
        job.options['workflow_step'].as_integer(),job.id).offset((page-1)*SOURCE_PAGE_SIZE).limit(SOURCE_PAGE_SIZE+1))).all()
    jobs = rows[:SOURCE_PAGE_SIZE]
    page_length = len(jobs)
    if selected_id and not any(j.id==selected_id for j in jobs):
        selected = (await db.execute(query.where(job.id==selected_id))).one_or_none()
        if selected:
            jobs.append(selected)
    # Count live, distinct project assets with the same projection used by launch and trial runs.
    queries = []
    for j in jobs:
        count = literal(None) if lightweight else select(func.count(Asset.id)).where(Asset.project_id==project.id,
            Asset.id.in_(output_ids(db,j))).scalar_subquery()
        partial = select(1).where(ProjectWorkItem.job_id.in_(batch_jobs(j)),
                                  ProjectWorkItem.status.in_(('failed','cancelled'))).exists()
        queries.append(select(literal(str(j.id)),count,_active_source(j),partial))
    stats = {key:(count,active,partial) for key,count,active,partial in
             (await db.execute(union_all(*queries))).all()} if queries else {}
    items = []
    for j in jobs:
        count, active, partial = stats[str(j.id)]
        options = j.options
        labels = (options.get('attribute_schema') or {}).get('target_label') or options.get('labels') or j.model_labels or []
        if isinstance(labels,str):
            labels = [labels]
        items.append(dict(id=str(j.id), workflow_id=options.get('workflow_id'),
            workflow_name=options.get('workflow_name'), step=options.get('workflow_step'),
            operation=j.operation, title=options.get('title') or titles.get(j.operation,j.operation),
            created_at=j.created_at.replace(tzinfo=timezone.utc) if j.created_at.tzinfo is None else j.created_at,
            target_labels=labels, output_count=count, partial=partial,
            disabled_reason=_source_blocker(j, active) or ('无可用输出图片' if count == 0 else None)))
    return dict(items=items[:page_length],has_more=len(rows)>SOURCE_PAGE_SIZE,
                selected=next((item for item in items if item['id']==str(selected_id)),None))


async def dataset_scope(db, project, work_job_id, image_kind, *, pending_review=False):
    conditions = []
    if image_kind != 'all':
        conditions.append(Asset.source_type == 'model_crop' if image_kind == 'crops' else Asset.source_type != 'model_crop')
    if work_job_id:
        job = await result_job(db, project, work_job_id)
        conditions.append(Asset.id.in_(output_ids(db, job, pending_review=pending_review)))
    return conditions


async def enqueue(db, job, inputs, deduplicate=False, *, upstream_boxes=None):
    item_id = func.gen_random_uuid() if db.bind.dialect.name == 'postgresql' else func.lower(func.hex(func.randomblob(16)))
    from services.project_work import mark_summary_changed
    rows = select(item_id, literal(job.id, type_=Uuid), Asset.id, Asset.content_hash,
        literal(0),literal('pending'),literal(0)).where(Asset.project_id == job.project_id, *inputs)
    columns = ['id','job_id','asset_id','content_hash','base_version','status','attempt']
    if upstream_boxes is not None:
        rows = rows.add_columns(literal({'upstream_boxes': upstream_boxes}, type_=ProjectWorkItem.result.type))
        columns.append('result')
    factory = (pg_insert if db.bind.dialect.name == 'postgresql' else sqlite_insert) if deduplicate else insert
    statement = factory(ProjectWorkItem).from_select(columns, rows)
    if deduplicate:
        statement = statement.on_conflict_do_nothing(index_elements=['job_id', 'asset_id'])
    count=(await db.execute(statement)).rowcount
    if count:mark_summary_changed(db,job.id)
    return count


async def create(db, project, request, user_id):
    root = request.request_id or uuid4()
    if request.request_id:
        if db.bind.dialect.name == 'postgresql':
            await db.execute(select(func.pg_advisory_xact_lock(int.from_bytes(root.bytes[:8], 'big', signed=True))))
        existing = await db.get(ProjectWorkJob, root)
        if existing:
            if (existing.project_id != project.id or existing.user_id != user_id
                    or existing.options.get('workflow_step') != 0):
                raise HTTPException(409, '工作流启动标识已使用')
            return [existing]

    inputs = await workflow_input_scope(db,project,request)
    filters = request.input_filter.model_dump(exclude_defaults=True) if request.input_filter else {}
    asset_query = select(Asset.id).where(Asset.project_id == project.id, *inputs)
    asset_ids = (await db.scalars(asset_query)).all() if not request.follow_uploads else []
    if not request.follow_uploads and not asset_ids:
        raise HTTPException(400, '当前输入范围没有图片')

    topo_keys, by_key, adj, entry_keys, resolved_edges = resolve_workflow_dag(request.steps, request.edges)
    steps: list[ProjectWorkJob] = []
    jobs_by_key: dict[str, ProjectWorkJob] = {}

    for index, node_key in enumerate(topo_keys):
        step = by_key[node_key]
        step_label = step.title or OPERATION_TITLES.get(step.operation, step.operation)
        if step.operation in MODEL_WORKFLOW_OPERATIONS:
            detection = step.operation in ('crop', 'detect', 'preannotate')
            kind = 'detection' if detection else ('caption', 'llm') if step.operation == 'preannotate_keypoints' else 'caption'
            model = await model_snapshot(db, project.tenant_id, step.model_id, kind)
            protocol = model['config']['protocol']
            if (step.operation in ('filter', 'quality', 'ai_review') and protocol != 'openai_chat') or (
                protocol == 'jev_decide' and step.operation != 'attributes'
            ):
                raise HTTPException(400, f'步骤「{step_label}」请选择支持该操作的视觉模型')
            if (step.attribute_prompt or step.prompt and step.operation != 'filter') and not supports_prompt(
                ModelServiceConfig(**model['config'])
            ):
                raise HTTPException(400, f'步骤「{step_label}」所选模型不支持自由提示词')
        else:
            protocol = None
            model = {
                'id': None,
                'revision': 0,
                'kind': 'script' if step.operation == 'script' else 'builtin',
                'config': {'name': 'Python 沙箱脚本' if step.operation == 'script' else '平台内置规则'},
            }

        dumped = step.model_dump(mode='json', exclude={'operation', 'model_id'}, exclude_none=True)
        dumped['node_key'] = node_key
        if step.title:
            dumped['title'] = step.title
        job = ProjectWorkJob(
            id=uuid4() if index else root,
            project_id=project.id,
            user_id=user_id,
            operation=step.operation,
            model=model,
            options={
                **dumped,
                'workflow_id': str(root),
                'workflow_step': index,
                'workflow_started': True,
                'workflow_name': request.name,
                'workflow_streaming': True,
                'workflow_can_follow': request.follow_uploads,
                'workflow_image_kind': request.image_kind,
                'workflow_input_filter': filters,
                'workflow_previous': str(steps[-1].id) if steps and request.edges is None else None,
            },
        )
        if step.operation == 'plate_ocr':
            from services.plate_ocr import plate_options
            job.options.update(plate_options(project, step.labels))
            model['config']['name'] = 'YOLO26-Pose + PP-OCRv6'
        if step.operation == 'preannotate_keypoints':
            from services.keypoint_preannotation import workflow_keypoint_names
            job.options['project_keypoints'] = workflow_keypoint_names(project, step.keypoint_names, protocol)
        if step.operation == 'attributes':
            if step.review_attributes and protocol != 'openai_chat':
                raise HTTPException(400, f'步骤「{step_label}」属性复核需要视觉对话模型')
            if protocol not in ('openai_chat', 'jev_decide'):
                raise HTTPException(400, f'步骤「{step_label}」请选择视觉对话或 JEV Choice 模型')
            if step.attribute_templates:
                if protocol == 'jev_decide':
                    for template in step.attribute_templates:
                        validate_choice_schema(template.config)
                job.options.update(save_attributes=True, workflow_attribute_override=True)
            else:
                definition = request.attribute_schema or (project.label_schema or {}).get('object_attributes')
                if not definition:
                    raise HTTPException(400, '请先保存当前项目的目标与属性配置')
                schema = AttributeSchema.model_validate(definition)
                if protocol == 'jev_decide':
                    validate_choice_schema(schema)
                job.options.update(
                    attribute_schema=schema.model_dump(),
                    save_attributes=True,
                    workflow_attribute_override=request.attribute_schema is not None,
                )
        if step.operation == 'caption':
            job.options['save_description'] = project.task_type in ('caption', 'vector')
        if step.operation == 'classify':
            job.options.update(classification_options(project, step, protocol))
        if step.operation == 'quality':
            job.options['quality_scope'] = dict(
                task_type=project.task_type,
                annotation_scope=(project.label_schema or {}).get('annotation_scope', 'all'),
            )
        if step.inherit_boxes and project.task_type != 'detection':
            raise HTTPException(400, '继承检测框仅支持检测项目')
        if step.operation == 'crop':
            job.options['save_input_boxes'] = project.task_type == 'detection' and step.save_input_boxes is True
        if step.operation == 'script' and step.script_config:
            if step.script_config.save_attributes:
                job.options['save_attributes'] = project.task_type in ('caption', 'vector')
            if step.script_config.save_description:
                job.options['save_description'] = project.task_type in ('caption', 'vector')
        steps.append(job)
        jobs_by_key[node_key] = job

    for node_key, job in jobs_by_key.items():
        routes = [{'handle': handle, 'target_job_id': str(jobs_by_key[tgt].id)} for handle, tgt in adj[node_key]]
        job.options['workflow_routes'] = routes
        if len(routes) == 1 and routes[0]['handle'] == 'default':
            job.options['workflow_next'] = routes[0]['target_job_id']

    entry_jobs = [jobs_by_key[k] for k in entry_keys]
    steps[0].options['workflow_source_job_id'] = str(request.source_job_id) if request.source_job_id else None
    steps[0].options['workflow_edges'] = [e.model_dump() for e in resolved_edges]
    steps[0].options['workflow_entry_job_ids'] = [str(j.id) for j in entry_jobs]

    db.add_all(steps)
    await db.flush()
    if request.follow_uploads:
        from services.upload_follow import set_follow_uploads
        await set_follow_uploads(db, steps[0], True)
        if request.image_kind != 'uploads':
            asset_ids = (await db.scalars(asset_query)).all()
    if len(asset_ids) > INLINE_ENQUEUE_LIMIT:
        # The captured set survives a restart and excludes later uploads unless the workflow follows them.
        for job in steps:
            job.options = {**job.options, 'workflow_started': False}
        steps[0].options = {**steps[0].options, 'workflow_pending_assets': [str(aid) for aid in asset_ids]}
    elif asset_ids:
        from services.image_library import id_in_condition
        selected = id_in_condition(db, Asset.id, asset_ids)
        for entry_job in entry_jobs:
            await enqueue(db, entry_job, [selected], deduplicate=len(entry_jobs) > 1)
    await db.commit()
    return steps


async def initialize_workflow(sessions, workflow_id):
    from services.image_library import iter_id_conditions

    async with sessions() as db:
        jobs = (await db.scalars(select(ProjectWorkJob).where(
            ProjectWorkJob.options['workflow_id'].as_string() == str(workflow_id),
        ).order_by(ProjectWorkJob.id).with_for_update())).all()
        root = next((job for job in jobs if job.id == workflow_id), None)
        if not root or 'workflow_pending_assets' not in root.options:
            return
        asset_ids = [UUID(aid) for aid in root.options['workflow_pending_assets']]
        entries = set(root.options['workflow_entry_job_ids'])
        for job in jobs:
            if str(job.id) in entries and not job.options.get('workflow_cancelled'):
                for condition in iter_id_conditions(db, Asset.id, asset_ids):
                    await enqueue(db, job, [condition], deduplicate=True)
            job.options = {**job.options, 'workflow_started': True}
        options = dict(root.options)
        options.pop('workflow_pending_assets')
        root.options = options
        await db.commit()


async def run_workflow_initializer(sessions):
    while True:
        try:
            async with sessions() as db:
                ids = (await db.scalars(select(ProjectWorkJob.id).where(
                    ProjectWorkJob.options['workflow_pending_assets'].as_string().is_not(None),
                ).order_by(ProjectWorkJob.created_at))).all()
            for workflow_id in ids:
                try:
                    await initialize_workflow(sessions, workflow_id)
                except Exception:
                    logger.exception('Failed to initialize workflow %s', workflow_id)
        except Exception:
            logger.exception('Failed to load workflows awaiting initialization')
        await asyncio.sleep(1)


async def history_steps(db, project, workflow_id, lock=False):
    query = select(ProjectWorkJob).where(
        ProjectWorkJob.project_id == project.id,
        ProjectWorkJob.options['workflow_id'].as_string() == str(workflow_id),
    ).order_by(ProjectWorkJob.id)
    steps = sorted(
        (await db.scalars(query.with_for_update() if lock else query)).all(),
        key=lambda job: job.options['workflow_step'],
    )
    if not steps or steps[0].id != workflow_id or steps[0].options.get('workflow_hidden'):
        raise HTTPException(404, '工作流不存在')
    return steps


async def delete_history(db, project, workflow_id):
    from services.project_work import retrying_items

    steps = await history_steps(db, project, workflow_id, lock=True)
    if any(
        job.follow_uploads or job.options.get('workflow_started') is False and not job.options.get('workflow_cancelled')
        for job in steps
    ):
        raise HTTPException(409, '请关闭自动接收，并在工作流结束或取消后删除')
    retry_ids = [job.id for job in steps if job.options.get('workflow_streaming') and not job.options.get('workflow_cancelled')]
    active = await db.scalar(
        select(ProjectWorkItem.id).where(
            ProjectWorkItem.job_id.in_([job.id for job in steps]),
            or_(ProjectWorkItem.status.in_(('pending', 'running')), ProjectWorkItem.job_id.in_(retry_ids) & retrying_items()),
        ).limit(1)
    )
    if active:
        raise HTTPException(409, '请在工作流结束或取消后删除')
    for job in steps:
        job.options = {**job.options, 'workflow_hidden': True}
    await db.commit()


async def cancel_steps(db, steps):
    from services.project_work import retrying_items, mark_summary_changed

    for step in steps:
        mark_summary_changed(db,step.id)
        step.follow_uploads = False
        step.options = {**step.options, 'workflow_cancelled': True}
    changed = await db.execute(
        update(ProjectWorkItem).where(
            ProjectWorkItem.job_id.in_([step.id for step in steps]),
            or_(ProjectWorkItem.status.in_(('pending', 'running')), retrying_items()),
        ).values(status='cancelled', attempt=ProjectWorkItem.attempt + 1, error='已取消')
    )
    await db.commit()
    return {'changed_count': changed.rowcount}


async def cancel(db, project, workflow_id):
    steps = (
        await db.scalars(
            select(ProjectWorkJob).where(
                ProjectWorkJob.project_id == project.id,
                ProjectWorkJob.options['workflow_id'].as_string() == str(workflow_id),
            ).order_by(ProjectWorkJob.id).with_for_update()
        )
    ).all()
    if not any(step.id == workflow_id and step.options.get('workflow_step') == 0 for step in steps):
        raise HTTPException(404, '工作流不存在')
    return await cancel_steps(db, steps)


def matched_route_targets(work: dict, result: dict) -> tuple[list[UUID], list[UUID]]:
    routes = work['options'].get('workflow_routes')
    if routes is None:
        next_id = work['options'].get('workflow_next')
        routes = [{'handle': 'default', 'target_job_id': next_id}] if next_id else []
    if not routes or result.get('attribute_skipped'):
        return [], []

    operation = work['operation']
    if operation in ('detect', 'filter', 'quality', 'img_filter', 'box_clean') and result.get('passed') is not True:
        return [], []
    if operation == 'script' and result.get('passed', True) is not True and not result.get('branch'):
        return [], []

    if operation in ('crop', 'img_transform') or (operation == 'script' and result.get('asset_ids') is not None):
        asset_ids = [UUID(aid) for aid in (result.get('asset_ids') or [])]
    else:
        asset_ids = [work['asset_id']] if work.get('asset_id') else []
    if not asset_ids:
        return [], []

    if operation == 'branch':
        active_handles = set(result.get('matched_branches') or ['else'])
    elif operation == 'script' and result.get('branch'):
        branches = result['branch'] if isinstance(result['branch'], list) else [str(result['branch'])]
        active_handles = set(branches) | ({'default'} if result.get('passed', True) else set())
    else:
        active_handles = {'default'}

    targets = [UUID(r['target_job_id']) for r in routes if r.get('handle') in active_handles and r.get('target_job_id')]
    return list(dict.fromkeys(targets)), asset_ids


async def forward(db, work, result):
    target_job_ids, ids = matched_route_targets(work, result)
    if not target_job_ids or not ids:
        return
    for target_id in target_job_ids:
        job = await db.get(ProjectWorkJob, target_id)
        if job and job.project_id == work['project_id'] and not job.options.get('workflow_cancelled'):
            boxes = result.get('boxes') if work['operation'] == 'detect' and job.operation == 'preannotate_keypoints' else None
            await enqueue(db, job, [Asset.id.in_(ids)], deduplicate=True, upstream_boxes=boxes)


async def resume_waiting_workflows(sessions):
    async with sessions() as db:
        workflow_id = ProjectWorkJob.options['workflow_id'].as_string()
        initializing = select(workflow_id).where(
            ProjectWorkJob.options['workflow_pending_assets'].as_string().is_not(None),
        )
        waiting = select(workflow_id).where(
            ProjectWorkJob.options['workflow_started'].as_boolean().is_(False),
            workflow_id.not_in(initializing),
            ProjectWorkJob.options['workflow_cancelled'].as_boolean().is_not(True),
        )
        jobs = (
            await db.scalars(
                select(ProjectWorkJob).where(workflow_id.in_(waiting))
                .order_by(ProjectWorkJob.options['workflow_step'].as_integer()).with_for_update()
            )
        ).all()
        if jobs:
            await db.execute(
                update(ProjectWorkItem).where(
                    ProjectWorkItem.job_id.in_([job.id for job in jobs]),
                    ProjectWorkItem.status == 'running',
                ).values(status='pending', attempt=ProjectWorkItem.attempt + 1, error=None)
            )
        workflows = defaultdict(list)
        for job in jobs:
            workflows[job.project_id, job.options['workflow_id']].append(job)
        for steps in workflows.values():
            for index, job in enumerate(steps):
                next_job = steps[index + 1] if index + 1 < len(steps) else None
                job.options = {
                    **job.options,
                    'workflow_started': True,
                    'workflow_streaming': True,
                    'workflow_can_follow': False,
                    **({'workflow_next': str(next_job.id)} if next_job and 'workflow_routes' not in job.options else {}),
                }
                if next_job and not next_job.options.get('workflow_cancelled'):
                    await enqueue(db, next_job, [Asset.id.in_(output_ids(db, job))], deduplicate=True)
        await db.commit()
