import httpx
import pytest
from sqlalchemy import select

from models import Annotation, ProjectWorkItem
from services import plate_ocr, project_work
from tests.test_project_work import work_env  # noqa: F401


def prediction():
    return dict(width=64, height=48, plates=[dict(
        plate='浙A12345', status='accepted', confidence=.98, det_conf=.96, plate_type='single',
        box=[2, 3, 12, 8], corners=[[2, 3], [12, 3], [12, 8], [2, 8]], candidate_texts=['浙A12345'])])


def test_review_is_not_accepted():
    data = prediction()
    data['plates'][0]['status'] = 'review'
    result = plate_ocr.prepare(data, 64, 48, {'plate_kind': 'image'})
    assert result['plates'][0]['plate'] == ''
    assert result['annotation']['description'].startswith('待复核候选')
    data['plates'][0]['corners'][0][0] = -1
    with pytest.raises(ValueError):
        plate_ocr.prepare(data, 64, 48, {})
    data['plates'] = []
    assert not plate_ocr.prepare(data, 64, 48, {})['annotation']


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['caption', 'detection'])
async def test_plate_workflow(client, auth_headers, work_env, monkeypatch, kind):
    env = work_env
    env.project.task_type = kind
    points = ['左上', '右上', '右下', '左下']
    env.project.label_schema = {'labels': ['车牌'], 'keypoints': points} if kind == 'detection' else {}
    await env.db.commit()

    async def fake(content, width, height, options):
        return plate_ocr.prepare(dict(prediction(), width=width, height=height), width, height, options)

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
        scope = dict(project_id=str(project_id), work_job_id=launched.json()['id'],
                     scope='annotation', review_status='pending')
        assert client.get('/api/assets', params=scope, headers=auth_headers).json()['total'] == 1-i
        if not i:
            ann.annotation_source = 'manual'
            await env.db.commit()
    assert any(item.result.get('kept_existing') for item in items)
