"""Analytics uses isolated SQLite only; no business timing records are written."""
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, func, event
from sqlalchemy.ext.asyncio import async_sessionmaker

from database import get_db_session
from models import Annotation, AnnotationEvent, Asset, Project, Tenant, User


def test_activity_model_contract():
    assert find_spec('models.work_session') is not None, 'persistent work activity model is missing'
    from models.work_session import WorkActivityInterval
    assert WorkActivityInterval.__tablename__ == 'work_activity_intervals'
    assert {'session_id', 'sequence', 'started_at', 'ended_at', 'activity'} <= set(WorkActivityInterval.__table__.columns.keys())


@pytest_asyncio.fixture
async def activity_table(test_engine):
    from models.work_session import WorkActivityInterval
    async with test_engine.begin() as connection:
        await connection.run_sync(WorkActivityInterval.__table__.create, checkfirst=True)


@pytest.fixture
def analytics_client(test_engine, test_user, activity_table):
    from api.analytics_routes import router
    app = FastAPI()
    app.include_router(router, prefix='/api/analytics')
    async def isolated_db():
        async with async_sessionmaker(test_engine, expire_on_commit=False)() as session:
            yield session
    app.dependency_overrides[get_db_session] = isolated_db
    with TestClient(app) as client:
        yield client


@pytest_asyncio.fixture
async def evidence(test_db, test_asset, test_user):
    """Three latest versions, an obsolete rejection, and mixed human/AI events."""
    at = datetime(2026, 10, 10, 4)
    old = Annotation(asset_id=test_asset.id, annotation_data={'boxes': []}, version=1,
                     is_latest=False, annotation_source='manual', review_status='rejected', created_at=at-timedelta(days=1))
    current = Annotation(asset_id=test_asset.id, annotation_data={'boxes': [{'label': '人'}, {'label': '人'}]},
                         version=2, is_latest=True, annotation_source='manual', annotator_id=1,
                         review_status='approved', reviewer_id=1, reviewed_at=at, created_at=at)
    test_db.add_all([old, current])
    others = []
    for i, (source, status) in enumerate([('model', 'approved'), ('manual', 'pending')]):
        asset = Asset(project_id=test_asset.project_id, original_name=f'{i}.jpg', blob_path=f'{i}.jpg',
                      content_hash=f'analytics-{i}', file_size=10, source_type='upload')
        test_db.add(asset)
        await test_db.flush()
        annotation = Annotation(asset_id=asset.id, annotation_data={'boxes': []}, version=1,
            is_latest=True, annotation_source=source, review_status=status, reviewer_id=None,
            review_comment='自动审核通过' if source == 'model' else None, created_at=at)
        test_db.add(annotation)
        others.append(annotation)
    await test_db.flush()
    events = [
        (old, 'reject', at-timedelta(days=1), {'version': 1}),
        (current, 'update', at, {'version': 2, 'previous_version': 1}),
        (current, 'approve', at+timedelta(seconds=10), {'version': 2}),
        (others[0], 'create', at, {'source': 'ai'}),
        (others[0], 'approve', at+timedelta(seconds=5), {'source': 'ai'}),
        (others[1], 'create', at+timedelta(hours=2), {}),
    ]
    for annotation, action, created_at, detail in events:
        test_db.add(AnnotationEvent(project_id=test_asset.project_id, asset_id=annotation.asset_id,
            user_id=1, action=action, detail={'annotation_id': str(annotation.id), **detail}, created_at=created_at))
    await test_db.commit()
    return at


def summary(client, headers, project_id, **params):
    response = client.get('/api/analytics', headers=headers, params={'project_id': str(project_id), **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_latest_quality_manual_automatic_and_no_invented_time(analytics_client, auth_headers, test_asset, evidence):
    result = summary(analytics_client, auth_headers, test_asset.project_id,
                     start='2026-10-10T00:00:00Z', end='2026-10-11T00:00:00Z')
    quality = result['quality']
    assert quality['total'] == 3 and quality['approved'] == 2 and quality['pending'] == 1
    assert quality['rejected'] == 0 and quality['negative_samples'] == 2
    assert quality['categories'] == [{'label': '人', 'boxes': 2, 'assets': 1}]
    assert quality['sources'] == {'manual': 2, 'model': 1, 'unknown': 0}
    assert quality['review_origins'] == {'human': 1, 'automatic': 1, 'unknown': 0}
    assert quality['process_pass_rate'] == 1
    assert result['workload']['human_annotation_events'] == 2
    assert result['workload']['automatic_annotation_events'] == 1
    assert result['workload']['human_review_events'] == 1
    assert result['workload']['automatic_review_events'] == 1
    assert result['workload']['rework_events'] == 1
    assert result['efficiency']['active_seconds'] is None
    assert result['efficiency']['annotation_per_hour'] is None
    assert result['efficiency']['timing_status'] == 'not_collected'
    assert '独立测试集' in result['definitions']['quality']


def test_half_open_utc_time_filters_and_empty_period(analytics_client, auth_headers, test_asset, evidence):
    result = summary(analytics_client, auth_headers, test_asset.project_id,
                     start='2026-10-10T12:00:00+08:00', end='2026-10-10T12:00:10+08:00')
    assert result['quality']['total'] == 3
    assert result['workload']['human_review_events'] == 0
    assert result['workload']['automatic_review_events'] == 1
    empty = summary(analytics_client, auth_headers, test_asset.project_id, start='2026-10-11T00:00:00Z')
    assert empty['quality']['total'] == 0
    assert empty['workload']['human_annotation_events'] == 0
    assert empty['efficiency']['by_date'] == empty['efficiency']['by_project'] == {}


@pytest.mark.asyncio
async def test_chart_project_and_local_day_scope(analytics_client, auth_headers, test_db, test_asset, other_project):
    second = Project(tenant_id=1, project_name='第二项目', task_type='detection')
    test_db.add(second)
    await test_db.flush()
    at = datetime(2026, 12, 14, 15, 59, 55)
    for pid, asset_id, offset, action in [
        (test_asset.project_id, test_asset.id, 0, 'approve'),
        (test_asset.project_id, test_asset.id, 10, 'update'),
        (test_asset.project_id, test_asset.id, 11, 'approve'),
        (second.id, None, 20, 'reject'),
        (other_project.id, None, 25, 'reject'),
    ]:
        test_db.add(AnnotationEvent(project_id=pid, asset_id=asset_id, user_id=1, action=action,
            detail={'source':'manual','annotation_id':str(test_asset.id)}, created_at=at+timedelta(seconds=offset)))
    await test_db.commit()
    def chart(**params):
        return analytics_client.get('/api/analytics', headers=auth_headers, params={'section':'workload', **params})
    assert chart(utc_offset_minutes=841).status_code == 422
    result = chart(utc_offset_minutes=480).json()['efficiency']
    days, projects = result['by_date'], result['by_project']
    assert set(projects) == {str(test_asset.project_id), str(second.id)}
    assert set(result['project_names']) == set(projects)
    assert result['project_names'][str(second.id)] == '第二项目'
    assert projects[str(test_asset.project_id)]['images'] == 1
    assert projects[str(test_asset.project_id)]['count'] == 2
    assert projects[str(second.id)]['images'] == 0
    assert days['2026-12-14']['images'] == days['2026-12-15']['images'] == 1
    assert days['2026-12-14']['count'] == 1 and days['2026-12-15']['count'] == 2
    assert days['2026-12-15']['estimated_seconds'] == 10
    scoped = chart(project_id=str(test_asset.project_id), utc_offset_minutes=0).json()['efficiency']
    assert scoped['by_date'] == {'2026-12-14': projects[str(test_asset.project_id)]}
    assert result['users'][0]['by_project'] == projects
    assert result['users'][0]['by_date'] == days


@pytest.mark.asyncio
async def test_member_charts_keep_daily_images_and_timing_separate(analytics_client, auth_headers, test_db, test_asset):
    test_db.add(User(id=2, tenant_id=1, username='second', email='second@example.com', password_hash='unused'))
    await test_db.flush()
    start = datetime(2026, 12, 14, 2)
    for uid, offset in [(1, 0), (2, 1), (1, 5), (2, 13), (1, 86400)]:
        test_db.add(AnnotationEvent(project_id=test_asset.project_id, asset_id=test_asset.id,
            user_id=uid, action='approve', detail={'source':'manual'}, created_at=start+timedelta(seconds=offset)))
    await test_db.commit()
    report = summary(analytics_client, auth_headers, test_asset.project_id, section='workload')['efficiency']
    one, two = report['users']
    first, second = '2026-12-14', '2026-12-15'
    assert one['by_date'][first]['estimated_seconds'] == 5
    assert two['by_date'][first]['estimated_seconds'] == 12
    assert one['by_date'][second]['count'] == 1 and second not in two['by_date']
    assert one['by_project'][str(test_asset.project_id)]['images'] == 1
    assert report['by_date'][first]['images'] == report['by_project'][str(test_asset.project_id)]['images'] == 1
    assert report['by_date'][first]['estimated_seconds'] == 17
    assert report['by_date'][first]['count'] == 4


@pytest.mark.asyncio
async def test_human_images_deduplicate_per_user_and_mode_with_filtered_totals(
        analytics_client, auth_headers, test_db, test_asset, test_user, evidence):
    test_db.add(User(id=2, tenant_id=test_user.tenant_id, username='second',
                     email='second@example.com', password_hash='unused'))
    excluded = Asset(project_id=test_asset.project_id, original_name='excluded.jpg', blob_path='excluded.jpg',
                     content_hash='excluded', file_size=10, source_type='upload')
    test_db.add(excluded)
    await test_db.flush()
    for user_id, asset_id, action, source in [
        (1, test_asset.id, 'update', 'manual'),
        (1, test_asset.id, 'reject', 'manual'),
        (1, test_asset.id, 'approve', 'manual'),
        (2, test_asset.id, 'create', 'manual'),
        (2, test_asset.id, 'reject', 'manual'),
        (1, excluded.id, 'create', 'ai'),
        (1, excluded.id, 'approve', 'model'),
        (1, excluded.id, 'update', 'reuse'),
        (1, excluded.id, 'reject', 'reuse'),
        (1, None, 'update', 'manual'),
        (1, None, 'approve', 'manual'),
    ]:
        test_db.add(AnnotationEvent(project_id=test_asset.project_id, asset_id=asset_id,
            user_id=user_id, action=action, detail={'source': source}, created_at=evidence+timedelta(seconds=10)))
    await test_db.commit()

    result = summary(analytics_client, auth_headers, test_asset.project_id,
                     start='2026-10-10T00:00:00Z', end='2026-10-11T00:00:00Z')
    workload = result['workload']
    assert workload['human_annotation_events'] == 5
    assert workload['human_review_events'] == 5
    assert workload['human_annotation_images'] == 2
    assert workload['human_review_images'] == 1
    assert workload['human_processed_images'] == 2
    ops = result['efficiency']['operations']
    assert ops['review']['images'] == 1 and ops['annotation']['images'] == 2
    assert ops['combined']['images'] == 0
    assert all(row['operations']['review']['images'] == 1 for row in result['efficiency']['users'])
    users = {row['user_id']: row for row in result['efficiency']['users']}
    assert users[1]['annotation_images'] == 2
    assert users[1]['review_images'] == 1
    assert users[1]['processed_images'] == 2
    assert users[2]['processed_images'] == 1
    assert users[1]['annotation_events'] == 4 and users[1]['review_events'] == 4
    assert users[2]['annotation_images'] == users[2]['review_images'] == 1
    assert result['efficiency']['annotation_per_hour'] is None

    before = summary(analytics_client, auth_headers, test_asset.project_id,
                     start='2026-10-10T12:00:00+08:00', end='2026-10-10T12:00:10+08:00')
    assert before['workload']['human_annotation_images'] == 1
    assert before['workload']['human_review_images'] == 0
    assert len(before['efficiency']['users']) == 1
    assert before['efficiency']['users'][0]['annotation_images'] == 1
    assert before['efficiency']['users'][0]['review_images'] == 0
    empty = summary(analytics_client, auth_headers, test_asset.project_id, start='2026-10-11T00:00:00Z')
    assert empty['workload']['human_annotation_images'] == empty['workload']['human_review_images'] == 0
    assert empty['efficiency']['users'] == []


@pytest.mark.parametrize('params', [
    {'start': '2026-10-11T00:00:00Z', 'end': '2026-10-10T00:00:00Z'},
    {'start': '2026-10-11T00:00:00'}, {'start': 'bad-date'},
])
def test_invalid_time_filters(analytics_client, auth_headers, test_project, params):
    response = analytics_client.get('/api/analytics', headers=auth_headers,
                                    params={'project_id': str(test_project.id), **params})
    assert response.status_code == 422


@pytest.mark.parametrize('timed', [False, True])
@pytest.mark.asyncio
async def test_manual_match_images_and_events_use_window_without_inventing_time(
        analytics_client, auth_headers, test_db, test_asset, timed):
    from models.work_session import WorkActivityInterval
    at = datetime(2026, 10, 10, 4)
    excluded = Asset(project_id=test_asset.project_id, original_name='excluded.jpg', blob_path='excluded.jpg',
                     content_hash='excluded-match', file_size=10, source_type='upload')
    test_db.add(excluded)
    await test_db.flush()
    for action in ('match_judgment', 'match_review'):
        for offset, asset_id, source in [
            (0, test_asset.id, None), (5, test_asset.id, 'manual'),
            (0, excluded.id, 'ai'), (0, excluded.id, 'reuse'),
        ]:
            test_db.add(AnnotationEvent(project_id=test_asset.project_id, asset_id=asset_id, user_id=1,
                action=action, detail={'query_id': str(uuid4()), **({'source': source} if source else {})},
                created_at=at+timedelta(seconds=offset)))
    for action, offset in [('match_judgment', -1), ('match_review', 10), ('match_ai_review', 0)]:
        test_db.add(AnnotationEvent(project_id=test_asset.project_id, asset_id=excluded.id, user_id=1,
            action=action, detail={}, created_at=at+timedelta(seconds=offset)))
    if timed:
        for activity in ('annotation', 'review'):
            test_db.add(WorkActivityInterval(project_id=test_asset.project_id, asset_id=test_asset.id, user_id=1,
                session_id=uuid4(), sequence=1, activity=activity, started_at=at, ended_at=at+timedelta(seconds=5)))
    await test_db.commit()
    result = summary(analytics_client, auth_headers, test_asset.project_id,
                     start='2026-10-10T12:00:00+08:00', end='2026-10-10T12:00:10+08:00')
    assert result['workload']['human_annotation_events'] == result['workload']['human_review_events'] == 2
    assert result['workload']['human_annotation_images'] == result['workload']['human_review_images'] == 1
    assert result['workload']['automatic_annotation_events'] == result['workload']['automatic_review_events'] == 1
    row = result['efficiency']['users'][0]
    for activity in ('annotation', 'review'):
        assert row[f'{activity}_events'] == 2
        assert row[f'{activity}_images'] == 1
        assert row[f'timed_{activity}_events'] == (1 if timed else 0)
        assert row[f'{activity}_seconds'] == (5 if timed else None)
        assert row[f'{activity}_per_hour'] == (720 if timed else None)
    assert result['efficiency']['active_seconds'] == (5 if timed else None)


@pytest_asyncio.fixture
async def other_project(test_db):
    tenant = Tenant(id=2, tenant_name='other')
    test_db.add(tenant)
    await test_db.flush()
    project = Project(tenant_id=2, project_name='private', task_type='detection')
    test_db.add(project)
    await test_db.commit()
    return project


def heartbeat(asset, **changes):
    end = datetime.now(timezone.utc) - timedelta(seconds=1)
    return {'project_id': str(asset.project_id), 'asset_id': str(asset.id), 'session_id': str(uuid4()),
            'sequence': 1, 'activity': 'annotation', 'started_at': (end-timedelta(seconds=20)).isoformat(),
            'ended_at': end.isoformat(), **changes}


def test_auth_and_tenant_scope(analytics_client, auth_headers, test_asset, other_project):
    assert analytics_client.get('/api/analytics').status_code == 401
    assert analytics_client.post('/api/analytics/activity', json=heartbeat(test_asset)).status_code == 401
    assert analytics_client.get('/api/analytics', headers=auth_headers,
        params={'project_id': str(other_project.id)}).status_code == 404
    assert analytics_client.post('/api/analytics/activity', headers=auth_headers,
        json=heartbeat(test_asset, project_id=str(other_project.id))).status_code == 404
    assert summary(analytics_client, auth_headers, test_asset.project_id)['quality']['total'] == 0


def test_switch_heartbeat_limits_round_trips(analytics_client,auth_headers,test_asset,test_engine):
    sql=[]
    def capture(conn,cursor,statement,params,context,many):
        if statement.strip().upper()!='BEGIN':
            sql.append(statement)
    event.listen(test_engine.sync_engine,'before_cursor_execute',capture)
    try:
        result=analytics_client.post('/api/analytics/activity',headers=auth_headers,json=heartbeat(test_asset))
        assert result.status_code==200 and not result.json()['duplicate']
        assert len(sql)<=3  # auth, authorized asset and duplicate check, idempotent insert
    finally:
        event.remove(test_engine.sync_engine,'before_cursor_execute',capture)


@pytest.mark.asyncio
async def test_idempotent_heartbeat_persistent_cap_and_multi_tab_union(analytics_client, auth_headers, test_asset, test_db):
    from models.work_session import WorkActivityInterval
    data = heartbeat(test_asset)
    first = analytics_client.post('/api/analytics/activity', headers=auth_headers, json=data)
    assert first.status_code == 200, first.text
    assert first.json()['accepted_seconds'] == 20
    duplicate = analytics_client.post('/api/analytics/activity', headers=auth_headers, json=data)
    assert duplicate.status_code == 200 and duplicate.json()['duplicate'] is True
    assert await test_db.scalar(select(func.count()).select_from(WorkActivityInterval)) == 1
    await test_db.commit()  # Release SQLite's read transaction without expiring fixture objects.
    overlap = {**data, 'session_id': str(uuid4())}
    assert analytics_client.post('/api/analytics/activity', headers=auth_headers, json=overlap).status_code == 200
    result = summary(analytics_client, auth_headers, test_asset.project_id)
    assert result['efficiency']['active_seconds'] == 20
    assert result['efficiency']['annotation_seconds'] == 20
    long = heartbeat(test_asset)
    long['started_at'] = (datetime.fromisoformat(long['ended_at'])-timedelta(seconds=90)).isoformat()
    capped = analytics_client.post('/api/analytics/activity', headers=auth_headers, json=long)
    assert capped.status_code == 200 and capped.json()['accepted_seconds'] == 30
    # Read all rows to prove capping was persisted, independent of wire response.
    rows = (await test_db.scalars(select(WorkActivityInterval))).all()
    assert max((r.ended_at-r.started_at).total_seconds() for r in rows) == 30


@pytest.mark.parametrize('changes', [
    {'sequence': 0}, {'sequence': True}, {'activity': 'automatic'}, {'session_id': 'bad'},
    {'started_at': '2026-10-10T01:00:00'},
    {'ended_at': '2099-01-01T00:00:00Z'},
    {'started_at': '2000-01-01T00:00:00Z', 'ended_at': '2000-01-01T00:00:01Z'},
])
def test_bad_heartbeat_rejected(analytics_client, auth_headers, test_asset, changes):
    response = analytics_client.post('/api/analytics/activity', headers=auth_headers,
                                     json=heartbeat(test_asset, **changes))
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_interval_clipping_and_only_timed_manual_events_enter_rate(analytics_client, auth_headers, test_db, test_asset, evidence):
    from models.work_session import WorkActivityInterval
    at = evidence
    for activity in ('annotation', 'review'):
        test_db.add(WorkActivityInterval(project_id=test_asset.project_id, asset_id=test_asset.id, user_id=1,
            session_id=uuid4(), sequence=1, activity=activity, started_at=at-timedelta(seconds=10),
            ended_at=at+timedelta(seconds=20)))
    await test_db.commit()
    result = summary(analytics_client, auth_headers, test_asset.project_id,
                     start=at.replace(tzinfo=timezone.utc).isoformat(),
                     end=(at+timedelta(seconds=15)).replace(tzinfo=timezone.utc).isoformat())
    efficiency = result['efficiency']
    assert efficiency['active_seconds'] == 15  # Union across modes, too.
    assert efficiency['annotation_seconds'] == efficiency['review_seconds'] == 15
    assert efficiency['timed_annotation_events'] == efficiency['timed_review_events'] == 1
    assert efficiency['annotation_per_hour'] == 240
    assert efficiency['review_per_hour'] == 240
    assert efficiency['users'][0]['user_id'] == 1
    all_time = summary(analytics_client, auth_headers, test_asset.project_id)
    assert all_time['workload']['human_annotation_events'] == 2
    assert all_time['efficiency']['timed_annotation_events'] == 1


@pytest.mark.asyncio
async def test_explicit_event_source_wins_and_ai_review_evidence_is_not_counted_twice(
        analytics_client, auth_headers, test_db, test_asset, evidence):
    model = await test_db.scalar(select(Annotation).where(Annotation.annotation_source == 'model'))
    for action, detail in [('approve', {'source': 'manual'}), ('ai_review', {'source': 'ai', 'decision': 'needs_review'})]:
        test_db.add(AnnotationEvent(project_id=test_asset.project_id, asset_id=model.asset_id, user_id=1,
            action=action, detail={'annotation_id': str(model.id), **detail}, created_at=evidence))
    await test_db.commit()
    result = summary(analytics_client, auth_headers, test_asset.project_id,
                     start='2026-10-10T00:00:00Z', end='2026-10-11T00:00:00Z')
    assert result['workload']['human_review_events'] == 2
    assert result['workload']['automatic_review_events'] == 1


def test_heartbeat_cannot_spoof_user_or_target_unrelated_asset(analytics_client, auth_headers, test_asset):
    assert analytics_client.post('/api/analytics/activity', headers=auth_headers,
        json=heartbeat(test_asset, user_id=99)).status_code == 422
    assert analytics_client.post('/api/analytics/activity', headers=auth_headers,
        json=heartbeat(test_asset, asset_id=str(uuid4()))).status_code == 404


@pytest.mark.parametrize('source,comment', [('model', 'AI审核通过：完整'), ('manual', 'AI审核通过：完整')])
@pytest.mark.asyncio
async def test_ai_review_metadata_is_automatic_even_on_human_originals(
        analytics_client, auth_headers, test_db, test_asset, source, comment):
    test_db.add(Annotation(asset_id=test_asset.id, version=1, is_latest=True,
        annotation_data={'boxes': [{'label': '人'}]}, annotation_source=source,
        review_status='approved', reviewer_id=None, review_comment=comment))
    await test_db.commit()
    result = summary(analytics_client, auth_headers, test_asset.project_id)
    assert result['quality']['review_origins'] == {'human': 0, 'automatic': 1, 'unknown': 0}


@pytest.mark.asyncio
async def test_quality_review_origin_prefers_explicit_event_source_over_comment(
        analytics_client, auth_headers, test_db, test_asset):
    annotation = Annotation(asset_id=test_asset.id, version=1, is_latest=True,
        annotation_data={'boxes': [{'label': '人'}]}, annotation_source='manual',
        review_status='approved', reviewer_id=None, review_comment=None)
    test_db.add(annotation)
    await test_db.flush()
    event = AnnotationEvent(project_id=test_asset.project_id, asset_id=test_asset.id, user_id=1,
        action='approve', detail={'annotation_id': str(annotation.id), 'version': 1, 'source': 'ai'})
    test_db.add(event)
    await test_db.commit()
    result = summary(analytics_client, auth_headers, test_asset.project_id)
    assert result['quality']['review_origins']['automatic'] == 1
    assert result['workload']['human_review_events'] == 0
    event.detail = {**event.detail, 'source': 'manual'}
    annotation.review_comment = 'AI审核通过：旧意见'
    await test_db.commit()
    result = summary(analytics_client, auth_headers, test_asset.project_id)
    assert result['quality']['review_origins']['human'] == 1


@pytest.mark.asyncio
async def test_tenant_summary_over_asyncpg_argument_limit_remains_complete(
        test_db, test_engine, test_project, test_user, activity_table):
    """A normal tenant can exceed asyncpg's 32767 bind limit without any filters."""
    from services.annotation_analytics import annotation_analytics
    from schemas.analytics import AnalyticsRange
    count=33000
    # PostgreSQL UUID columns have SQLite numeric affinity; keep bulk fixture IDs textual.
    asset_ids=[UUID('a'+uuid4().hex[1:]) for _ in range(count)]
    annotation_ids=[UUID('a'+uuid4().hex[1:]) for _ in range(count)]
    at=datetime(2026,10,10,4)
    await test_db.execute(Asset.__table__.insert(),[{
        'id':asset_id,'project_id':test_project.id,'original_name':f'{index}.jpg','blob_path':f'{index}.jpg',
        'content_hash':f'scale-{index}','file_size':10,'source_type':'upload'} for index,asset_id in enumerate(asset_ids)])
    await test_db.execute(Annotation.__table__.insert(),[{
        'id':annotation_id,'asset_id':asset_id,'annotation_data':{'boxes':[]},'version':1,'is_latest':True,
        'annotation_source':'manual','review_status':'approved','reviewer_id':test_user.id,'created_at':at}
        for asset_id,annotation_id in zip(asset_ids,annotation_ids)])
    await test_db.execute(AnnotationEvent.__table__.insert(),[{
        'id':UUID('a'+uuid4().hex[1:]),'project_id':test_project.id,'asset_id':asset_id,'user_id':test_user.id,'action':'update',
        'detail':{'annotation_id':str(annotation_id),'source':'manual','previous_version':0},'created_at':at}
        for asset_id,annotation_id in zip(asset_ids,annotation_ids)])
    await test_db.commit()
    parameter_counts=[]
    def enforce_driver_limit(conn,cursor,statement,parameters,context,executemany):
        if not executemany:
            parameter_counts.append(len(parameters))
            assert len(parameters)<=32767,'analytics exceeds asyncpg query argument limit'
    event.listen(test_engine.sync_engine,'before_cursor_execute',enforce_driver_limit)
    try:
        result=await annotation_analytics(test_db,test_user,None,AnalyticsRange())
    finally:
        event.remove(test_engine.sync_engine,'before_cursor_execute',enforce_driver_limit)
    assert result['quality']['total']==result['quality']['approved']==count
    assert result['quality']['negative_samples']==count
    assert result['workload']['human_annotation_events']==count and result['workload']['rework_events']==0
    assert result['efficiency']['active_seconds'] is None
    assert result['efficiency']['users'][0]['annotation_events']==count
    assert max(parameter_counts)<=32767


@pytest.mark.asyncio
async def test_workflow_sources_and_split_analytics(analytics_client,auth_headers,test_db,test_asset):
    asset=test_asset
    test_db.add(Annotation(asset_id=asset.id,version=1,is_latest=True,annotation_source='auto',
        annotation_data={'boxes':[]},review_status='pending'))
    for source,action in [('auto','update'),('import_yolo','create'),('import_yolo','approve'),
                          ('yolo_class_mapping','update'),('manual','approve'),('manual','reject')]:
        test_db.add(AnnotationEvent(project_id=asset.project_id,asset_id=asset.id,user_id=1,action=action,
                                   detail={'source':source}))
    test_db.add(AnnotationEvent(project_id=asset.project_id,asset_id=asset.id,user_id=1,action='approve',
        detail={'source':'manual','comment':'管理员导入已审核的描述标注'}))
    await test_db.commit()

    def part(section):
        res=analytics_client.get('/api/analytics',headers=auth_headers,params={'section':section})
        assert res.status_code==200,res.text
        return res.json()
    work=part('workload')
    assert 'quality' not in work
    w=work['workload']
    assert w['automatic_annotation_events']==1 and w['human_annotation_events']==0
    assert w['human_review_events']==2 and w['human_review_images']==1
    assert w['import_events']==3 and w['batch_events']==1
    assert work['efficiency']['users'][0]['approved_events']==1
    quality=part('quality')
    assert 'workload' not in quality and quality['quality']['sources']['model']==1
    assert analytics_client.get('/api/analytics',headers=auth_headers,params={'section':'bad'}).status_code==422


@pytest.mark.asyncio
async def test_timing_is_scoped_to_asset_and_accounts_for_submission_delay(analytics_client,auth_headers,test_db,test_asset):
    from models.work_session import WorkActivityInterval
    at=datetime(2026,12,1,10)
    other=Asset(project_id=test_asset.project_id,original_name='second.jpg',blob_path='second.jpg',
                content_hash='second',file_size=1,source_type='upload')
    test_db.add(other)
    await test_db.flush()
    for asset,offset in [(test_asset,10.2),(other,8),(test_asset,14)]:
        test_db.add(AnnotationEvent(project_id=asset.project_id,asset_id=asset.id,user_id=1,action='approve',
            created_at=at+timedelta(seconds=offset),detail={'source':'manual'}))
    test_db.add(WorkActivityInterval(project_id=test_asset.project_id,asset_id=test_asset.id,
        user_id=1,session_id=uuid4(),sequence=1,activity='annotation',started_at=at,ended_at=at+timedelta(seconds=10)))
    await test_db.commit()
    report=summary(analytics_client,auth_headers,test_asset.project_id)
    row=report['efficiency']['users'][0]
    assert row['timed_review_events']==1 and row['review_events']==3
    assert row['review_seconds']==row['active_seconds']==10
    assert row['annotation_seconds'] is None and row['review_per_hour']==360

@pytest.mark.asyncio
async def test_combined_effort_history_and_measured_submission(analytics_client,auth_headers,test_db,test_asset):
    from models.work_session import WorkActivityInterval
    asset=test_asset
    at=datetime(2026,12,15,1)
    session=str(uuid4())
    def add(action,offset,version,**extra):
        test_db.add(AnnotationEvent(project_id=asset.project_id,asset_id=asset.id,user_id=1,action=action,
            detail=dict(source='manual',annotation_id=str(UUID(int=version)),**extra),created_at=at+timedelta(seconds=offset)))
    add('approve',0,1)
    add('update',4,2)
    add('approve',4.09,2)
    add('reject',7.09,3)
    add('create',87,4)
    stamp={'session_id':session,'sequence':2}
    add('update',95,5,work_session=stamp)
    add('approve',99,5,work_session=stamp)
    for i,(start,end) in enumerate([(87,91),(90,94)]):
        test_db.add(WorkActivityInterval(project_id=asset.project_id,asset_id=asset.id,user_id=1,
            session_id=UUID(session),sequence=i+1,activity='review',started_at=at+timedelta(seconds=start),ended_at=at+timedelta(seconds=end)))
    await test_db.commit()
    result=summary(analytics_client,auth_headers,asset.project_id)
    report=result['efficiency']['operations']
    assert report['combined']['count']==2 and report['combined']['images']==1
    assert report['review']['images']==report['annotation']['images']==1
    assert result['workload']['human_processed_images']==1
    assert result['efficiency']['users'][0]['processed_images']==1
    assert result['efficiency']['users'][0]['by_date']==result['efficiency']['by_date']
    assert result['efficiency']['by_date']['2026-12-15'] == result['efficiency']['by_project'][str(asset.project_id)] == {
        'images':1, 'count':5, 'measured_count':1, 'measured_seconds':7, 'estimated_count':2, 'estimated_seconds':7}
    assert report['combined']['measured_seconds']==7
    assert report['combined']['estimated_seconds']==4
    assert report['review']['estimated_seconds']==3
    assert report['review']['untracked']==1 and report['annotation']['untracked']==1
    assert report['review']['rejected']==1
    assert result['workload']['human_annotation_events']==3 and result['workload']['human_review_events']==4
    assert result['efficiency']['users'][0]['operations']==report


def test_session_bound_to_saved_version_and_review(client,auth_headers,test_asset):
    activity=heartbeat(test_asset)
    stamp={'session_id':activity['session_id'],'sequence':1}
    payload=dict(asset_id=str(test_asset.id),kind='detection',annotation_data={'boxes':[]},work_session=stamp)
    assert client.post('/api/annotations',json={**payload,'work_session':{**stamp,'sequence':-1}},
                       headers=auth_headers).status_code==422
    assert client.post('/api/analytics/activity',json=activity,headers=auth_headers).status_code==200
    saved=client.post('/api/annotations',headers=auth_headers,json=payload)
    assert saved.status_code==201,saved.text
    review=client.post('/api/annotations/'+saved.json()['id']+'/review',headers=auth_headers,
        json=dict(kind='detection',approved=True,work_session=stamp))
    assert review.status_code==200,review.text
    report=summary(client,auth_headers,test_asset.project_id)['efficiency']['operations']
    assert report['combined']['measured_seconds']==20 and report['combined']['measured_count']==1
    assert report['annotation']['count']==report['review']['count']==0


def test_history_never_joins_different_versions_people_or_projects():
    from types import SimpleNamespace
    from services.work_effort import summarize_operations
    def op(at,kind,version,project=1,user=1,stamp=None):
        return SimpleNamespace(user_id=user,asset_id=project,project_id=project,annotation_id=version,
            action=kind,created_at=datetime(2026,12,1)+timedelta(seconds=at),work_session=stamp)
    users,totals,_,_=summarize_operations([
        op(0,'create',1),op(1,'approve',2),op(5,'update',3),
        op(6,'approve',3,user=2),op(7,'approve',3,project=2),
        op(9,'update',4,project=2,stamp={'session_id':'missing','sequence':1}),
    ],[])
    assert totals['combined']['count']==0
    assert totals['annotation']['estimated_seconds']==4 and totals['annotation']['untracked']==2
    assert totals['review']['estimated_seconds']==1 and users[2]['operations']['review']['untracked']==1
