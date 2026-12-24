import base64
import json
from io import BytesIO

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import func, select

from models import Annotation, Asset
from schemas.project import validate_label_schema
from schemas.project_work import WorkflowCreate
from services import keypoint_preannotation as keypoints, project_work, project_workflow
from services.annotations import detection_boxes, review, save_annotation
from tests.test_project_work import work_env  # noqa: F401


BOX = dict(label='person', x=10, y=5, width=20, height=10)
ROOT = dict(name='烟雾根部', x=11, y=13, visibility=2)


def model_reply(index=0, *, x=250, y=750, visibility=1):
    result = {'boxes': [{'index': index, 'keypoints': [{**ROOT, 'x': x, 'y': y, 'visibility': visibility}]}]}
    return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(result)}}]})


def test_project_keypoints_and_detection_validation():
    assert validate_label_schema({'keypoints': [' 烟雾根部 ']}) == {'keypoints': ['烟雾根部']}
    assert validate_label_schema({'labels': ['person']}) == {'labels': ['person']}
    for invalid in ('点', [''], ['x', ' x '], ['x' * 101], [str(i) for i in range(51)]):
        with pytest.raises(ValueError):
            validate_label_schema({'keypoints': invalid})
    assert detection_boxes({'boxes': [BOX]}, 64, 48, keypoint_names=['烟雾根部']) == [BOX]
    assert detection_boxes({'boxes': [{**BOX, 'keypoints': [ROOT]}]}, 64, 48)[0]['keypoints'] == [ROOT]
    assert detection_boxes({'boxes': [{**BOX, 'keypoints': [{**ROOT, 'x': -1, 'visibility': 0}]}]}, 64, 48)
    legacy_boxes = [BOX, {**BOX, 'keypoints': [ROOT]}]
    assert detection_boxes({'boxes': legacy_boxes[1:]}, 64, 48, keypoint_names=['新点'], previous_boxes=legacy_boxes)
    with pytest.raises(HTTPException):
        detection_boxes({'boxes': [{**BOX, 'keypoints': [{**ROOT, 'x': 12}]}]}, 64, 48,
                        keypoint_names=['新点'], previous_boxes=legacy_boxes)
    for points in ([ROOT, ROOT], [{**ROOT, 'name': '未知'}], [{**ROOT, 'visibility': True}],
                   [{**ROOT, 'x': float('nan')}], [{**ROOT, 'y': 49}], {'name': ROOT['name']}):
        with pytest.raises(HTTPException):
            detection_boxes({'boxes': [{**BOX, 'keypoints': points}]}, 64, 48, keypoint_names=[ROOT['name']])


@pytest.mark.asyncio
async def test_round_trip_and_keypoint_queue(client, auth_headers, work_env):
    env = work_env
    env.project.label_schema = {'labels': ['person'], 'keypoints': [ROOT['name']]}
    more = [Asset(project_id=env.project.id, original_name=f'{i}.jpg', blob_path=f'{i}.jpg',
                  source_type='upload', content_hash=f'kp-{i}', file_size=1, width=64, height=48)
            for i in range(3)]
    env.db.add_all(more)
    await env.db.commit()
    for asset, boxes in zip([env.asset, *more], [[{**BOX, 'keypoints': [ROOT]}],
            [{**BOX, 'keypoints': [ROOT]}, BOX], [{**BOX, 'keypoints': [{**ROOT,'visibility': 0}]}], []]):
        response = client.post('/api/annotations', headers=auth_headers, json={
            'asset_id': str(asset.id), 'kind':'detection', 'annotation_data': {'boxes': boxes}})
        assert response.status_code == 201, response.text
        assert response.json()['annotation_data']['boxes'] == boxes
    for status, expected in [('with_keypoints', [env.asset]), ('missing_keypoints', more[:2])]:
        params = {'keypoint_status': status}
        response = client.get('/api/assets', headers=auth_headers, params={**params, 'project_id': str(env.project.id)})
        assert response.status_code == 200, response.text
        assert {row['id'] for row in response.json()['items']} == {str(asset.id) for asset in expected}
        response = client.get(f'/api/assets/{env.asset.id}/neighbors', headers=auth_headers, params=params)
        assert response.status_code == 200, response.text
        assert response.json()['matched'] == (status == 'with_keypoints')
        assert response.json()['total'] == len(expected)

    params = dict(keypoint_status='with_keypoints', review_status='pending',
                  annotation_kind='detection', image_kind='originals')
    url = f'/api/assets/{env.asset.id}/neighbors'
    assert client.get(url, headers=auth_headers, params=params).json()['position'] == 1
    latest = await env.db.scalar(select(Annotation).where(Annotation.asset_id == env.asset.id, Annotation.is_latest))
    latest.review_by_kind = {'detection': 'approved'}
    await env.db.commit()
    result = client.get(url, headers=auth_headers, params=params).json()
    assert result['matched'] is False and result['total'] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(('mode','dimensions','expected'), [
    ('crop_first', (26, 14), (13.5, 13.5)), ('full_image', (64, 48), (16, 36)),
])
async def test_coordinate_projection(work_env, mode, dimensions, expected):
    env = work_env
    from schemas.model_service import ModelServiceRuntimeConfig
    config = ModelServiceRuntimeConfig.model_validate(env.models[1])
    content = BytesIO()
    Image.new('RGB', (64, 48)).save(content, 'PNG')

    def provider(request):
        payload = json.loads(request.content)['messages'][0]['content']
        assert '烟雾根部' in payload[0]['text']
        data = base64.b64decode(payload[1]['image_url']['url'].split(',')[1])
        with Image.open(BytesIO(data)) as picture:
            assert picture.size == dimensions
        return model_reply()

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        result = await keypoints.predict_keypoints(config, content.getvalue(), 64, 48,
            [BOX], [ROOT['name']], mode=mode, client=client)
    assert result == [{**BOX, 'keypoints': [{**ROOT, 'x': expected[0], 'y': expected[1], 'visibility': 1}]}]


@pytest.mark.parametrize('text', [
    '{"boxes": [], "boxes": []}',
    '{"boxes":[{"index":1,"keypoints":[]}]}',
    '{"boxes":[{"index":0,"keypoints":[{"name":"烟雾根部","x":1001,"y":1,"visibility":2}]}]}',
    '{"boxes":[{"index":0,"keypoints":[{"name":"烟雾根部","x":NaN,"y":0,"visibility":0}]}]}',
])
def test_invalid_model_result(text):
    with pytest.raises(HTTPException) as exc:
        keypoints.parse_points(text, {0: [ROOT['name']]}, (0, 0, 64, 48))
    assert exc.value.status_code == 502


@pytest.mark.asyncio
@pytest.mark.parametrize('overwrite', [False, True])
async def test_workflow_preserves_points_or_overwrites_pending(work_env, overwrite):
    env = work_env
    env.project.label_schema = {'labels': ['person'], 'keypoints': [ROOT['name']]}
    await env.db.flush()
    original = await save_annotation(env.db, env.asset, {'boxes': [{**BOX, 'keypoints': [ROOT]}]}, 0, env.user.id)
    await review(env.db, original, env.asset, True, '', env.user.id, kind='detection')
    await env.db.commit()
    request = WorkflowCreate(steps=[{'operation': 'preannotate_keypoints', 'model_id': env.models[1].id,
                                     'overwrite_keypoints': overwrite}])
    await project_workflow.create(env.db, env.project, request, env.user.id)
    calls = []

    def provider(request):
        calls.append(request.url.path)
        return model_reply()

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        assert await project_work.process_one(env.sessions, client)
    async with env.sessions() as db:
        latest = await db.scalar(select(Annotation).where(Annotation.is_latest.is_(True)))
        assert latest.version == (2 if overwrite else 1)
        assert latest.status_for('detection') == ('pending' if overwrite else 'approved')
        expect = {**ROOT, 'x': 13.5, 'y': 13.5, 'visibility': 1} if overwrite else ROOT
        assert latest.annotation_data['boxes'] == [{**BOX, 'keypoints': [expect]}]
        assert len(calls) == int(overwrite)


@pytest.mark.asyncio
@pytest.mark.parametrize('upstream', ['detect', 'preannotate', 'crop'])
async def test_workflow_chains_from_upstream_boxes(work_env, upstream):
    env = work_env
    env.project.label_schema = {'labels': ['person'], 'keypoints': [ROOT['name']]}
    await env.db.commit()
    request = WorkflowCreate(steps=[
        {'operation': upstream, 'model_id': env.models[0].id, 'confidence': .5},
        {'operation': 'preannotate_keypoints', 'model_id': env.models[1].id},
    ])
    await project_workflow.create(env.db, env.project, request, env.user.id)

    def provider(request):
        if request.url.path == '/detect':
            return httpx.Response(200, json={'detections': [{'class': 'person', 'bbox': [10, 5, 30, 15], 'score': .9}]})
        return model_reply()

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        assert await project_work.process_one(env.sessions, client)
        assert await project_work.process_one(env.sessions, client)
    async with env.sessions() as db:
        latest = await db.scalar(select(Annotation).where(Annotation.is_latest.is_(True)))
        assert latest is not None and latest.status_for('detection') == 'pending'
        box = latest.annotation_data['boxes'][0]
        assert box['label'] == 'person' and box['width'] == 20 and box['height'] == 10
        assert (box['x'], box['y']) == ((4, 2) if upstream == 'crop' else (10, 5))
        assert box['keypoints'][0]['name'] == ROOT['name']


@pytest.mark.asyncio
async def test_single_image_preview_is_readonly(client, auth_headers, work_env, monkeypatch):
    env = work_env
    env.project.label_schema = {'labels': ['person'], 'keypoints': [ROOT['name']]}
    await env.db.commit()
    calls = []

    async def response(*args, **kwargs):
        calls.append(kwargs)
        return model_reply().json()

    monkeypatch.setattr(keypoints, 'response_json', response)
    url = f'/api/model-services/{env.models[1].id}/predict-keypoints'
    payload = {'asset_id': str(env.asset.id), 'boxes': [BOX], 'mode': 'full_image', 'prompt': '定位烟雾根部'}
    result = client.post(url, headers=auth_headers, json=payload)
    assert result.status_code == 200, result.text
    assert result.json()['boxes'] == [{**BOX, 'keypoints': [{**ROOT, 'x': 16, 'y': 36, 'visibility': 1}]}]
    assert '定位烟雾根部' in calls[0]['json']['messages'][0]['content'][0]['text']
    assert await env.db.scalar(select(func.count(Annotation.id))) == 0
    result = client.post(url.replace(str(env.models[1].id), str(env.models[0].id)), headers=auth_headers, json=payload)
    assert result.status_code == 400


@pytest.mark.asyncio
async def test_failed_workflow_keeps_existing_annotation(work_env):
    env = work_env
    env.project.label_schema = {'labels': ['person'], 'keypoints': [ROOT['name']]}
    await env.db.flush()
    await save_annotation(env.db, env.asset, {'boxes': [BOX]}, 0, env.user.id)
    await env.db.commit()
    request = WorkflowCreate(steps=[{'operation': 'preannotate_keypoints', 'model_id': env.models[1].id}])
    await project_workflow.create(env.db, env.project, request, env.user.id)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: model_reply(x=1001))) as client:
        assert await project_work.process_one(env.sessions, client)
    async with env.sessions() as db:
        from models.project_work import ProjectWorkItem
        latest = await db.scalar(select(Annotation))
        item = await db.scalar(select(ProjectWorkItem))
        assert latest.version == 1 and latest.annotation_data['boxes'] == [BOX]
        assert item.status == 'retry_wait' and '无效' in item.error


@pytest.mark.asyncio
async def test_dry_run_returns_preview_without_writing(client, auth_headers, work_env, monkeypatch):
    env = work_env
    env.project.label_schema = {'labels': ['person'], 'keypoints': [ROOT['name']]}
    await env.db.flush()
    await save_annotation(env.db, env.asset, {'boxes': [BOX]}, 0, env.user.id)
    await env.db.commit()

    async def response(*args, **kwargs):
        return model_reply().json()

    monkeypatch.setattr(keypoints, 'response_json', response)
    result = client.post(f'/api/projects/{env.project.id}/work/workflows/dry-run', headers=auth_headers, json={
        'steps': [{'operation': 'preannotate_keypoints', 'model_id': str(env.models[1].id)}],
        'sample_asset_ids': [str(env.asset.id)],
    })
    assert result.status_code == 200, result.text
    node = result.json()['nodes'][0]
    assert not node['error'] and node['items'][0]['boxes'][0]['keypoints'][0]['name'] == ROOT['name']
    latest = await env.db.scalar(select(Annotation))
    assert latest.version == 1 and latest.annotation_data['boxes'] == [BOX]
