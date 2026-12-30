"""Persistent schedules for collecting existing device captures, never triggering cameras."""
import hashlib
import json
import logging
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import wraps
from itertools import islice
from urllib.parse import urljoin

import requests
from flask import jsonify, request
from sqlalchemy import func, or_, delete, insert, select, tuple_, update

from integrations.smarteye.management import get_device, get_platform, list_platforms_internal, ERRORS
from integrations.smarteye.management_schema import capture_schedules, devices as device_registry
from integrations.smarteye.runtime import ContextExecutor, jobs, actor, execution, get_runtime, response_bytes, tracked_run, device_source

_lock = threading.RLock()
_active = set()
_stop = threading.Event()
_thread = None
_pool = None
_platform_tokens = {}
_platform_token_locks = {}
_token_guard = threading.Lock()
_DEVICES_PER_SCHEDULE = 1000
_MAX_RUNNING_SCHEDULES = 3
_DEVICES_IN_FLIGHT_PER_SCHEDULE = 4
_DEVICES_IN_FLIGHT_PER_PLATFORM = 2
_platform_slots = {}



class CaptureError(RuntimeError):
    """Only fixed messages from this module may be exposed to the UI."""


def _safe_error(exc):
    logging.getLogger(__name__).debug('Device capture error category: %s', type(exc).__name__)
    if isinstance(exc, CaptureError):
        return str(exc)
    if isinstance(exc, requests.Timeout):
        return '设备抓图请求超时，请检查平台网络'
    if isinstance(exc, requests.RequestException):
        return '设备抓图请求失败，请检查平台服务'
    return '设备抓图失败，请检查平台、图片或入库配置'


def _capture_token(key, platform, expired=None):
    from integrations.smarteye.api.smart_search import login_platform
    with _token_guard:
        lock = _platform_token_locks.setdefault(key, threading.Lock())
    with lock:
        token = _platform_tokens.get(key)
        # Upstream authentication decides expiry; expire_time is only an estimate.
        if token is not None and token is not expired:
            return token
        _platform_tokens.pop(key, None)
        token = login_platform(platform)
        if not token.get('success'):
            raise CaptureError('平台登录失败：' + ERRORS.get(token.get('error_kind'), '请检查平台响应和登录配置'))
        _platform_tokens[key] = token
        return token


def _get(sched_id):
    with get_runtime().engine.connect() as conn:
        row = conn.execute(select(capture_schedules).where(capture_schedules.c.sched_id == sched_id)).mappings().first()
    return {**row['payload'], 'sched_id': sched_id, 'tenant_id': row['tenant_id']} if row else None


def _save(item):
    with get_runtime().engine.begin() as conn:
        conn.execute(update(capture_schedules).where(capture_schedules.c.sched_id == item['sched_id']).values(payload=item))


def _interval_seconds(item):
    return item['interval_seconds'] if 'interval_seconds' in item else item['interval_minutes'] * 60


def _public(item):
    seconds = _interval_seconds(item)
    return {**{key: value for key, value in item.items() if key not in ('owner', 'tenant_id', 'cursors', 'cancel_requested')},
            'interval_seconds': seconds, 'interval_minutes': seconds / 60}


def _items(tenant_id=None):
    query = select(capture_schedules)
    if tenant_id is not None:
        query = query.where(capture_schedules.c.tenant_id == tenant_id)
    with get_runtime().engine.connect() as conn:
        return [{**row['payload'], 'sched_id': row['sched_id'], 'tenant_id': row['tenant_id']}
                for row in conn.execute(query).mappings()]


def platform_in_use(plat_id):
    return any((item['enabled'] or item['running'] or item['sched_id'] in _active) and any(d['plat_id'] == plat_id for d in item['devices'])
               for item in _items())


def _admin(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        owner = actor.get()
        if not owner or owner.get('role') != 'admin':
            return jsonify(code=1, message='仅管理员可管理设备抓图'), 403
        try:
            return fn(*args, **kwargs)
        except (ValueError, TypeError, KeyError) as exc:
            return jsonify(code=1, message=str(exc)), 400
    return wrapped


def _owned(sched_id):
    item = _get(sched_id)
    return item if item and item['tenant_id'] == actor.get()['tenant_id'] else None


def _destination(body, owner):
    from models import Project, ImageCollection
    result = {**owner}
    for key in ('project_id', 'collection_id', 'min_long_edge'):
        result.pop(key, None)
    if type(body.get('vector_test', False)) is not bool:
        raise ValueError('测试用途无效')
    if body.get('vector_test'):
        if not body.get('project_id') or body.get('collection_id'):
            raise ValueError('检索测试拉图需要关联项目，并使用项目的测试数据')
        result['vector_test'] = True
    with get_runtime().engine.connect() as conn:
        for key, model in (('project_id', Project), ('collection_id', ImageCollection)):
            value = body.get(key)
            if value:
                value = uuid.UUID(str(value))
                table = model.__table__
                if not conn.execute(select(table.c.id).where(table.c.id == value, table.c.tenant_id == owner['tenant_id'])).first():
                    raise ValueError('项目或图片集不存在')
                result[key] = str(value)
            else:
                result.pop(key, None)
    minimum = body.get('min_long_edge')
    if minimum is not None:
        if type(minimum) is not int or not 0 <= minimum <= 32768:
            raise ValueError('长边阈值须在0至32768之间')
        result['min_long_edge'] = minimum
    return result


def register_routes(app):
    @app.get('/device-capture/tasks')
    @_admin
    def capture_tasks():
        tenant = actor.get()['tenant_id']
        runtime = get_runtime()
        project = request.args.get('project_id')
        page = int(request.args.get('page', 0))
        if page < 0 or page > 214748364:
            raise ValueError('分页参数无效')
        payload = jobs.c.payload
        filters = [jobs.c.tenant_id == tenant, jobs.c.kind.in_(['device-capture', 'device-sync', 'device-scenes'])]
        if not page:
            active = jobs.c.status.in_(['pending', 'processing', 'running'])
            if request.args.get('last'):
                active = or_(active, jobs.c.task_id == request.args['last'])
            filters.append(active)
        if request.args.get('vector_test') == '1':
            if not project:
                raise ValueError('请选择项目')
            filters.extend([jobs.c.kind == 'device-capture', jobs.c.project_id == project,
                            payload['vector_test'].as_boolean().is_(True)])
        else:
            filters.append(payload['vector_test'].as_boolean().is_not(True))
            if page and project:
                filters.append(or_(jobs.c.kind != 'device-capture', jobs.c.project_id == project,
                                   payload['check_task_id'].as_string().is_not(None)))
        query = select(jobs).where(*filters)
        total = None
        with runtime.engine.connect() as conn:
            if page:
                query = query.add_columns(func.count().over().label("total"))
                batch = jobs.c.status.in_(['pending', 'running', 'processing']) & payload['check_task_id'].as_string().is_not(None)
                query = query.order_by(batch.desc(), payload['created_at'].as_string().desc().nulls_last(),
                                       jobs.c.task_id).offset((page-1)*10).limit(10)
            selected = conn.execute(query).mappings().all()
            if page:
                total = selected[0]['total'] if selected else (
                    conn.scalar(select(func.count()).select_from(jobs).where(*filters)) if page > 1 else 0)
            rows = [runtime._task(row) for row in selected]
            checks = {r['check_task_id'] for r in rows if r.get('stage') == 'platform-check' and r.get('check_task_id')}
            if checks:
                check_query = select(jobs.c.task_id, jobs.c.payload).where(
                    jobs.c.tenant_id == tenant, jobs.c.kind == 'platform-check', jobs.c.task_id.in_(checks))
                states = dict(conn.execute(check_query).all())
                for row in rows:
                    if row.get('stage') == 'platform-check' and row.get('check_task_id') in states:
                        check = states[row['check_task_id']]
                        row.update(progress=check.get('progress'), message=check.get('message'))
        if request.args.get('compact') == '1':
            for row in rows:
                row.pop('collection_policies', None)
                if row['kind'] == 'device-capture':
                    results = row.pop('device_results', None)
                    if results:
                        row['capture_summary'] = dict(
                            completed=sum(item.get('status') == 'completed' for item in results),
                            failed=sum(item.get('status') == 'failed' for item in results),
                            downloaded=sum(item.get('downloaded') or item.get('downloaded_count') or 0 for item in results))
        return jsonify(code=0, data=dict(items=runtime.with_project_names(rows, tenant), total=total))

    @app.route('/device-capture/schedules', methods=['GET', 'POST'])
    @_admin
    def device_capture_schedules():
        owner = actor.get()
        if request.method == 'GET':
            vector_test = request.args.get('vector_test') == '1'
            project_id = request.args.get('project_id')
            rows = [_public(item) for item in _items(owner['tenant_id'])
                    if bool(item.get('vector_test')) == vector_test and (not vector_test or item['project_id'] == project_id)]
            if request.args.get('compact') == '1':
                for row in rows:
                    row['device_count'] = len(row.pop('devices', []))
                    row.pop('device_results', None)
                    row.pop('collection_policies', None)
            return jsonify(code=0, data=get_runtime().with_project_names(rows, owner['tenant_id']))
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError('请求须为JSON对象')
        name, devices, interval = body.get('name'), body.get('devices'), body.get('interval_seconds')
        if not isinstance(name, str) or not name.strip() or len(name) > 160:
            raise ValueError('请输入不超过160字的名称')
        if 'interval_seconds' not in body and 'interval_minutes' in body:
            minutes = body['interval_minutes']
            if type(minutes) is not int or not 1 <= minutes <= 525600:
                raise ValueError('执行间隔须为1至525600分钟')
            interval = minutes * 60
        if type(interval) is not int or not 1 <= interval <= 31536000:
            raise ValueError('执行间隔须为1至31536000秒')
        split_devices = body.get('split_devices', False)
        if type(split_devices) is not bool:
            raise ValueError('是否拆分计划须为布尔值')
        if not isinstance(devices, list) or not devices:
            raise ValueError('请选择设备')
        selected = {}
        for device in devices:
            if not isinstance(device, dict) or not isinstance(device.get('plat_id'), str) or not isinstance(device.get('device_id'), str):
                raise ValueError('设备参数无效')
            key = (device['plat_id'], device['device_id'])
            selected[key] = {'plat_id': key[0], 'device_id': key[1]}
        platforms = {row['plat_id']: row for row in reversed(list_platforms_internal())}
        keys = list(selected)
        batches = [keys[start:start + _DEVICES_PER_SCHEDULE] for start in range(0, len(keys), _DEVICES_PER_SCHEDULE)]
        if type(body.get('enabled', False)) is not bool:
            raise ValueError('启用状态无效')
        destination = _destination(body, owner)
        items = []
        now = time.time()
        with get_runtime().engine.connect() as conn:
            for batch in batches:
                registered = {(plat_id, device_id): payload for plat_id, device_id, payload in conn.execute(
                    select(device_registry.c.plat_id, device_registry.c.device_id, device_registry.c.payload).where(
                        device_registry.c.tenant_id == owner['tenant_id'],
                        tuple_(device_registry.c.plat_id, device_registry.c.device_id).in_(batch)))}
                for key in batch:
                    platform = platforms.get(key[0])
                    if not platform or key not in registered:
                        raise ValueError('平台或设备不存在')
                    if registered[key].get('identity_kind') == 'name':
                        raise ValueError('名称分组没有真实设备ID，不能创建定时抓图')
                    if str(platform.get('state')) != '1':
                        raise ValueError('平台未启用')
        # Existing clients may explicitly request separate plans.
        plans = batches if split_devices else [keys]
        for index, batch in enumerate(plans, 1):
            suffix = f' ({index}/{len(plans)})' if len(plans) > 1 else ''
            item = dict(sched_id=str(uuid.uuid4()), tenant_id=owner['tenant_id'], name=name.strip()[:160-len(suffix)] + suffix,
                        devices=[selected[key] for key in batch], interval_seconds=interval, owner=destination,
                        project_id=destination.get('project_id'), collection_id=destination.get('collection_id'),
                        min_long_edge=destination.get('min_long_edge'), enabled=body.get('enabled', False),
                        running=False, last_task_id=None, last_run=None, created_at=now, next_run=now, last_error='', cursors={}, device_results=[])
            if destination.get('vector_test'):
                item['vector_test'] = True
            items.append(item)
        with get_runtime().engine.begin() as conn:
            conn.execute(insert(capture_schedules), [
                dict(sched_id=item['sched_id'], tenant_id=owner['tenant_id'], payload=item) for item in items])
        return jsonify(code=0, data=[_public(item) for item in items] if split_devices else _public(items[0])), 201

    @app.route('/device-capture/schedules/<sched_id>', methods=['DELETE'])
    @app.route('/device-capture/schedules/<sched_id>/<action>', methods=['POST'])
    @_admin
    def device_capture_action(sched_id, action=None):
        with _lock:
            item = _owned(sched_id)
            if not item:
                return jsonify(code=1, message='抓图计划不存在'), 404
            if request.method == 'DELETE' or action == 'stop':
                item['enabled'] = False
                item['cancel_requested'] = True
                if item.get('last_task_id') and item['running']:
                    get_runtime().cancel(item['last_task_id'])
                _save(item)
                if request.method == 'DELETE':
                    if item['running']:
                        return jsonify(code=1, message='请等待当前抓图停止后删除'), 409
                    with get_runtime().engine.begin() as conn:
                        conn.execute(delete(capture_schedules).where(capture_schedules.c.sched_id == sched_id))
            elif action == 'start':
                item.update(enabled=True, next_run=time.time(), last_error='')
                _save(item)
            elif action == 'run':
                if not _submit(sched_id):
                    return jsonify(code=1, message='当前计划正在执行或抓图队列已满'), 409
                item = _get(sched_id)
            else:
                raise ValueError('不支持的操作')
        return jsonify(code=0, data=_public(item))


def _capture_device(task_id, owner, device, start, end):
    from integrations.smarteye.api.ledger_image_downloader import query_ledger_record_page, _TOKEN_EXPIRED
    platform = get_platform(device['plat_id'])
    registered = get_device(owner['tenant_id'], device['plat_id'], device['device_id'])
    if not platform or not registered:
        raise CaptureError('平台或设备已删除')
    if registered.get('identity_kind') == 'name':
        raise CaptureError('名称分组没有真实设备ID，不能定时抓图')
    if str(platform.get('state')) != '1':
        raise CaptureError('平台未启用')
    config = hashlib.sha256(json.dumps([platform.get(key) for key in ('base_url','username','password','login_url')]).encode()).hexdigest()
    token_key = (owner['tenant_id'], owner['user_id'], device['plat_id'], config)
    token = _capture_token(token_key, platform)
    runtime, count, filtered, skipped, representative = get_runtime(), 0, 0, 0, None
    attempt = execution.get()[1]
    with requests.Session() as session:
        session.trust_env = False
        job = runtime.get(task_id)
        if not job or job['status'] in ('cancelled', 'interrupted') or job['attempt'] != attempt:
            raise CaptureError('抓图已停止')
        page = query_ledger_record_page(platform['base_url'], token, device['device_id'], None, None, 1, 1, latest_only=True)
        if page is _TOKEN_EXPIRED:
            token = _capture_token(token_key, platform, expired=token)
            page = query_ledger_record_page(platform['base_url'], token, device['device_id'], None, None, 1, 1, latest_only=True)
            if page is _TOKEN_EXPIRED:
                with _platform_token_locks[token_key]:
                    if _platform_tokens.get(token_key) is token:
                        _platform_tokens.pop(token_key, None)
                raise CaptureError('平台登录凭证失效，重新登录后仍未通过验证，请检查平台会话')
        records, total = page
        if not records and total:
            raise CaptureError('台账分页不完整')
        for record in records[:1]:
            if record.get('success') is False:
                skipped += 1
                continue
            path = record.get('backPath') or record.get('capturePath')
            if not path:
                raise CaptureError('台账缺少原图地址')
            url = urljoin(platform['base_url'].rstrip('/') + '/', path)
            with session.get(url, timeout=(10, 60), stream=True) as response:
                response.raise_for_status()
                content = response_bytes(response)
            key = hashlib.sha256(json.dumps([device['plat_id'], device['device_id'], url], separators=(',', ':')).encode()).hexdigest()
            saved = runtime.save_image(task_id, runtime.root / 'smarteye' / task_id / (key + '.jpg'),
                content, attempt, associate=True, collection_name=platform['platform_name'],
                device_info=device_source(platform['platform_name'], {**registered, **record}, device['plat_id'], device['device_id']))
            if saved:
                representative = representative or saved
                count += 1
            else:
                filtered += 1
    return {'downloaded': count, 'filtered': filtered, 'skipped': skipped, 'representative_blob_path': representative}


def _run_schedule(sched_id):
    with _lock:
        item = _get(sched_id)
        if not item or item.get('cancel_requested'):
            if item:
                item['running'] = False
                _save(item)
            return
        task_id, end = str(uuid.uuid4()), time.time()
        owner = item['owner']
        try:
            get_runtime().create(task_id, 'device-capture', {'status': 'pending', 'name': item['name'], 'progress': 0}, owner)
        except Exception as exc:
            item.update(running=False, last_error=_safe_error(exc), next_run=time.time() + _interval_seconds(item))
            _save(item)
            return
        item.update(running=True, last_task_id=task_id, last_run=end, device_results=[], last_error='')
        _save(item)
    def run(task):
        errors = []
        runtime = get_runtime()
        attempt = execution.get()[1]

        def stopped():
            job = runtime.get(task)
            return not job or job['status'] in ('cancelled', 'interrupted') or job['attempt'] != attempt

        def fetch(device):
            with _lock:
                slots = _platform_slots.get(device['plat_id'])
                if slots is None:
                    slots = _platform_slots[device['plat_id']] = threading.BoundedSemaphore(_DEVICES_IN_FLIGHT_PER_PLATFORM)
            key = json.dumps([device['plat_id'], device['device_id']], separators=(',', ':'))
            try:
                with slots:
                    if stopped():
                        return None
                    result = _capture_device(task, owner, device, cursors.get(key, default_start), end)
                result.update(status='completed', **device)
            except Exception as exc:
                result = {**device, 'status': 'failed', 'error': _safe_error(exc)}
            registered=get_device(owner['tenant_id'],device['plat_id'],device['device_id']) or {}
            platform=get_platform(device['plat_id']) or {}
            result.update(device_name=registered.get('device_name'),platform_name=platform.get('platform_name'))
            return key, result

        cursors = item.get('cursors', {}).copy()
        default_start = item['created_at'] - _interval_seconds(item)
        results = item['device_results']
        last_flush = 0.0
        devices = iter(item['devices'])
        with ContextExecutor(max_workers=_DEVICES_IN_FLIGHT_PER_SCHEDULE, thread_name_prefix='capture-device') as pool:
            pending = {pool.submit(fetch, device) for device in islice(devices, _DEVICES_IN_FLIGHT_PER_SCHEDULE)}
            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                with _lock:
                    if stopped():
                        break
                    for future in done:
                        captured = future.result()
                        if captured is None:
                            continue
                        key, result = captured
                        if result['status'] == 'completed':
                            item.setdefault('cursors', {})[key] = end
                        else:
                            errors.append(result['error'])
                        results.append(result)
                        if (device := next(devices, None)) is not None:
                            pending.add(pool.submit(fetch, device))
                    if pending and time.monotonic() - last_flush < 1:
                        continue
                    last_flush = time.monotonic()
                    current = _get(sched_id)
                    if current:
                        current.update(cursors=item.get('cursors', {}), device_results=results)
                        _save(current)
                runtime.patch(task, {'progress': int(len(results) * 100 / len(item['devices'])), 'device_results': results}, attempt)
        runtime.patch(task, {'status': 'failed' if errors else 'completed', 'message': f'设备抓图结束：已处理 {len(results)} 台，失败 {len(errors)} 台；具体原因见设备明细。' if errors else '设备抓图完成'}, attempt)
        return errors
    def safe_run(task):
        try:
            return run(task)
        except Exception as exc:
            raise CaptureError(_safe_error(exc)) from None
    try:
        errors = tracked_run(safe_run, task_id) or []
    except Exception as exc:
        errors = [_safe_error(exc)]
    finally:
        with _lock:
            current = _get(sched_id)
            if current:
                current.update(running=False, last_error='; '.join(f'{error}（{count} 台设备）' if count>1 else error for error,count in Counter(errors).items()), next_run=time.time() + _interval_seconds(item))
                _save(current)


def _submit(sched_id):
    global _pool
    with _lock:
        if sched_id in _active or len(_active) >= _MAX_RUNNING_SCHEDULES:
            return False
        item = _get(sched_id)
        if not item or item['running']:
            return False
        item.update(running=True, cancel_requested=False)
        _save(item)
        _active.add(sched_id)
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=_MAX_RUNNING_SCHEDULES, thread_name_prefix='device-capture')
        def work():
            try:
                _run_schedule(sched_id)
            finally:
                with _lock:
                    _active.discard(sched_id)
        _pool.submit(work)
        return True


def start_worker():
    global _thread
    if _thread and _thread.is_alive():
        return
    for item in _items():
        if item['enabled'] or item['running']:
            item.update(enabled=False, running=False, last_error='服务重启，设备抓图计划已停用，请手动启动')
            _save(item)
    _stop.clear()
    def loop():
        while not _stop.wait(1):
            for item in _items():
                if item['enabled'] and not item['running'] and (item.get('next_run') or 0) <= time.time():
                    _submit(item['sched_id'])
    _thread = threading.Thread(target=loop, daemon=True, name='device-capture-scheduler')
    _thread.start()


def shutdown_worker():
    global _pool, _thread
    _stop.set()
    if _thread:
        _thread.join()
    with _lock:
        for sched_id in list(_active):
            item = _get(sched_id)
            if item and item.get('last_task_id'):
                get_runtime().cancel(item['last_task_id'])
    if _pool:
        _pool.shutdown(wait=True, cancel_futures=True)
    _pool = _thread = None
    _platform_slots.clear()
    with _token_guard:
        _platform_tokens.clear()
        _platform_token_locks.clear()
