"""Workflow quality and observed human effort, never inferred annotation accuracy."""
from collections import Counter, defaultdict
from bisect import bisect_left, bisect_right
from uuid import UUID
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import and_, case, literal, or_, select, cast, String, func, true
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from models import Annotation, AnnotationEvent, Asset, Project, User
from models.work_session import WorkActivityInterval
from services.project_access import project_condition
from services.work_effort import summarize_operations

MAX_INTERVAL_SECONDS = 30
MAX_HEARTBEAT_AGE_SECONDS = 120


async def scoped_project(db, project_id, tenant_id):
    project = await db.scalar(select(Project).where(Project.id == project_id, Project.tenant_id == tenant_id))
    if project is None:
        raise HTTPException(404, '项目不存在')
    return project


async def record_activity(db, user, data):
    interval = WorkActivityInterval
    key = and_(interval.user_id == user.id, interval.session_id == data.session_id, interval.sequence == data.sequence)
    # Check access even on retries. A delayed retry may outlive the heartbeat window.
    check = select(interval.started_at, interval.ended_at).select_from(Asset).join(Project).outerjoin(
        interval, key).where(Asset.id == data.asset_id, Asset.project_id == data.project_id,
                            Project.tenant_id == user.tenant_id, project_condition(db))
    existing = (await db.execute(check)).one_or_none()
    if existing is None:
        raise HTTPException(404, '项目图片不存在')
    if existing.started_at is not None:
        return dict(duplicate=True, accepted_seconds=(existing.ended_at-existing.started_at).total_seconds())
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if data.ended_at > now + timedelta(seconds=5) or data.ended_at < now-timedelta(seconds=MAX_HEARTBEAT_AGE_SECONDS):
        raise HTTPException(422, '心跳必须在最近120秒内，不能来自未来')
    end = min(data.ended_at, now)
    start = max(data.started_at, end-timedelta(seconds=MAX_INTERVAL_SECONDS))
    if start >= end:
        raise HTTPException(422, '无有效活跃区间')
    insert = pg_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
    statement = insert(interval).values(project_id=data.project_id, asset_id=data.asset_id, user_id=user.id,
        session_id=data.session_id, sequence=data.sequence, activity=data.activity, started_at=start, ended_at=end
    ).on_conflict_do_nothing(index_elements=['user_id','session_id','sequence']).returning(interval.id)
    if await db.scalar(statement) is None:
        existing = (await db.execute(select(interval.started_at, interval.ended_at).where(key))).one()
        return dict(duplicate=True, accepted_seconds=(existing.ended_at-existing.started_at).total_seconds())
    return dict(duplicate=False, accepted_seconds=(end-start).total_seconds())


def union_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def seconds(intervals):
    return sum((end-start).total_seconds() for start, end in intervals)


def during(timestamp, intervals):
    position=bisect_right(intervals,timestamp,key=lambda interval:interval[0])-1
    return position>=0 and timestamp<intervals[position][1]


def automatic_review(annotation):
    comment = annotation.review_comment or ''
    return annotation.reviewer_id is None and (comment.startswith('AI审核通过：') or '自动审核' in comment)


def count_rework(updates, rejects):
    earliest={}
    for event in rejects:
        version=event.version if hasattr(event,'version') else (getattr(event,'detail',None) or {}).get('version')
        if version is not None:
            key=(event.asset_id,version)
            earliest[key]=min(earliest.get(key,event.created_at),event.created_at)
    def _prev(ev):
        return ev.previous_version if hasattr(ev,'previous_version') else (getattr(ev,'detail',None) or {}).get('previous_version')
    return sum((event.asset_id,_prev(event)) in earliest and
        earliest[(event.asset_id,_prev(event))]<=event.created_at for event in updates)


def _event_source():
    # Older description imports record a manual approval with this fixed comment.
    source = AnnotationEvent.detail['source'].as_string()
    return case((and_(AnnotationEvent.action == 'approve', source == 'manual',
        AnnotationEvent.detail['comment'].as_string() == '管理员导入已审核的描述标注'), 'import_description'), else_=source)


def _norm_id(value) -> str:
    return str(value).replace('-', '').lower() if value is not None else ''


async def annotation_analytics(db, user, project_id, window, section="all"):
    if project_id:
        await scoped_project(db, project_id, user.tenant_id)
    scope = [Project.tenant_id == user.tenant_id]
    if project_id:
        scope.append(Project.id == project_id)

    def dated(column):
        return ([column >= window.start] if window.start else []) + ([column < window.end] if window.end else [])

    result = dict(definitions=dict(
        quality='按所选日期内创建的最新标注统计当前状态。通过率为通过数除以已审核数，不能代替独立测试集评测。',
        workload='按发生时间统计操作次数。张数按图片去重，同一张图由多人操作时，项目总数只计一张。模型、导入和批处理单列，复用不计工作量。',
        timing='图片就绪后自动计时，提交时结束，后台和空闲超过 60 秒暂停。保存并审核只计一次，重叠工时去重。',
        efficiency='历史按同一人同项目连续提交的间隔估算，超过 60 秒不计。同版本保存后 2 秒内审核合并为一次。每小时效率按有工时记录的操作次数和对应时长计算。'))
    if section != 'workload':
        result['quality'] = await _quality(db, scope, project_id, window, dated)
    if section != 'quality':
        result.update(await _workload(db, user, scope, project_id, window, dated))
    return result


AUTOMATIC = ('auto', 'ai', 'model')
IMPORTS = ('import_json', 'import_yolo', 'import_description')
BATCH = ('yolo_class_mapping', 'bulk_label_delete', 'workflow_caption_backfill', 'label_merge')


async def _quality(db, scope, project_id, window, dated):
    is_pg = db.get_bind().dialect.name == 'postgresql'
    ann_conditions = [*scope, *( [Annotation.project_id == project_id] if project_id else [] )]
    latest_conditions = [*ann_conditions, (Annotation.is_latest == true()), *dated(Annotation.created_at)]

    # Read the latest annotations once for both quality counters and category totals.
    status_expr = func.coalesce(Annotation.review_status, 'pending')
    source_expr = case(
        (Annotation.annotation_source.in_(AUTOMATIC), 'model'),
        (Annotation.annotation_source.in_(IMPORTS), 'imported'),
        (Annotation.annotation_source.in_(BATCH), 'batch'),
        (Annotation.annotation_source.in_(('manual', 'reuse')), Annotation.annotation_source),
        else_='unknown',
    )
    if is_pg:
        # Only an explicit empty array is negative. Non-detection annotations have no boxes.
        boxes = Annotation.annotation_data['boxes']
        boxes_col = case((func.jsonb_typeof(boxes) == 'array', boxes)).label('boxes_arr')
        is_neg_expr = case((func.jsonb_array_length(boxes_col) == 0, 1), else_=0)
    else:
        is_neg_expr = case(
            (and_(
                func.json_type(Annotation.annotation_data, '$.boxes') == 'array',
                func.json_array_length(Annotation.annotation_data, '$.boxes') == 0,
            ), 1),
            else_=0,
        )
        boxes_col = case(
            (func.json_type(Annotation.annotation_data, '$.boxes') == 'array', Annotation.annotation_data),
            else_='{"boxes":[]}',
        ).label('boxes_arr')

    latest_anns_select = (
        select(
            Annotation.asset_id.label('asset_id'),
            status_expr.label('st'),
            source_expr.label('src'),
            is_neg_expr.label('is_neg'),
            boxes_col,
        )
        .select_from(Annotation)
        .join(Project, Annotation.project_id == Project.id)
        .where(*latest_conditions)
    )
    latest_anns = latest_anns_select.cte('latest_anns') if is_pg else latest_anns_select.subquery('latest_anns')

    agg_part = (
        select(
            literal('agg').label('row_kind'),
            latest_anns.c.st.label('k1'),
            latest_anns.c.src.label('k2'),
            func.count().label('v1'),
            func.coalesce(func.sum(latest_anns.c.is_neg), 0).label('v2'),
        )
        .group_by(latest_anns.c.st, latest_anns.c.src)
    )

    if is_pg:
        box_elems = func.jsonb_array_elements(latest_anns.c.boxes_arr).table_valued('value')
        box_json = cast(box_elems.c.value, JSONB)
        label_col = box_json['label'].as_string()
        valid_label = func.jsonb_typeof(box_json['label']) == 'string'
    else:
        box_elems = func.json_each(latest_anns.c.boxes_arr, '$.boxes').table_valued('value')
        label_col = func.json_extract(box_elems.c.value, '$.label')
        valid_label = func.json_type(box_elems.c.value, '$.label') == 'text'

    cat_part = (
        select(
            literal('cat').label('row_kind'),
            label_col.label('k1'),
            cast(None, String).label('k2'),
            func.count().label('v1'),
            func.count(func.distinct(latest_anns.c.asset_id)).label('v2'),
        )
        .select_from(latest_anns.join(box_elems, true()))
        .where(valid_label)
        .group_by(label_col)
    )

    combined_rows = (await db.execute(agg_part.union_all(cat_part))).all()

    status = Counter()
    sources = Counter()
    total_annotations = 0
    negative = 0
    raw_cats = []
    for row_kind, k1, k2, v1, v2 in combined_rows:
        if row_kind == 'agg':
            status[k1] += int(v1 or 0)
            sources[k2] += int(v1 or 0)
            total_annotations += int(v1 or 0)
            negative += int(v2 or 0)
        elif isinstance(k1, str):
            raw_cats.append(dict(label=k1, boxes=int(v1 or 0), assets=int(v2 or 0)))
    category_list = sorted(raw_cats, key=lambda item: item['label'])

    # The most recent explicit decision takes precedence over legacy review comments.
    review_origins = Counter()
    reviewed = status['approved'] + status['rejected']
    if reviewed > 0:
        ev_src_col = _event_source()
        ev_ann_col = AnnotationEvent.detail['annotation_id'].as_string()
        ev_key_expr = ev_ann_col if is_pg else func.replace(ev_ann_col, '-', '')
        ann_key_expr = cast(Annotation.id, String) if is_pg else func.replace(cast(Annotation.id, String), '-', '')
        ranked_ev = (
            select(
                ev_key_expr.label('ann_key'),
                ev_src_col.label('src'),
                func.row_number().over(
                    partition_by=ev_key_expr,
                    order_by=(AnnotationEvent.created_at.desc(), AnnotationEvent.id.desc()),
                ).label('rn'),
            )
            .join(Project, Project.id == AnnotationEvent.project_id)
            .where(
                *scope,
                *( [AnnotationEvent.project_id == project_id] if project_id else [] ),
                AnnotationEvent.action.in_(('approve', 'reject')),
                ev_ann_col.is_not(None),
                ev_src_col.in_(('manual', *AUTOMATIC, *IMPORTS)),
                *([AnnotationEvent.created_at >= window.start] if window.start else []),
            )
            .subquery('ranked_rev_ev')
        )
        latest_rev_ev = (
            select(ranked_ev.c.ann_key, ranked_ev.c.src)
            .where(ranked_ev.c.rn == 1)
            .cte('latest_rev_ev')
        )
        auto_comment_cond = and_(
            Annotation.reviewer_id.is_(None),
            or_(
                func.coalesce(Annotation.review_comment, '').like('AI审核通过：%'),
                func.coalesce(Annotation.review_comment, '').like('%自动审核%'),
            ),
        )
        origin_expr = case(
            (latest_rev_ev.c.src == 'manual', 'human'),
            (latest_rev_ev.c.src.in_(AUTOMATIC), 'automatic'),
            (latest_rev_ev.c.src.in_(IMPORTS), 'imported'),
            (Annotation.reviewer_id.is_not(None), 'human'),
            (auto_comment_cond, 'automatic'),
            else_='unknown',
        )
        reviewed_subq = (
            select(origin_expr.label('origin'))
            .select_from(Annotation)
            .join(Project, Annotation.project_id == Project.id)
            .outerjoin(latest_rev_ev, latest_rev_ev.c.ann_key == ann_key_expr)
            .where(*latest_conditions, Annotation.review_status.in_(('approved', 'rejected')))
            .subquery()
        )
        origin_rows = (await db.execute(
            select(reviewed_subq.c.origin, func.count()).group_by(reviewed_subq.c.origin)
        )).all()
        for orig, cnt in origin_rows:
            review_origins[orig] += cnt

    return dict(
        total=total_annotations,
        approved=status['approved'],
        rejected=status['rejected'],
        pending=status['pending'],
        negative_samples=negative,
        sources={
            **{key: sources[key] for key in ('manual', 'model', 'unknown')},
            **{k: sources[k] for k in ('reuse','imported','batch') if sources[k]},
        },
        review_origins={key: review_origins[key] for key in ('human', 'automatic', 'unknown', 'imported') if key!='imported' or review_origins[key]},
        process_pass_rate=status['approved'] / reviewed if reviewed else None,
        categories=category_list,
    )


async def _workload(db, user, scope, project_id, window, dated):
    event = AnnotationEvent
    source = _event_source()
    actions = ('create', 'update', 'approve', 'reject', 'match_judgment', 'match_review')
    base = [*scope, *([event.project_id == project_id] if project_id else [])]
    # Aggregate bulk jobs before transferring rows. Only legacy events need an annotation lookup.
    events = select(
        event.project_id, event.asset_id, event.user_id, event.action, event.created_at,
        event.detail['annotation_id'].as_string().label('annotation_id'),
        event.detail['work_session'].label('work_session'),
        source.label('source'),
        case((event.action == 'update', event.detail['previous_version'].as_integer())).label('previous_version'),
    ).join(Project, Project.id == event.project_id).where(
        *base, *dated(event.created_at), event.action.in_(actions)).cte('events')
    e = events.c
    individual = or_(e.source.is_(None), e.source == 'manual')
    totals = select(e.action, e.source, func.count()).where(~individual).group_by(e.action, e.source)
    workload = dict(human_annotation_events=0, automatic_annotation_events=0, human_review_events=0,
                    automatic_review_events=0, rework_events=0, unknown_events=0, import_events=0, batch_events=0)

    def mode(action):
        return 'annotation' if action in ('create', 'update', 'match_judgment') else 'review'

    for action, src, count in (await db.execute(totals)).all():
        if src == 'reuse':
            continue
        if src in AUTOMATIC:
            workload[f'automatic_{mode(action)}_events'] += count
        elif src in IMPORTS:
            workload['import_events'] += count
        elif src in BATCH:
            workload['batch_events'] += count
        else:
            workload['unknown_events'] += count

    rows = (await db.execute(select(events).where(individual))).all()
    legacy_ids: set[UUID] = set()
    for row in rows:
        if row.source is None and row.annotation_id:
            try:
                legacy_ids.add(UUID(row.annotation_id))
            except (ValueError, TypeError, AttributeError):
                continue
    by_id = {}
    ids = list(legacy_ids)
    for offset in range(0, len(ids), 2000):
        query = select(Annotation.id, Annotation.annotation_source, Annotation.reviewer_id, Annotation.review_comment
            ).join(Project, Annotation.project_id == Project.id).where(*scope, Annotation.id.in_(ids[offset:offset+2000]))
        by_id.update((_norm_id(a.id), a) for a in (await db.execute(query)).all())

    human = defaultdict(list)
    images = defaultdict(set)
    updates = []
    for row in rows:
        activity = mode(row.action)
        annotation = by_id.get(_norm_id(row.annotation_id)) if row.source is None and row.annotation_id else None
        if annotation and (annotation.annotation_source in AUTOMATIC if activity == 'annotation' else automatic_review(annotation)):
            workload[f'automatic_{activity}_events'] += 1
        elif annotation and activity == 'annotation' and annotation.annotation_source in IMPORTS + BATCH + ('reuse',):
            if annotation.annotation_source != 'reuse':
                workload['import_events' if annotation.annotation_source in IMPORTS else 'batch_events'] += 1
        elif row.user_id and row.user_id > 0:
            human[row.user_id, activity].append(row)
            workload[f'human_{activity}_events'] += 1
            if row.asset_id is not None:
                images[activity].add(row.asset_id)
                if row.action == 'update' and row.previous_version:
                    updates.append(row)
        else:
            workload['unknown_events'] += 1
    for activity in ('annotation', 'review'):
        workload[f'human_{activity}_images'] = len(images[activity])
    workload['human_processed_images'] = len(images['annotation'] | images['review'])
    if updates:
        # A rejection can precede the selected window.
        rejects = (await db.execute(select(event.asset_id, event.created_at,
            event.detail['version'].as_integer().label('version')).join(Project, Project.id == event.project_id)
            .where(*base, event.action == 'reject'))).all()
        workload['rework_events'] = count_rework(updates, rejects)

    intervals = [*scope, *([WorkActivityInterval.project_id == project_id] if project_id else [])]
    if window.start:
        intervals.append(WorkActivityInterval.ended_at > window.start)
    if window.end:
        intervals.append(WorkActivityInterval.started_at < window.end)
    query = select(WorkActivityInterval.project_id, WorkActivityInterval.user_id, WorkActivityInterval.asset_id,
        WorkActivityInterval.session_id, WorkActivityInterval.sequence, WorkActivityInterval.activity,
        WorkActivityInterval.started_at, WorkActivityInterval.ended_at
    ).join(Project, Project.id == WorkActivityInterval.project_id).where(*intervals)
    times = defaultdict(list)
    for (uid, activity), operations in human.items():
        for op in operations:
            if op.asset_id and op.action in ('create','update','approve','reject'):
                times[uid, op.asset_id, activity].append(op.created_at)
    for values in times.values():
        values.sort()

    per_image = defaultdict(list)
    grouped = defaultdict(list)
    # The UI flushes its heartbeat before the server commits the action. Never add this delay to active time.
    grace = timedelta(seconds=2)
    def has_action(uid, asset_id, activity, start, end):
        values = times.get((uid, asset_id, activity), ())
        pos = bisect_left(values, start)
        return pos < len(values) and values[pos] <= end + grace

    clock_rows = (await db.execute(query)).all()
    user_operations, operations_total, by_date, by_project = summarize_operations(
        (op for values in human.values() for op in values), clock_rows, window)
    for interval in clock_rows:
        uid, asset_id, activity = interval.user_id, interval.asset_id, interval.activity
        started, ended = interval.started_at, interval.ended_at
        start = max(started, window.start) if window.start else started
        end = min(ended, window.end) if window.end else ended
        other = 'review' if activity == 'annotation' else 'annotation'
        if has_action(uid, asset_id, other, start, end) and not has_action(uid, asset_id, activity, start, end):
            activity = other
        grouped[uid, activity].append((start, end))
        per_image[uid, asset_id, activity].append((start, end))
    per_image = {key: union_intervals(values) for key, values in per_image.items()}

    def timed(op, activity):
        periods = per_image.get((op.user_id, op.asset_id, activity), ())
        if op.action in ('match_judgment', 'match_review'):
            return during(op.created_at, periods)
        pos = bisect_right(periods, op.created_at, key=lambda interval: interval[0]) - 1
        return pos >= 0 and op.created_at <= periods[pos][1] + grace

    user_ids = {uid for uid, _ in grouped} | {uid for uid, _ in human}
    names = dict((await db.execute(select(User.id, User.username).where(
        User.tenant_id == user.tenant_id, User.id.in_(sorted(user_ids))))).all()) if user_ids else {}
    users = []
    for uid in sorted(user_ids):
        all_intervals = grouped[uid, 'annotation'] + grouped[uid, 'review']
        reviews = human[uid, 'review']
        row = dict(user_id=uid, username=names.get(uid, f'用户{uid}'),
            approved_events=sum(op.action == 'approve' for op in reviews),
            rejected_events=sum(op.action == 'reject' for op in reviews),
            active_seconds=seconds(union_intervals(all_intervals)) if all_intervals else None)
        processed_images = set()
        for activity in ('annotation', 'review'):
            operations = human[uid, activity]
            activity_images = {op.asset_id for op in operations if op.asset_id is not None}
            processed_images.update(activity_images)
            duration = seconds(union_intervals(grouped[uid, activity]))
            matched = sum(timed(op, activity) for op in operations)
            row.update({f'{activity}_seconds': duration or None, f'{activity}_events': len(operations),
                f'{activity}_images': len(activity_images),
                f'timed_{activity}_events': matched,
                f'{activity}_per_hour': matched*3600/duration if duration and matched else None})
        row['processed_images'] = len(processed_images)
        row.update(user_operations.get(uid, dict(operations=None, by_date={}, by_project={})))
        users.append(row)
    active_seconds = sum(r['active_seconds'] or 0 for r in users)
    efficiency = dict(timing_status='collected' if active_seconds else 'not_collected', users=users,
                      active_seconds=active_seconds or None)
    for activity in ('annotation', 'review'):
        duration = sum(r[f'{activity}_seconds'] or 0 for r in users)
        count = sum(r[f'timed_{activity}_events'] for r in users)
        efficiency.update({f'{activity}_seconds': duration or None, f'timed_{activity}_events': count,
                           f'{activity}_per_hour': count*3600/duration if duration and count else None})
    efficiency['operations'] = operations_total
    efficiency['by_date'] = by_date
    efficiency['by_project'] = by_project
    project_ids = list(by_project)
    names = {}
    for offset in range(0,len(project_ids),2000):
        rows = await db.execute(select(Project.id,Project.project_name).where(
            *scope,project_condition(db),Project.id.in_(project_ids[offset:offset+2000])))
        names.update((str(id),name) for id,name in rows)
    efficiency['project_names'] = names
    return dict(workload=workload, efficiency=efficiency)
