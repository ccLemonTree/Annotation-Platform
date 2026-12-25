import asyncio
from datetime import datetime

import httpx
import pytest
from sqlalchemy import select

from models import Annotation, ProjectWorkItem, ProjectWorkJob
from services import plate_ocr, project_work
from tests.test_project_work import work_env  # noqa: F401


@pytest.mark.asyncio
async def test_plate_runs_while_older_crop_is_busy(work_env, monkeypatch):
    import hashlib
    from io import BytesIO
    from PIL import Image
    from models import Asset
    from services.storage import get_storage
    from schemas.project_work import WorkflowCreate
    from services import project_workflow
    env = work_env
    env.project.task_type = 'caption'
    data = BytesIO()
    Image.new('RGB', (64,48), 'blue').save(data, 'PNG')
    raw = data.getvalue()
    other = Asset(project_id=env.project.id,original_name='next.png',blob_path='next.png',
                  content_hash=hashlib.sha256(raw).hexdigest(),file_size=len(raw),width=64,height=48,source_type='upload')
    await get_storage().save_file(BytesIO(raw),other.blob_path)
    env.db.add(other)
    await env.db.commit()
    crop, = await project_workflow.create(env.db,env.project,WorkflowCreate(
        follow_uploads=True,steps=[dict(operation='crop',model_id=env.models[0].id)]),env.user.id)
    crop.created_at = datetime(2025,1,1)
    await env.db.commit()
    await project_workflow.create(env.db,env.project,WorkflowCreate(
        steps=[dict(operation='plate_ocr')]),env.user.id)
    started, release, recognized = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def slow(*args, **kwargs):
        started.set()
        await release.wait()
        return {'boxes':[]}
    async def ocr(*args):
        recognized.set()
        return {'plates':[], 'annotation':None}
    monkeypatch.setattr(project_work,'infer',slow)
    monkeypatch.setattr(plate_ocr,'recognize',ocr)
    scheduler = project_work.WorkScheduler()
    async with httpx.AsyncClient() as http:
        tasks = [asyncio.create_task(project_work.process_one(env.sessions,http,scheduler))]
        try:
            await asyncio.wait_for(started.wait(),3)
            tasks.append(asyncio.create_task(project_work.process_one(env.sessions,http,scheduler)))
            await asyncio.wait_for(recognized.wait(),3)
        finally:
            release.set()
            await asyncio.gather(*tasks)


def prediction():
    return dict(width=64, height=48, plates=[dict(
        plate='浙A12345', status='accepted', confidence=.98, det_conf=.96, plate_type='single',
        box=[2, 3, 12, 8], corners=[[2, 3], [12, 3], [12, 8], [2, 8]], candidate_texts=['浙A12345'])])


@pytest.mark.parametrize('reason', ['low_confidence', 'format_invalid', 'ambiguous_character'])
def test_review_prefills_text_without_accepting(reason):
    data = prediction()
    data['plates'][0].update(status='review', plate='', confidence=0, review_reason=reason,
                             candidate_texts=[' ', '浙A12345', '浙A12346'])
    result = plate_ocr.prepare(data, 64, 48, {'plate_kind': 'image'})
    assert result['plates'][0]['status'] == 'review'
    assert result['annotation']['description'] == '浙A12345'
    assert result['boxes'][0]['description'] == '浙A12345'
    assert result['boxes'][0]['plate_review']['reason'] == reason
    data['plates'][0].update(plate='浙A12347')
    assert plate_ocr.prepare(data, 64, 48, {'plate_kind': 'image'})['annotation']['description'] == '浙A12347'
    data['plates'][0].update(plate='', candidate_texts=[])
    assert plate_ocr.prepare(data, 64, 48, {'plate_kind': 'detection'})['boxes'][0]['description'] == ''
    data['plates'][0]['corners'][0][0] = -5.1
    with pytest.raises(ValueError):
        plate_ocr.prepare(data, 64, 48, {})
    data['plates'] = []
    assert not plate_ocr.prepare(data, 64, 48, {})['annotation']


def test_plate_box_uses_corner_extents():
    data = prediction()
    data['plates'][0]['corners'] = [[3, 5], [17, 1], [19, 8], [4, 10]]
    result = plate_ocr.prepare(data, 64, 48, {'plate_kind':'detection'})
    box = result['annotation']['boxes'][0]
    assert (box['x'], box['y'], box['width'], box['height']) == (3, 1, 16, 9)
    assert result['plates'][0]['box'] == [2, 3, 12, 8]


def test_edge_plate_review():
    data = prediction()
    data['plates'].append(dict(data['plates'][0], box=[-2, 30, 65, 50],
                               corners=[[-.2, 30], [69, 30], [64, 52.3], [0, 48]],
                               candidate_texts=[]))
    result = plate_ocr.prepare(data, 64, 48, {'plate_kind': 'detection'})
    normal, edge = result['annotation']['boxes']
    assert normal['description'] == '浙A12345' and 'plate_review' not in normal
    assert edge['description'] == '浙A12345'
    assert edge['plate_review'] == {'reason': 'boundary_clipped', 'candidates': ['浙A12345']}
    assert result['plates'][1]['box'] == [0, 30, 64, 48]
    assert result['plates'][1]['status'] == 'review'
    assert [(p['x'], p['y']) for p in edge['keypoints']] == [(0,30),(64,30),(64,48),(0,48)]


@pytest.mark.parametrize('box', [[-5.01, 0, 2, 5], [-4, 1, -1, 9], [0, 1, float('nan'), 9]])
def test_invalid_edge_box(box):
    data = prediction()
    data['plates'][0]['box'] = box
    with pytest.raises(ValueError):
        plate_ocr.prepare(data, 64, 48, {'plate_kind': 'detection'})


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,edge', [('caption', False), ('detection', False), ('detection', True)])
async def test_plate_workflow(client, auth_headers, work_env, monkeypatch, kind, edge):
    env = work_env
    env.project.task_type = kind
    points = ['左上', '右上', '右下', '左下']
    env.project.label_schema = {'labels': ['车牌'], 'keypoints': points} if kind == 'detection' else {}
    await env.db.commit()

    async def fake(content, width, height, options):
        data = dict(prediction(), width=width, height=height)
        if edge:
            data['plates'][0]['corners'][0][0] = -.8
        return plate_ocr.prepare(data, width, height, options)

    monkeypatch.setattr(plate_ocr, 'recognize', fake)
    project_id = env.project.id
    url = f'/api/projects/{project_id}/work/workflows'
    payload = dict(image_kind='originals', steps=[dict(operation='plate_ocr', node_key='plate')])
    dry = client.post(url + '/dry-run', headers=auth_headers, json=payload)
    assert dry.status_code == 200, dry.text
    assert not dry.json()['nodes'][0].get('error'), dry.text
    assert dry.json()['nodes'][0]['items'][0]['reason'] == '浙A12345'
    assert not await env.db.scalar(select(Annotation.id))
    await env.db.rollback()
    for i in range(2):
        launched = client.post(url, headers=auth_headers, json=dict(payload, name=f'车牌{i}'))
        assert launched.status_code == 201, launched.text
        batches = client.get(f'/api/projects/{project_id}/preannotation-batches', headers=auth_headers).json()
        assert any(batch['id'] == launched.json()['id'] for batch in batches)
        async with httpx.AsyncClient() as http:
            assert await project_work.process_one(env.sessions, http)
        items = (await env.db.scalars(select(ProjectWorkItem))).all()
        assert all(item.status == 'completed' for item in items), [item.error for item in items]
        ann = (await env.db.scalars(select(Annotation))).one()
        assert ann.review_status == 'pending'
        if kind == 'caption':
            assert ann.annotation_data['description'] == '浙A12345'
        else:
            box = ann.annotation_data['boxes'][0]
            assert [p['name'] for p in box['keypoints']] == points
            assert box['description'] == '浙A12345'
            if edge:
                assert box['keypoints'][0]['x'] == 0
                assert box['plate_review']['reason'] == 'boundary_clipped'
        scope = dict(project_id=str(project_id), work_job_id=launched.json()['id'],
                     scope='annotation', review_status='pending')
        assert client.get('/api/assets', params=scope, headers=auth_headers).json()['total'] == 1-i
        if not i:
            ann.annotation_source = 'manual'
            await env.db.commit()
    assert any(item.result.get('kept_existing') for item in items)


@pytest.mark.asyncio
@pytest.mark.parametrize('manual', [False, True])
async def test_plate_conversion(client, auth_headers, work_env, monkeypatch, manual):
    env = work_env
    env.project.task_type = 'caption'
    env.project.label_schema = {}
    await env.db.commit()

    async def fake(content, width, height, options):
        data = dict(prediction(), width=width, height=height)
        data['plates'][0].update(status='review', plate='', candidate_texts=['BJTL757'])
        return plate_ocr.prepare(data, width, height, options)

    monkeypatch.setattr(plate_ocr, 'recognize', fake)
    url = f'/api/projects/{env.project.id}'
    launched = client.post(url+'/work/workflows', headers=auth_headers, json=dict(
        name='车牌', image_kind='originals', steps=[dict(operation='plate_ocr')]))
    assert launched.status_code == 201, launched.text
    async with httpx.AsyncClient() as http:
        assert await project_work.process_one(env.sessions, http)
    old = await env.db.scalar(select(Annotation))
    if manual:
        old.annotation_source = 'manual'
    await env.db.commit()
    response = client.put(url, headers=auth_headers, json=dict(
        convert_plate_ocr=True, task_type='detection', label_schema={'labels':['plate']}))
    assert response.status_code == (409 if manual else 200), response.text
    async with env.sessions() as db:
        versions = (await db.scalars(select(Annotation).order_by(Annotation.version))).all()
        assert versions[0].annotation_data['description'] == 'BJTL757'
        if manual:
            assert len(versions) == 1 and versions[0].is_latest
            return
        assert len(versions) == 2 and not versions[0].is_latest
        new = versions[1]
        assert new.is_latest and new.review_status == 'pending'
        box = new.annotation_data['boxes'][0]
        assert box['label'] == 'plate' and len(box['keypoints']) == 4
        assert box['description'] == 'BJTL757' and box['plate_review']['candidates'] == ['BJTL757']
        item = await db.scalar(select(ProjectWorkItem))
        assert item.result['annotation_id'] == str(new.id)
        assert response.json()['task_type'] == 'detection'
        job = await db.get(ProjectWorkJob, item.job_id)
        assert job.options['plate_kind'] == 'detection' and job.options['plate_label'] == 'plate'
