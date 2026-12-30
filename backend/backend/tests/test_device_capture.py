"""Device capture uses temporary state and never a real upstream."""
import threading
import time
from collections import Counter

import pytest
from flask import Flask
from integrations.smarteye import device_capture as capture
from integrations.smarteye import runtime
from sqlalchemy import create_engine, event, update
from integrations.smarteye.management_schema import devices


@pytest.fixture
def capture_client(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, '_platform_tokens', {})
    monkeypatch.setattr(capture, '_platform_token_locks', {})
    engine = create_engine(f"sqlite:///{tmp_path / 'capture.db'}")
    runtime.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(devices.insert().values(tenant_id=1, plat_id='p', device_id='d', payload={}))
    monkeypatch.setattr(runtime, '_runtime', runtime.Runtime(engine, tmp_path / 'storage'))
    monkeypatch.setattr(capture, 'get_platform', lambda key: {'plat_id': key, 'platform_name': 'test', 'base_url': 'http://fixture', 'state': '1'})
    monkeypatch.setattr(capture, 'get_device', lambda *args: {'device_id': args[-1]})
    monkeypatch.setattr(capture, 'list_platforms_internal', lambda: [capture.get_platform('p')])
    app = Flask(__name__)
    capture.register_routes(app)
    token = runtime.actor.set({'tenant_id': 1, 'user_id': 1, 'role': 'admin'})
    yield app.test_client()
    runtime.actor.reset(token)
    engine.dispose()


def schedule(client, **changes):
    return client.post('/device-capture/schedules', json={
        'name': '定时拉图', 'devices': [{'plat_id': 'p', 'device_id': 'd'}],
        'interval_minutes': 1, 'enabled': False, **changes})


def test_schedule_crud_and_validation(capture_client):
    assert schedule(capture_client, interval_minutes=0).status_code == 400
    assert schedule(capture_client, devices=[]).status_code == 400
    response = schedule(capture_client)
    assert response.status_code == 201
    item = response.json['data']
    assert not item['enabled'] and not item['running']
    assert capture_client.get('/device-capture/schedules').json['data'][0]['sched_id'] == item['sched_id']
    assert capture_client.delete('/device-capture/schedules/' + item['sched_id']).status_code == 200
    assert capture_client.get('/device-capture/schedules').json['data'] == []


def test_schedule_validates_large_device_selection_in_one_query(capture_client):
    selection = [{'plat_id': 'p', 'device_id': str(index)} for index in range(679)]
    engine = runtime.get_runtime().engine
    with engine.begin() as conn:
        conn.execute(devices.insert(), [dict(device, tenant_id=1, payload={}) for device in selection])
        conn.execute(devices.insert().values(plat_id='p', device_id='elsewhere', tenant_id=2, payload={}))
    device_reads = []

    @event.listens_for(engine, 'before_cursor_execute')
    def record_device_reads(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith('SELECT') and devices.name in statement:
            device_reads.append(statement)

    response = schedule(capture_client, devices=selection + [selection[0]])
    assert response.status_code == 201
    assert response.json['data']['devices'] == selection
    assert len(device_reads) == 1
    assert schedule(capture_client, devices=selection + [{'plat_id': 'p', 'device_id': 'elsewhere'}]).status_code == 400


def test_schedule_splits_large_selection_atomically(capture_client):
    selection = [{'plat_id': 'p', 'device_id': str(index)} for index in range(2653)]
    with runtime.get_runtime().engine.begin() as conn:
        conn.execute(devices.insert(), [dict(device, tenant_id=1, payload={}) for device in selection])

    invalid_selection = selection[:-1] + [{'plat_id': 'p', 'device_id': 'missing'}]
    assert schedule(capture_client, devices=invalid_selection, split_devices=True).status_code == 400
    assert capture_client.get('/device-capture/schedules').json['data'] == []

    response = schedule(capture_client, devices=selection + [selection[-1]], split_devices=True, enabled=True)
    assert response.status_code == 201
    items = response.json['data']
    assert [len(item['devices']) for item in items] == [1000, 1000, 653]
    assert [device for item in items for device in item['devices']] == selection
    assert [item['name'] for item in items] == [f'定时拉图 ({index}/3)' for index in range(1, 4)]
    assert all(item['enabled'] and item['interval_seconds'] == 60 for item in items)
    assert len(capture_client.get('/device-capture/schedules').json['data']) == 3
    single = schedule(capture_client, devices=selection)
    assert single.status_code == 201
    assert single.json['data']['devices'] == selection


@pytest.mark.parametrize('state', ['0', 'deleted', None])
def test_schedule_rejects_disabled_platform(capture_client, monkeypatch, state):
    monkeypatch.setattr(capture, 'get_platform', lambda key: {'plat_id': key, 'state': state})
    response = schedule(capture_client, enabled=True)
    assert response.status_code == 400
    assert capture_client.get('/device-capture/schedules').json['data'] == []


def test_schedule_rejects_name_only_identity(capture_client):
    with runtime.get_runtime().engine.begin() as conn:
        conn.execute(update(devices).where(devices.c.tenant_id==1, devices.c.plat_id=='p', devices.c.device_id=='d').values(payload={'identity_kind':'name'}))
    assert schedule(capture_client,enabled=True).status_code==400


def test_schedule_admin_and_tenant_isolation(capture_client):
    item = schedule(capture_client).json['data']
    token = runtime.actor.set({'tenant_id': 2, 'user_id': 2, 'role': 'admin'})
    try:
        assert capture_client.get('/device-capture/schedules').json['data'] == []
        assert capture_client.post('/device-capture/schedules/' + item['sched_id'] + '/start').status_code == 404
    finally:
        runtime.actor.reset(token)
    token = runtime.actor.set({'tenant_id': 1, 'user_id': 2, 'role': 'annotator'})
    try:
        assert schedule(capture_client).status_code == 403
    finally:
        runtime.actor.reset(token)


def test_failed_device_does_not_advance_cursor(capture_client, monkeypatch):
    item = schedule(capture_client).json['data']
    monkeypatch.setattr(capture, '_capture_device', lambda *args: (_ for _ in ()).throw(RuntimeError('upstream failed')))
    capture._run_schedule(item['sched_id'])
    result = capture._get(item['sched_id'])
    assert not result.get('cursors')
    assert result['last_error'] == '设备抓图失败，请检查平台、图片或入库配置'
    assert result['device_results'][0]['status'] == 'failed'
    assert runtime.get_runtime().get(result['last_task_id'])['status'] == 'failed'
    starts = []
    monkeypatch.setattr(capture, '_capture_device', lambda task, owner, device, start, end: starts.append(start) or {'downloaded': 0})
    capture._run_schedule(item['sched_id'])
    assert starts == [result['created_at'] - 60]


def test_success_advances_cursor_only_after_full_device(capture_client, monkeypatch):
    item = schedule(capture_client).json['data']
    monkeypatch.setattr(capture, '_capture_device', lambda *args: {'downloaded': 2, 'representative_blob_path': 'images/test.png'})
    capture._run_schedule(item['sched_id'])
    result = capture._get(item['sched_id'])
    assert result['cursors']['["p","d"]'] == result['last_run']
    assert result['device_results'][0]['downloaded'] == 2
    assert runtime.get_runtime().get(result['last_task_id'])['status'] == 'completed'


def test_three_plans_share_platform_limit(capture_client, monkeypatch):
    by_platform = {platform: [dict(plat_id=platform, device_id=str(i)) for i in range(5)] for platform in ('p', 'q')}
    with runtime.get_runtime().engine.begin() as conn:
        conn.execute(devices.insert(), [dict(device, tenant_id=1, payload={})
            for group in by_platform.values() for device in group])
    monkeypatch.setattr(capture, 'list_platforms_internal', lambda: [capture.get_platform(p) for p in by_platform])
    plan_ids = [schedule(capture_client, devices=by_platform[p]).json['data']['sched_id'] for p in ('p', 'p', 'q', 'q')]
    current, peak = Counter(), Counter()
    lock, release, platforms_running = threading.Lock(), threading.Event(), threading.Event()

    def fetch(task, owner, device, start, end):
        assert runtime.execution.get()[0] == task
        platform = device['plat_id']
        with lock:
            current[platform] += 1
            peak[platform] = max(peak[platform], current[platform])
            if current['q'] >= 2 and current['p'] >= 2:
                platforms_running.set()
        try:
            assert release.wait(5)
            return {'downloaded': 1}
        finally:
            with lock:
                current[platform] -= 1

    monkeypatch.setattr(capture, '_capture_device', fetch)
    try:
        assert all(capture._submit(sched_id) for sched_id in plan_ids[:3])
        assert not capture._submit(plan_ids[3])
        assert platforms_running.wait(5)
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(capture._get(s)['running'] for s in plan_ids[:3]):
            time.sleep(.01)
        assert peak == {'p': 2, 'q': 2}
        for sched_id in plan_ids[:3]:
            plan = capture._get(sched_id)
            assert not plan['running']
            assert len(plan['cursors']) == len(plan['device_results']) == 5
            assert runtime.get_runtime().get(plan['last_task_id'])['status'] == 'completed'
    finally:
        release.set()
        capture.shutdown_worker()


def test_restart_disables_schedule_and_active_platform_reference(capture_client):
    item = schedule(capture_client, enabled=True).json['data']
    assert capture.platform_in_use('p')
    capture.start_worker()
    try:
        result = capture._get(item['sched_id'])
        assert not result['enabled'] and not result['running']
        assert '重启' in result['last_error']
        assert not capture.platform_in_use('p')
    finally:
        capture.shutdown_worker()


def test_destination_must_exist_in_actor_tenant(capture_client, monkeypatch):
    import uuid
    from models import Base, Tenant, Project, ImageCollection
    engine = runtime.get_runtime().engine
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[t] for t in ('tenants', 'projects', 'image_collections')])
    assert schedule(capture_client, project_id='invalid').status_code == 400
    assert schedule(capture_client, project_id='00000000-0000-0000-0000-000000000001').status_code == 400
    assert schedule(capture_client, collection_id='00000000-0000-0000-0000-000000000001').status_code == 400
    project_id, collection_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(Tenant.__table__.insert().values(id=2, tenant_name='other'))
        conn.execute(Project.__table__.insert().values(id=project_id, tenant_id=2, project_name='foreign', task_type='detection'))
        conn.execute(ImageCollection.__table__.insert().values(id=collection_id, tenant_id=2, name='foreign'))
    assert schedule(capture_client, project_id=str(project_id)).status_code == 400
    assert schedule(capture_client, collection_id=str(collection_id)).status_code == 400


def test_latest_capture_does_not_page_through_history(capture_client, monkeypatch):
    from integrations.smarteye.api import ledger_image_downloader as ledger, smart_search
    monkeypatch.setattr(smart_search, 'login_platform', lambda platform: {'success': True})
    calls, saves = [], []
    def query(base, token, device, start, end, current, page_size=100, **kwargs):
        calls.append(current)
        return ([{'backPath': '/image.jpg'}], 101) if current == 1 else ([], 101)
    monkeypatch.setattr(ledger, 'query_ledger_record_page', query)
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def raise_for_status(self): pass
    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, *args, **kwargs): return Response()
    monkeypatch.setattr(capture.requests, 'Session', Session)
    monkeypatch.setattr(capture, 'response_bytes', lambda response: b'image')
    monkeypatch.setattr(runtime.get_runtime(), 'save_image', lambda *args, **kwargs: saves.append(args) or 'images/a.jpg')
    item = schedule(capture_client).json['data']
    capture._run_schedule(item['sched_id'])
    result = capture._get(item['sched_id'])
    assert calls == [1] and len(saves) == 1
    assert result['cursors'] and not result['last_error']


def test_stop_cancels_active_task_and_prevents_late_cursor(capture_client, monkeypatch):
    item = schedule(capture_client).json['data']
    def cancelled(task_id, *args):
        response = capture_client.post('/device-capture/schedules/' + item['sched_id'] + '/stop')
        assert response.status_code == 200
        assert capture_client.post('/device-capture/schedules/' + item['sched_id'] + '/start').status_code == 200
        assert not capture._submit(item['sched_id'])
        return {'downloaded': 1}
    monkeypatch.setattr(capture, '_capture_device', cancelled)
    capture._run_schedule(item['sched_id'])
    result = capture._get(item['sched_id'])
    assert not result['cursors'] and result['enabled'] and not result['running']
    assert runtime.get_runtime().get(result['last_task_id'])['status'] == 'cancelled'


def test_stop_leaves_waiting_devices_unstarted(capture_client, monkeypatch):
    selection = [dict(plat_id='p', device_id=str(i)) for i in range(5)]
    with runtime.get_runtime().engine.begin() as conn:
        conn.execute(devices.insert(), [dict(device, tenant_id=1, payload={}) for device in selection])
    sched_id = schedule(capture_client, devices=selection).json['data']['sched_id']
    started, running, release = [], threading.Event(), threading.Event()
    lock = threading.Lock()

    def fetch(task, owner, device, start, end):
        with lock:
            started.append(device)
            if len(started) == 2:
                running.set()
        assert release.wait(5)
        return {'downloaded': 1}

    monkeypatch.setattr(capture, '_capture_device', fetch)
    try:
        assert capture._submit(sched_id)
        assert running.wait(5)
        assert capture_client.post(f'/device-capture/schedules/{sched_id}/stop').status_code == 200
    finally:
        release.set()
        capture.shutdown_worker()
    assert len(started) == 2
    assert not capture._get(sched_id)['cursors']


def test_compound_device_cursor_keys_do_not_collide(capture_client, monkeypatch):
    selection = [{'plat_id': 'a:b', 'device_id': 'c'}, {'plat_id': 'a', 'device_id': 'b:c'}]
    monkeypatch.setattr(capture, 'list_platforms_internal', lambda: [capture.get_platform(key) for key in ('a:b', 'a')])
    with runtime.get_runtime().engine.begin() as conn:
        conn.execute(devices.insert(), [dict(device, tenant_id=1, payload={}) for device in selection])
    item = schedule(capture_client, devices=selection).json['data']
    monkeypatch.setattr(capture, '_capture_device', lambda *args: {'downloaded': 1})
    capture._run_schedule(item['sched_id'])
    assert len(capture._get(item['sched_id'])['cursors']) == 2


@pytest.mark.parametrize('failure', [capture.requests.Timeout('https://fixture/?signature=SECRET'), capture.requests.HTTPError('https://fixture/?token=SECRET'), RuntimeError('password=SECRET')])
def test_upstream_error_never_exposes_sensitive_details(capture_client, monkeypatch, failure):
    item = schedule(capture_client).json['data']
    monkeypatch.setattr(capture, '_capture_device', lambda *args: (_ for _ in ()).throw(failure))
    capture._run_schedule(item['sched_id'])
    result = capture._get(item['sched_id'])
    task = runtime.get_runtime().get(result['last_task_id'])
    assert 'SECRET' not in str(result) + str(task)


def test_collector_filters_latest_without_falling_back_to_older_images(capture_client, monkeypatch):
    from integrations.smarteye.api import ledger_image_downloader as ledger, smart_search
    monkeypatch.setattr(smart_search, 'login_platform', lambda platform: {'success': True})
    windows = []
    def query(base, token, device, start, end, current, page_size=100, **kwargs):
        windows.append((start, end))
        return ([{'backPath': '/image-' + str(i) + '.jpg'} for i in range(100)], 101) if current == 1 else ([{'backPath': '/older.jpg'}], 101)
    monkeypatch.setattr(ledger, 'query_ledger_record_page', query)
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def raise_for_status(self): pass
    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, *args, **kwargs): return Response()
    monkeypatch.setattr(capture.requests, 'Session', Session)
    monkeypatch.setattr(capture, 'response_bytes', lambda response: b'image')
    saves = iter([None, 'images/newest.jpg'] + ['images/older.jpg'] * 99)
    monkeypatch.setattr(runtime.get_runtime(), 'save_image', lambda *args, **kwargs: next(saves))
    runtime.get_runtime().create('fixed-time', 'device-capture', {'status': 'pending'}, runtime.actor.get())
    result = runtime.tracked_run(lambda task: capture._capture_device(task, runtime.actor.get(), {'plat_id': 'p', 'device_id': 'd'}, 0, 60), 'fixed-time')
    assert windows == [(None, None)]
    assert result['downloaded'] == 0 and result['filtered'] == 1


@pytest.mark.parametrize('record,expected_status', [({'success': False}, 'completed'), ({'success': True}, 'failed'), ({}, 'failed')])
def test_failed_capture_is_skipped_but_success_without_path_fails(capture_client, monkeypatch, record, expected_status):
    from integrations.smarteye.api import ledger_image_downloader as ledger, smart_search
    monkeypatch.setattr(smart_search, 'login_platform', lambda platform: {'success': True})
    monkeypatch.setattr(ledger, 'query_ledger_record_page', lambda *args, **kwargs: ([record], 1))
    item = schedule(capture_client).json['data']
    capture._run_schedule(item['sched_id'])
    result = capture._get(item['sched_id'])
    assert runtime.get_runtime().get(result['last_task_id'])['status'] == expected_status
    device_result = result['device_results'][0]
    if expected_status == 'completed':
        assert device_result['downloaded'] == 0 and device_result['filtered'] == 0
        assert device_result['skipped'] == 1
        assert result['cursors']
    else:
        assert not result['cursors']


def test_latest_capture_never_scans_older_failed_records(capture_client, monkeypatch):
    from integrations.smarteye.api import ledger_image_downloader as ledger, smart_search
    monkeypatch.setattr(smart_search, 'login_platform', lambda platform: {'success': True})
    calls = []
    def page(*args, **kwargs):
        current = args[-2]
        calls.append(current)
        return ([{'success': False}] * (100 if current == 1 else 1), 101)
    monkeypatch.setattr(ledger, 'query_ledger_record_page', page)
    item = schedule(capture_client).json['data']
    capture._run_schedule(item['sched_id'])
    result = capture._get(item['sched_id'])
    assert calls == [1]
    assert result['device_results'][0]['skipped'] == 1 and result['cursors']


def test_capture_task_pages_and_active_scope(capture_client):
    def job(i, **changes):
        values = dict(task_id=str(i), kind='device-capture', tenant_id=1, user_id=1, status='completed',
                      project_id=None, payload={'created_at': f'2026-12-{i:02d}'})
        return {**values, **changes}
    with runtime.get_runtime().engine.begin() as conn:
        conn.execute(runtime.jobs.insert(), [job(i) for i in range(1, 13)] + [
            job(13, tenant_id=2, status='running'), job(14, kind='device-scenes', status='running'),
            job(15, kind='tool', status='running'), job(16, payload={'vector_test': True})])
    def read(**params):
        result = capture_client.get('/device-capture/tasks', query_string=params)
        assert result.status_code == 200, result.data
        return result.json['data']
    assert [item['task_id'] for item in read()['items']] == ['14']
    assert len(read(last='2')['items']) == 2
    first, second = read(page=1), read(page=2)
    assert first['total'] == 13 and len(first['items']) == 10 and len(second['items']) == 3
    assert [r['task_id'] for r in first['items']+second['items']] == ['14']+[str(i) for i in range(12,0,-1)]
    assert read(page=1, project_id='other')['total'] == 1
    with runtime.get_runtime().engine.begin() as conn:
        conn.execute(update(runtime.jobs).where(runtime.jobs.c.task_id == '2').values(
            payload={'device_results': [{'status':'completed', 'downloaded':3}, {'status':'failed'}]}))
    compact = next(i for i in read(last='2', compact=1)['items'] if i['task_id']=='2')
    assert compact['capture_summary'] == {'completed':1, 'failed':1, 'downloaded':3}
    assert 'device_results' not in compact and len(runtime.get_runtime().get('2')['device_results']) == 2
    assert schedule(capture_client).status_code == 201
    plan = capture_client.get('/device-capture/schedules?compact=1').json['data'][0]
    assert plan['device_count'] == 1 and 'devices' not in plan
    assert len(capture_client.get('/device-capture/schedules').json['data'][0]['devices']) == 1
    for query in ('page=-1', 'page=bad', 'vector_test=1'):
        assert capture_client.get('/device-capture/tasks?'+query).status_code == 400
