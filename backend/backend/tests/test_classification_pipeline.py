import hashlib
import json
import os
import sys
from collections import Counter
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
import pytest
from PIL import Image
from sqlalchemy import select

from models import Annotation, Asset, Project, ProjectWorkItem
from tests.test_project_work import work_env
from tests.test_resumable_upload import archive


async def upload_classification_archive(client, headers, env, content, project_id, filename):
    root = '/api/image-uploads'
    job = client.post(root, headers=headers, json={
        'project_id': str(project_id), 'filename': filename, 'size': len(content),
        'collection_name': '分类导入', 'min_long_edge': 0, 'annotation_format': 'classification',
        'chunk_hashes': [hashlib.sha256(content).hexdigest()],
    })
    assert job.status_code == 200, job.text
    receipt = root + '/' + job.json()['id']
    assert client.put(receipt + '/parts/0', headers=headers, content=content).status_code == 200
    assert client.post(receipt + '/complete', headers=headers).status_code == 200
    from services.image_uploads import process_one
    assert await process_one(env.sessions)
    result = client.get(receipt, headers=headers).json()
    assert result['status'] == 'completed', result
    return result['result']['annotations']


@pytest.mark.asyncio
async def test_import_classification_json_and_archive(client, auth_headers, work_env):
    env = work_env
    env.project.task_type = 'classification'
    env.project.label_schema = {'labels': ['清晰', '模糊']}
    await env.db.commit()
    path = f'/api/projects/{env.project.id}/annotation-labels'
    raw = json.dumps({'sample.jpg': {'label': ['清晰']}}).encode()
    for status in ('imported', 'unchanged'):
        result = client.post(path, headers=auth_headers, files={'file': ('labels.json', raw)})
        assert result.status_code == 200, result.text
        assert result.json()['items'][0]['status'] == status
    for labels in (['清晰', '模糊'], ['未知']):
        bad = json.dumps({'sample.jpg': {'label': labels}}).encode()
        result = client.post(path, headers=auth_headers, files={'file': ('labels.json', bad)})
        assert result.json()['items'][0]['status'] == 'invalid'

    image = BytesIO()
    Image.new('RGB', (64, 48), 'blue').save(image, 'PNG')
    content = archive('zip', [('train/模糊/blue.png', image.getvalue())])
    result = await upload_classification_archive(client, auth_headers, env, content, env.project.id, 'classify.zip')
    assert result['imported'] == 1
    async with env.sessions() as db:
        ann = await db.scalar(select(Annotation).join(Asset).where(Asset.original_name == 'blue.png'))
        assert ann.annotation_data['labels'] == ['模糊']
        assert ann.status_for('image') == 'pending'


@pytest.mark.asyncio
async def test_reimport_platform_classification_export(client, auth_headers, work_env):
    env = work_env
    env.project.task_type = 'classification'
    env.project.label_schema = {'labels': ['清晰', '模糊']}
    target = Project(tenant_id=env.project.tenant_id, project_name='复制分类', task_type='classification',
        label_schema=env.project.label_schema)
    env.db.add_all([target, Annotation(project_id=env.project.id, asset_id=env.asset.id, version=1,
        is_latest=True, review_status='approved', annotation_data={'labels': ['清晰'], 'description': '样图'})])
    await env.db.commit()
    url = f'/api/export/projects/{env.project.id}/export'
    result = client.get(url, headers=auth_headers, params={'format': 'annotation'})
    assert result.status_code == 200, result.text
    imported = await upload_classification_archive(client, auth_headers, env, result.content, target.id, 'portable.zip')
    assert imported['imported'] == 1
    async with env.sessions() as db:
        ann = await db.scalar(select(Annotation).where(Annotation.project_id == target.id))
        assert ann.annotation_data['labels'] == ['清晰']
        assert ann.annotation_data['description'] == '样图'
        assert ann.status_for('image') == 'pending'


@pytest.mark.asyncio
async def test_folder_image_upload_resumes_with_its_category(client, auth_headers, work_env):
    from services.image_uploads import process_one

    env = work_env
    env.project.task_type = 'classification'
    env.project.label_schema = {'labels': ['hp', 'mh']}
    await env.db.commit()
    image = BytesIO()
    Image.new('RGB', (64, 48), 'blue').save(image, 'PNG')
    content = image.getvalue()
    root = '/api/image-uploads'
    body = dict(project_id=str(env.project.id), filename='blue.png', size=len(content),
        collection_name='目录导入', min_long_edge=0, annotation_format='classification',
        chunk_hashes=[hashlib.sha256(content).hexdigest()])
    for label in (None, 'unknown'):
        invalid = client.post(root, headers=auth_headers, json={**body, 'classification_label': label})
        assert invalid.status_code == 422
    job = client.post(root, headers=auth_headers, json={**body, 'classification_label': 'hp'})
    assert job.status_code == 200, job.text
    receipt = root + '/' + job.json()['id']
    assert client.put(receipt+'/parts/0', headers=auth_headers, content=content).status_code == 200
    resumed = client.post(root, headers=auth_headers, json={**body, 'classification_label': 'hp'}).json()
    assert resumed['id'] == job.json()['id']
    assert resumed['uploaded_parts'] == [0]
    other = client.post(root, headers=auth_headers, json={**body, 'classification_label': 'mh'}).json()
    assert other['id'] != resumed['id']
    assert client.post(receipt+'/complete', headers=auth_headers).status_code == 200
    assert await process_one(env.sessions)
    result = client.get(receipt, headers=auth_headers).json()
    assert result['status'] == 'completed', result
    assert result['result']['annotations']['imported'] == 1
    async with env.sessions() as db:
        annotation = await db.scalar(select(Annotation).join(Asset).where(Asset.original_name == 'blue.png'))
        assert annotation.annotation_data['labels'] == ['hp']
        assert annotation.status_for('image') == 'pending'

    env.project.label_schema = {'labels': ['hp']}
    await env.db.commit()
    other_receipt = root + '/' + other['id']
    assert client.put(other_receipt+'/parts/0', headers=auth_headers, content=content).status_code == 200
    assert client.post(other_receipt+'/complete', headers=auth_headers).status_code == 200
    assert await process_one(env.sessions)
    rejected = client.get(other_receipt, headers=auth_headers).json()
    assert rejected['status'] == 'failed'
    assert '类别文件夹「mh」未在项目中配置' in rejected['error']


@pytest.mark.asyncio
@pytest.mark.parametrize('existing,overwrite,answer,expected', [
    (False, False, '{"labels":["清晰"]}', 'clear'),
    (False, False, '{"labels":["不存在"]}', None),
    (True, False, None, 'else'),
    (True, True, '{"labels":["清晰"]}', 'clear'),
])
async def test_workflow_classifies_and_branches(work_env, existing, overwrite, answer, expected):
    from schemas.project_work import WorkflowCreate
    from services import project_work, project_workflow

    env = work_env
    env.project.task_type = 'classification'
    env.project.label_schema = {'labels': ['清晰', '模糊']}
    if existing:
        env.db.add(Annotation(project_id=env.project.id, asset_id=env.asset.id, version=1, is_latest=True,
            review_status='approved', annotation_data={'labels': ['模糊']}))
    await env.db.commit()
    flow = await project_workflow.create(env.db, env.project, WorkflowCreate(steps=[
        dict(operation='classify', model_id=env.models[1].id, labels=['清晰', '模糊'], overwrite_classification=overwrite),
        dict(operation='branch', branch_config={'branches': [
            {'key': 'clear', 'name': '清晰', 'classification_labels': ['清晰']},
        ]}),
    ]), env.user.id)

    def reply(request):
        assert answer is not None, '已有标注应跳过调用'
        assert request.url.path == '/chat/completions'
        prompt = json.loads(request.content)['messages'][0]['content'][0]['text']
        assert '清晰' in prompt
        return httpx.Response(200, json={'choices': [{'message': {'content': answer}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        assert await project_work.process_one(env.sessions, client)
        assert await project_work.process_one(env.sessions, client) == (expected is not None)
    async with env.sessions() as db:
        first = await db.scalar(select(ProjectWorkItem).where(ProjectWorkItem.job_id == flow[0].id))
        assert first.status == ('completed' if expected else 'retry_wait'), first.error
        ann = await db.scalar(select(Annotation).where(Annotation.asset_id == env.asset.id, Annotation.is_latest.is_(True)))
        if expected:
            assert ann.annotation_data['labels'] == ['模糊' if expected == 'else' else '清晰']
            assert ann.status_for('image') == ('approved' if expected == 'else' else 'pending')
            assert ann.version == (2 if overwrite else 1)
            branch = await db.scalar(select(ProjectWorkItem).where(ProjectWorkItem.job_id == flow[1].id))
            assert branch.result['matched_branches'] == [expected]
        else:
            assert ann is None
            assert '未配置的类别' in first.error


@pytest.mark.asyncio
async def test_classification_split_ratio_matches_preview_download_and_freeze(client, auth_headers, work_env):
    from services.snapshot_jobs import process_one
    from services.storage import get_storage

    env = work_env
    labels = ['清晰', '模糊']
    env.project.task_type = 'classification'
    env.project.label_schema = {'labels': labels}
    linked = []
    for category, label in enumerate(labels):
        group = []
        for index in range(10):
            content = BytesIO()
            Image.new('RGB', (32, 32), (category, index, 0)).save(content, 'PNG')
            raw = content.getvalue()
            name = f'{category}-{index}.png'
            asset = Asset(project_id=env.project.id, original_name=name, blob_path=name,
                content_hash=hashlib.sha256(raw).hexdigest(), file_size=len(raw), source_type='upload',
                width=32, height=32, format='PNG', annotation_status='reviewed',
                device_info={'parent_image_id': f'parent-{category}'} if index >= 7 else None)
            await get_storage().save_file(BytesIO(raw), asset.blob_path)
            env.db.add(asset)
            await env.db.flush()
            env.db.add(Annotation(project_id=env.project.id, asset_id=asset.id, version=1,
                is_latest=True, review_status='approved', annotation_data={'labels': [label]}))
            if index >= 7:
                group.append(str(asset.id))
        linked.append(group)
    await env.db.commit()

    root = f'/api/export/projects/{env.project.id}'
    url = root + '/annotation-snapshots'
    body = {'dataset_format': 'classification'}

    def preview(**ratio):
        response = client.post(url + '/preview', headers=auth_headers, json={**body, **ratio})
        assert response.status_code == 200, response.text
        return response.json()

    default = preview()
    assert default == preview(val_ratio=0.2)
    assert default['images_by_split'] == {'train': 16, 'val': 4}
    near = preview(val_ratio=0.21)
    assert near['images_by_split'] == default['images_by_split']
    assert near['preview_token'] != default['preview_token']
    stale = client.post(url, headers=auth_headers,
        json={**body, 'val_ratio': 0.21, 'preview_token': default['preview_token']})
    assert stale.status_code == 409, stale.text

    for val_ratio, val_per_label in ((0.5, 5), (0.9, 9)):
        report = preview(val_ratio=val_ratio)
        assert report['images_by_split'] == {'train': 20 - 2 * val_per_label, 'val': 2 * val_per_label}
        downloaded = client.get(root + '/export', headers=auth_headers,
            params={**body, 'format': 'annotation', 'val_ratio': val_ratio})
        assert downloaded.status_code == 200, downloaded.text
        job = client.post(url + '/jobs', headers=auth_headers,
            json={**body, 'val_ratio': val_ratio, 'preview_token': report['preview_token']})
        assert job.status_code == 202, job.text
        assert await process_one(env.sessions)
        frozen = client.get(f"/api/export/snapshots/{job.json()['id']}/download", headers=auth_headers)
        assert frozen.status_code == 200, frozen.text
        with ZipFile(BytesIO(downloaded.content)) as archive:
            manifest = json.loads(archive.read('manifest.json'))
            for row in manifest['assets']:
                assert row['image'] in archive.namelist()
                assert row['image'].split('/')[0] == row['split']
        with ZipFile(BytesIO(frozen.content)) as archive:
            frozen_manifest = json.loads(archive.read('manifest.json'))
            assert frozen_manifest['assets'] == manifest['assets']
            assert frozen_manifest['split_ratios'] == manifest['split_ratios']
        assert manifest['split_ratios'] == {'train': pytest.approx(1 - val_ratio), 'val': val_ratio}
        assert Counter((row['labels'][0], row['split']) for row in manifest['assets']) == {
            (label, split): count for label in labels
            for split, count in [('train', 10 - val_per_label), ('val', val_per_label)]
        }
        assigned = {row['asset_id']: row['split'] for row in manifest['assets']}
        assert all(len({assigned[asset_id] for asset_id in group}) == 1 for group in linked)


@pytest.mark.parametrize('ratio', [0, 1, -0.1, 1.1, 'NaN', 'Infinity'])
def test_classification_rejects_invalid_split_ratio(client, auth_headers, test_project, ratio):
    root = f'/api/export/projects/{test_project.id}'
    body = {'dataset_format': 'classification', 'val_ratio': ratio}
    download = client.get(root + '/export', headers=auth_headers, params={**body, 'format': 'annotation'})
    assert download.status_code == 422, download.text
    for suffix in ('', '/preview', '/jobs'):
        response = client.post(root + '/annotation-snapshots' + suffix, headers=auth_headers, json=body)
        assert response.status_code == 422, response.text


def test_classification_split_keeps_transitive_content_and_parent_group():
    from services.annotation_export import classification_splits

    rows = [(SimpleNamespace(id=key, content_hash=digest, device_info={'parent_image_id': parent}),
        SimpleNamespace(annotation_data={'labels': [label]})) for key, digest, parent, label in [
            ('a', '1', 'parent', '清晰'), ('b', '2', 'parent', '清晰'), ('c', '2', None, '清晰'),
            ('d', '3', None, '清晰'), ('e', '4', None, '模糊'), ('f', '5', None, '模糊'),
        ]]
    splits = classification_splits(rows, val_ratio=0.95)
    assert splits['a'] == splits['b'] == splits['c'] != splits['d']
    assert splits['e'] != splits['f']


@pytest.mark.asyncio
async def test_classification_training_freeze_and_unpack(client, auth_headers, work_env, tmp_path, monkeypatch):
    from schemas.training_run import TrainingCreate
    from services import training_runs
    from services.storage import get_storage
    from services.training_config import build_script, validate_snapshot
    from services.training_executor import unpack_snapshot
    from services.training_metrics import collect_metrics

    env = work_env
    env.project.task_type = 'classification'
    env.project.label_schema = {'labels': ['清晰', '模糊']}
    for index, label in enumerate(['清晰', '清晰', '模糊', '模糊']):
        content = BytesIO()
        Image.new('RGB', (32, 32), (index * 40, 0, 0)).save(content, 'PNG')
        raw = content.getvalue()
        asset = Asset(project_id=env.project.id, original_name=f'{index}.png', blob_path=f'{index}.png',
            content_hash=hashlib.sha256(raw).hexdigest(), file_size=len(raw), source_type='upload',
            width=32, height=32, format='PNG', annotation_status='reviewed')
        await get_storage().save_file(BytesIO(raw), asset.blob_path)
        env.db.add(asset)
        await env.db.flush()
        env.db.add(Annotation(project_id=env.project.id, asset_id=asset.id, version=1,
            is_latest=True, review_status='approved', annotation_data={'labels': [label]}))
    await env.db.commit()
    url = f'/api/export/projects/{env.project.id}/annotation-snapshots'
    body = {'dataset_format': 'classification'}
    preview = client.post(url + '/preview', headers=auth_headers, json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()['asset_count'] == 4
    frozen = client.post(url, headers=auth_headers, json={**body, 'preview_token': preview.json()['preview_token']})
    assert frozen.status_code == 201, frozen.text
    snapshot = frozen.json()
    validate_snapshot('yolo_classify', snapshot['format'], snapshot['manifest'])
    listed = client.get(url.replace('/annotation-snapshots', '/snapshots'), headers=auth_headers,
        params={'classification_only': True})
    assert [item['id'] for item in listed.json()] == [snapshot['id']]
    download = client.get('/api/export/snapshots/' + snapshot['id'] + '/download', headers=auth_headers)
    assert download.status_code == 200
    package = tmp_path / 'dataset.zip'
    package.write_bytes(download.content)
    folder = tmp_path / 'dataset'
    unpack_snapshot(package, folder, None)
    for split in ('train', 'val'):
        assert sorted(path.parent.name for path in (folder / split).glob('*/*.png')) == ['000', '001']

    async def server(*args, **kwargs):
        return {'id': 'default', 'name': 'fixture'}

    monkeypatch.setattr(training_runs, 'server_snapshot', server)
    request = TrainingCreate(name='分类训练', kind='yolo_classify', gpu_uuids=['GPU-test-1'],
        model_path='/fixtures/model-cls.pt', output_root='/fixtures/runs', snapshot_id=snapshot['id'])
    config, source, _ = await training_runs.configuration(env.db, env.user, request)
    assert source['format'] == 'classification'
    await env.db.rollback()
    output = tmp_path/'run'
    output.mkdir()
    folder.rename(output/'dataset')

    class FakeYolo:
        task = 'classify'

        def __init__(self, weights):
            assert weights == '/fixtures/model-cls.pt'

        def train(self, data, **kwargs):
            assert sorted(item.parent.name for item in Path(data).glob('val/*/*.png')) == ['000', '001']
            assert {key: kwargs[key] for key in ('imgsz', 'epochs', 'batch', 'workers', 'device', 'seed', 'patience', 'pretrained')} == {
                'imgsz': 224, 'epochs': 100, 'batch': 64, 'workers': 8, 'device': '0', 'seed': 42,
                'patience': 20, 'pretrained': True,
            }
            result = output/kwargs['name']
            result.mkdir()
            (result/'results.csv').write_text('epoch,metrics/accuracy_top1\n1,0.75\n', encoding='utf-8')

    monkeypatch.setitem(sys.modules, 'ultralytics', SimpleNamespace(YOLO=FakeYolo))
    monkeypatch.setattr(Path, 'symlink_to', lambda self, target: os.link(target, self))
    code = build_script(config).replace('/output', output.as_posix())
    exec(compile(code, 'train.py', 'exec'), {'__name__': '__main__'})
    evidence = collect_metrics(output/config['output_subdir'])
    assert evidence['recorded_labels'] == ['清晰', '模糊']
    assert evidence['metrics'][0]['last'] == .75
