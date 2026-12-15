"""Stage 2 runs against SQLite, generated images and stand-in model runtimes."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace
from uuid import uuid4
import zipfile

from PIL import Image
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
import yaml

from schemas.training_run import TrainingCreate, UNIFIED_TRAINING_IMAGE
from services import checkpoint_predict, model_output_runner, training_dataset, training_executor, training_metrics
from services.snapshot_jobs import process_one
from services.training_config import build_script, catalog, effective_config
from tests.test_model_output import request as output_request
from tests.test_model_preview import pclient, upload as submit_preview, validation_tables


KEYPOINTS = ['鼻尖', '左耳']
BOX = dict(label='人', x=10, y=5, width=20, height=15)


def picture(color):
    file = BytesIO()
    Image.new('RGB', (100, 50), color).save(file, format='PNG')
    return file.getvalue()


def archive_bytes(entries, suffix):
    file = BytesIO()
    if suffix == 'zip':
        with zipfile.ZipFile(file, 'w') as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
    else:
        with tarfile.open(fileobj=file, mode='w:gz' if suffix=='tar.gz' else 'w') as archive:
            for name, data in entries.items():
                data = data.encode() if isinstance(data, str) else data
                member = tarfile.TarInfo(name)
                member.size = len(data)
                archive.addfile(member, BytesIO(data))
    return file.getvalue()


def upload(client, path, headers, entries, suffix='zip'):
    data = archive_bytes(entries, suffix)
    return client.post(path+'/validation-uploads', headers=headers, files={'file': ('val.'+suffix, data)})


def project_images(client, headers, project):
    project_path = f'/api/projects/{project.id}'
    response = client.put(project_path, headers=headers, json={'label_schema': {'labels':['人','猫'], 'keypoints':KEYPOINTS}})
    assert response.status_code == 200, response.text
    for color, boxes in [('red', [{**BOX, 'keypoints':[dict(name='左耳', x=22, y=10, visibility=1)]}]),
                         ('blue', [BOX])]:
        response = client.post('/api/assets/upload', headers=headers, params={'project_id': str(project.id)},
                               files={'file': ('project.png', picture(color), 'image/png')})
        assert response.status_code == 201, response.text
        annotation = client.post('/api/annotations', headers=headers, json={
            'asset_id': response.json()['asset_id'], 'annotation_data':{'boxes': boxes}})
        assert annotation.status_code == 201, annotation.text
        reviewed=client.post('/api/annotations/'+annotation.json()['id']+'/review', headers=headers, json={'approved':True})
        assert reviewed.status_code == 200, reviewed.text
    return f'/api/export/projects/{project.id}'


def yolo_bundle(color='green', pose=False):
    yaml_config = 'names: [猫, 人]\n'
    points = ''
    if pose:
        yaml_config += 'kpt_shape: [2, 3]\n'
        points = ' 0.22 0.2 1 0 0 0'
    return {'nested/data.yaml':yaml_config, 'nested/images/val/sample.png':picture(color),
            'nested/labels/val/sample.txt':'1 .2 .25 .2 .3'+points}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,target,suffix', [('yolo','yolo','zip'),('yolo_pose','yolo_pose','tar'),('coco','coco','tar.gz')])
async def test_external_validation_preview_download_and_async_freeze(client, auth_headers, test_project, test_engine,
                                                                    tmp_path, kind, target, suffix):
    path = project_images(client, auth_headers, test_project)
    image = picture('green')
    if kind=='coco':
        doc = dict(categories=[dict(id=9,name='人')], images=[dict(id=22,file_name='images/sample.png',width=100,height=50)],
                   annotations=[dict(id=7,image_id=22,category_id=9,bbox=[10,5,20,15])])
        entries = {'nested/annotations/instances_val.json':json.dumps(doc), 'nested/images/sample.png':image}
    else:
        entries = yolo_bundle(pose=kind=='yolo_pose')
    uploaded = upload(client,path,auth_headers,entries,suffix)
    assert uploaded.status_code == 201, uploaded.text
    receipt = uploaded.json()
    assert receipt['format']==kind and receipt['image_count']==1 and receipt['images_by_label']=={'人':1}
    assert receipt['label_mapping']==({'9':'人'} if kind=='coco' else {'0':'猫','1':'人'})
    body=dict(format=target, require_keypoints=kind=='yolo_pose', selection=dict(mode='custom_val',
        validation_upload_id=receipt['validation_upload_id']))
    response=client.post(path+'/splits/preview',headers=auth_headers,json=body)
    assert response.status_code==200, response.text
    preview=response.json()
    assert preview['can_freeze'] and preview['images_by_split']=={'train':1 if kind=='yolo_pose' else 2,'val':1}
    assert preview['scope_total']==2
    assert preview['review_counts']=={'approved':preview['images_by_split']['train']}
    assert preview['excluded_counts']==({'keypoints':1} if kind=='yolo_pose' else {})
    assert preview['labels_by_split']['val']=={'人':1,'猫':0}
    body['preview_token']=preview['preview_token']
    download=client.post(path+'/packages',headers=auth_headers,json=body)
    assert download.status_code==200, download.text if download.status_code!=200 else ''
    with zipfile.ZipFile(BytesIO(download.content)) as archive:
        manifest=json.loads(archive.read('manifest.json'))
        row=next(row for row in manifest['assets'] if row['split']=='val')
        assert manifest['validation_source']=='uploaded' and row['review_status']=='approved'
        assert row['content_hash']==hashlib.sha256(image).hexdigest()==hashlib.sha256(archive.read(row['image_path'])).hexdigest()
        if kind=='coco':
            data=json.loads(archive.read('annotations/instances_val.json'))
            assert data['annotations'][0]['bbox']==[10,5,20,15]
        else:
            values=archive.read(f"labels/val/{row['asset_id']}.txt").decode().split()
            assert list(map(float,values))==pytest.approx([0,.2,.25,.2,.3]+([.22,.2,1,0,0,0] if kind=='yolo_pose' else []))
            if kind=='yolo_pose':
                cfg=yaml.safe_load(archive.read('data.yaml'))
                assert cfg['kpt_shape']==manifest['kpt_shape']==[2,3] and manifest['keypoints']==KEYPOINTS
                train=next(row for row in manifest['assets'] if row['split']=='train')
                assert archive.read(f"labels/train/{train['asset_id']}.txt").decode().split()[5:]==['0','0','0','0.2200000000','0.2000000000','1']
    queue=client.post(path+'/snapshots/jobs',headers=auth_headers,json=body)
    assert queue.status_code==202, queue.text
    assert await process_one(async_sessionmaker(test_engine,expire_on_commit=False))
    jobs=client.get(path+'/snapshot-jobs',headers=auth_headers).json()
    assert jobs[0]['status']=='completed',jobs
    snapshot=client.get(path+'/snapshots',headers=auth_headers,params={'detection_only':True}).json()[0]
    assert snapshot['manifest']['assets']==manifest['assets']
    if kind=='yolo_pose':
        frozen_file=tmp_path/'pose.zip';frozen_file.write_bytes(download.content)
        root=tmp_path/'dataset'
        training_executor.unpack_snapshot(frozen_file,root,'yolo_pose')
        labels_before={item:item.read_bytes() for item in (root/'labels').rglob('*.txt')}
        prepared=training_dataset.prepare_detection(str(root/'data.yaml'),tmp_path/'prepared','yolo_pose',['人'],link_image=shutil.copyfile)
        data=yaml.safe_load(Path(prepared).read_text(encoding='utf-8'))
        assert data['names']==['人'] and data['kpt_shape']==[2,3]
        assert list((tmp_path/'prepared/valid/labels').glob('*.txt'))[0].read_text().split()[5:]==values[5:]
        assert all(item.read_bytes()==value for item,value in labels_before.items())
        roundtrip=client.post(path+'/validation-uploads',headers=auth_headers,files={'file':('platform.zip',download.content)})
        assert roundtrip.status_code==201,roundtrip.text
        assert roundtrip.json()['kpt_shape']==[2,3]


def test_external_validation_rejects_traversal_invalid_pose_and_leakage(client, auth_headers, test_project):
    path=project_images(client,auth_headers,test_project)
    assert upload(client,path,auth_headers,{'../escaped.png':picture('red')}).status_code==422
    invalid=yolo_bundle(pose=True); invalid['nested/data.yaml']='names: [猫, 人]\nkpt_shape: [3, 3]\n'
    assert upload(client,path,auth_headers,invalid).status_code==422
    invalid=yolo_bundle(); invalid['nested/labels/val/sample.txt']='1 .2 .2 .8 .8'
    assert upload(client,path,auth_headers,invalid).status_code==422
    positional=yolo_bundle(); del positional['nested/data.yaml']
    good=upload(client,path,auth_headers,positional).json()
    assert good['label_mapping']=={'0':'人','1':'猫'}
    first=upload(client,path,auth_headers,yolo_bundle()).json()
    second=upload(client,path,auth_headers,yolo_bundle('yellow')).json()
    body=dict(format='yolo',selection=dict(mode='custom_val',validation_upload_id=first['validation_upload_id'],
                                           budgets={'人':1}, ratios={'test':50}))
    plan=client.post(path+'/splits/preview',headers=auth_headers,json=body).json()
    assert plan['images_by_split']=={'train':1,'test':1,'val':1}
    body['selection']['validation_upload_id']=second['validation_upload_id']
    body['preview_token']=plan['preview_token']
    assert client.post(path+'/packages',headers=auth_headers,json=body).status_code==409
    duplicate=upload(client,path,auth_headers,yolo_bundle('red')).json()
    body=dict(selection=dict(mode='custom_val',validation_upload_id=duplicate['validation_upload_id'],check_duplicates=True))
    plan=client.post(path+'/splits/preview',headers=auth_headers,json=body).json()
    assert not plan['can_freeze'] and {error['code'] for error in plan['errors']} >= {'source_leakage','near_duplicate_leakage'}
    assert client.post(path+'/packages',headers=auth_headers,json=body).status_code==409
    near=yolo_bundle('red')
    modified=BytesIO()
    with Image.open(BytesIO(near['nested/images/val/sample.png'])) as red:
        red.putpixel((0,0),(254,0,0));red.save(modified,format='PNG')
    near['nested/images/val/sample.png']=modified.getvalue()
    body['selection']['validation_upload_id']=upload(client,path,auth_headers,near).json()['validation_upload_id']
    plan=client.post(path+'/splits/preview',headers=auth_headers,json=body).json()
    assert not plan['can_freeze'] and {error['code'] for error in plan['errors']}=={'near_duplicate_leakage'}


def test_yolo_validation_converts_to_coco_and_expired_upload_is_cleaned(client, auth_headers, test_project):
    import os
    from services.validation_upload import project_directory
    path=project_images(client,auth_headers,test_project)
    receipt=upload(client,path,auth_headers,yolo_bundle()).json()
    body=dict(format='coco',selection=dict(mode='custom_val',validation_upload_id=receipt['validation_upload_id']))
    result=client.post(path+'/packages',headers=auth_headers,json=body)
    assert result.status_code==200,result.text if result.status_code!=200 else ''
    with zipfile.ZipFile(BytesIO(result.content)) as archive:
        annotation=json.loads(archive.read('annotations/instances_val.json'))['annotations'][0]
        assert annotation['category_id']==1 and annotation['bbox']==pytest.approx([10,5,20,15])
    staged=project_directory(test_project)/receipt['validation_upload_id']
    os.utime(staged,(0,0))
    assert client.post(path+'/packages',headers=auth_headers,json=body).status_code==404
    assert upload(client,path,auth_headers,yolo_bundle()).status_code==201 and not staged.exists()


def test_pose_scripts_and_metrics(tmp_path):
    request=TrainingCreate(name='pose',kind='yolo_pose',snapshot_id=uuid4(),gpu_uuids=['GPU-a','GPU-b'])
    docker=effective_config(request)
    assert docker['image']==UNIFIED_TRAINING_IMAGE and catalog()['yolo_pose']['dataset_formats']==['yolo_pose']
    script=build_script({**docker,'runtime_dataset':'/output/dataset/data.yaml'})
    compile(script,'docker_pose','exec')
    assert '"device": "0,1"' in script and 'enable_muon_compat()' in script
    k8s=TrainingCreate(name='pose',kind='yolo_pose',dataset_path='/adb-ssd-mount/ai/chen/training/data.yaml',
        output_root='/adb-ssd-mount/ai/chen/training/runs',execution_backend='k8s',k8s={'nodes':['a','b'],'gpus_per_node':2})
    script=build_script(effective_config(k8s))
    compile(script,'k8s_pose','exec')
    assert 'WORLD_SIZE' in script and '/ai/chen/training/data.yaml' in script and 'training_config.json' in script
    with pytest.raises(ValueError,match='整除'):
        TrainingCreate(name='pose',kind='yolo_pose',snapshot_id=uuid4(),gpu_uuids=['GPU-a','GPU-b'],parameters={'batch':3})
    (tmp_path/'results.csv').write_text('epoch,metrics/mAP50(P),metrics/mAP50-95(P),train/pose_loss\n1,0.4,0.2,1.0\n')
    stats=training_metrics.collect_metrics(tmp_path)
    assert {metric['name']:metric['direction'] for metric in stats['metrics']}=={
        'metrics/mAP50(P)':'higher','metrics/mAP50-95(P)':'higher','train/pose_loss':'lower'}


def test_standalone_pose_and_image_self_check(tmp_path, monkeypatch):
    import torch
    train_path = Path(__file__).resolve().parents[3] / 'deploy/training/train.py'
    monkeypatch.syspath_prepend(str(train_path.parent))
    cli = runpy.run_path(str(train_path))
    monkeypatch.setitem(cli['main'].__globals__, 'WEIGHTS', tmp_path)
    monkeypatch.setitem(cli['main'].__globals__, 'DAMO_WEIGHTS', tmp_path)
    calls=[]

    class Model:
        def __init__(self, path):
            self.task='pose' if '-pose' in path else 'classify' if '-cls' in path else 'detect'
            calls.append(Path(path).name)

        def train(self, **options):
            calls.append(options)

    def muon_update(grads, momentum, nesterov):
        momentum[0].copy_(grads[0]*.05)
        return grads

    mocked_rfdetr=SimpleNamespace(_detect_num_classes_for_training=lambda _:1,train=lambda:None)
    monkeypatch.setitem(sys.modules,'ultralytics',SimpleNamespace(YOLO=Model))
    monkeypatch.setitem(sys.modules,'ultralytics.optim.muon',SimpleNamespace(muon_update=muon_update))
    monkeypatch.setitem(sys.modules,'rfdetr',SimpleNamespace(RFDETR=mocked_rfdetr,RFDETRLarge=mocked_rfdetr,RFDETR2XLarge=mocked_rfdetr))
    monkeypatch.setitem(sys.modules,'rfdetr.config',SimpleNamespace(RFDETRLargeConfig=lambda:SimpleNamespace(pretrain_weights='rf-detr-large-2026.pth')))
    monkeypatch.setitem(sys.modules,'training_dataset',training_dataset)
    monkeypatch.setitem(sys.modules,'training_muon',SimpleNamespace(enable_muon_compat=lambda:calls.append('muon')))
    monkeypatch.setattr(torch.cuda,'device_count',lambda:2)
    monkeypatch.setitem(sys.modules,'damo.apis',SimpleNamespace(Trainer=type('Trainer', (), {})))
    coco=SimpleNamespace()
    monkeypatch.setitem(sys.modules,'pycocotools',SimpleNamespace(coco=coco))
    monkeypatch.setitem(sys.modules,'pycocotools.coco',coco)
    import detection_trainers.damo_yolo

    damo_names=[f'damo-{size}.pth' for size in detection_trainers.damo_yolo.DAMO_CONFIGS]
    (tmp_path/'SHA256SUMS').write_text(''.join(f'{hashlib.sha256(b"mocked").hexdigest()}  {name}\n' for name in damo_names))
    for name in (*cli['MODELS'].values(),*cli['CLASSIFICATION_WEIGHTS'],*cli['POSE_WEIGHTS'],*damo_names):
        (tmp_path/name).write_bytes(b'mocked')
    cli['main'](['--check-image'])
    assert set(cli['POSE_WEIGHTS']) <= set(calls)
    pose=tmp_path/'yolo11x-pose.pt'
    pose.unlink()
    with pytest.raises(FileNotFoundError, match=pose.name):
        cli['main'](['--check-image'])
    pose.write_bytes(b'mocked')
    (tmp_path/'damo-l.pth').write_bytes(b'corrupted')
    with pytest.raises(AssertionError, match='damo-l.pth'):
        cli['main'](['--check-image'])
    data=tmp_path/'data.yaml';data.write_text('kpt_shape: [2, 3]\n')
    argv=['yolo_pose','--data',str(data),'--model','yolo11s-pose.pt','--name','checked']
    cli['main'](argv)
    assert calls[-2]=='muon' and calls[-1]['device']=='0,1' and calls[-1]['batch']==16
    with pytest.raises(SystemExit):cli['main'](argv+['--batch','3'])
    data.write_text('kpt_shape: [2, 4]\n')
    with pytest.raises(SystemExit):cli['main'](argv)


@pytest.mark.parametrize('format',['onnx','tensorrt'])
def test_pose_output_preserves_metadata_in_onnx_and_engine(format, tmp_path, monkeypatch):
    import onnx
    from onnx import TensorProto, helper
    runner=model_output_runner
    source=tmp_path/'best.pt';source.write_bytes(b'pose')

    class Model:
        task='pose'
        names={0:'人'}
        model=SimpleNamespace(yaml={'kpt_shape':[2,3]})

        def __init__(self,path):
            self.path=Path(path)

        def export(self,**options):
            assert 'half' not in options and 'nms' not in options
            shape=[1,3,640,640]
            graph=helper.make_graph([helper.make_node('Identity',['in'],['out'])],'fixture',
                [helper.make_tensor_value_info('in',TensorProto.FLOAT,shape)],
                [helper.make_tensor_value_info('out',TensorProto.FLOAT,shape)])
            path=self.path.with_suffix('.onnx')
            onnx.save(helper.make_model(graph),path)
            return str(path)

    monkeypatch.setitem(sys.modules,'ultralytics',SimpleNamespace(YOLO=Model))
    monkeypatch.setattr(runner,'Path',lambda path:tmp_path if path=='/output' else Path(path))
    config=dict(kind='model_export',model_kind='yolo_pose',model_path=str(source),output_subdir='cpu',
        gpu_uuids=[],output=output_request(format='onnx').model_dump(),pose_metadata={'kpt_shape':[2,3],'keypoints':KEYPOINTS})
    runner.run(config)
    output=tmp_path/'cpu'
    model=onnx.load(output/'source.onnx')
    assert json.loads({item.key:item.value for item in model.metadata_props}['keypoints'])==KEYPOINTS
    assert json.loads((output/'classes.json').read_text(encoding='utf-8'))['kpt_shape']==[2,3]
    if format=='tensorrt':
        package=tmp_path/'export.zip'
        training_executor.pack_onnx(output,package)
        received=tmp_path/'received'
        training_executor.unpack_onnx(package,received)
        executable=tmp_path/'trtexec';executable.touch()
        monkeypatch.setattr(runner,'TRTEXEC',str(executable))
        monkeypatch.setattr(runner,'tensorrt_version',lambda:'10.0')
        def execute(args,**_):
            if args[0]==str(executable):
                (tmp_path/'gpu/model.engine').write_bytes(b'fixture engine')
            return subprocess.CompletedProcess(args,0,'fixture gpu')
        monkeypatch.setattr(runner.subprocess,'run',execute)
        runner.run({**config,'received_onnx':True,'model_path':str(received/'model.onnx'),'output_subdir':'gpu',
            'gpu_uuids':['GPU-fixture'],'output':{**config['output'],'format':'tensorrt'}})
        files=training_executor.repository_metadata(tmp_path/'gpu','model.engine')['files']
        assert {row['path'] for row in files}=={'model.engine','classes.json'}
        assert json.loads((tmp_path/'gpu/classes.json').read_text(encoding='utf-8'))['keypoints']==KEYPOINTS


@pytest.mark.asyncio
async def test_pose_checkpoint_inherits_historical_training_image(monkeypatch):
    from schemas.validation import CheckpointInput
    from services import checkpoint_validation

    old_image = 'aisfh5.com:9091/ai/jashan_train:' + 'yolo-rfdetr-cls'
    training_id = uuid4()
    training = SimpleNamespace(status='completed', output_dir='/test/outputs', kind='yolo_pose',
        config={'image': old_image, 'output_subdir': 'run'}, server={'id': 'default'}, source={'keypoints': KEYPOINTS})

    async def scoped(db, request_id, tenant_id):
        assert request_id == training_id and tenant_id == 1
        return training

    async def server_snapshot(*args):
        return {'id': 'default'}

    async def probe(db, run):
        assert run.model_snapshot['checkpoint']['image'] == old_image
        return {'weight_sha256': '0' * 64, 'image_digest': 'sha256:' + '1' * 64}

    async def noop(*args):
        pass

    monkeypatch.setattr(checkpoint_validation.training_runs, 'scoped', scoped)
    monkeypatch.setattr(checkpoint_validation.training_runs, 'connection', noop)
    monkeypatch.setattr(checkpoint_validation.training_runs, 'server_snapshot', server_snapshot)
    monkeypatch.setattr(checkpoint_validation, 'assert_free', noop)
    monkeypatch.setattr(checkpoint_validation, 'probe', probe)

    config = CheckpointInput(kind='yolo_pose', weight_path='/test/outputs/run/best.pt', training_run_id=training_id)
    snapshot = await checkpoint_validation.snapshot(None, SimpleNamespace(tenant_id=1), config)
    assert snapshot['checkpoint']['image'] == old_image


def test_pose_checkpoint_predict_returns_points(tmp_path,monkeypatch):
    from schemas.validation import CheckpointInput
    checkpoint=CheckpointInput(kind='yolo_pose',weight_path='/host/best.pt')
    assert checkpoint.image==UNIFIED_TRAINING_IMAGE
    class Tensor(list):
        def cpu(self):return self
        def tolist(self):return list(self)

    result=SimpleNamespace(boxes=SimpleNamespace(xyxy=Tensor([[1,2,83,40]]),cls=Tensor([0]),conf=Tensor([.9])),
        keypoints=SimpleNamespace(data=Tensor([[[25,15,.9],[40,20,.3]]])))
    model=SimpleNamespace(task='pose',names={0:'人'},model=SimpleNamespace(),predict=lambda *a,**kw:[result])
    monkeypatch.setitem(sys.modules,'ultralytics',SimpleNamespace(YOLO=lambda _:model))
    data=picture('green')
    digest=hashlib.sha256(data).hexdigest()
    original_sha=checkpoint_predict.sha
    monkeypatch.setattr(checkpoint_predict,'sha',lambda path:'a'*64 if str(path).startswith('/weights/') else original_sha(path))
    (tmp_path/'input').mkdir();(tmp_path/'input/sample.png').write_bytes(data)
    (tmp_path/'input/manifest.json').write_text(json.dumps([dict(file='sample.png',asset_id='image',width=100,height=50,sha256=digest)]))
    (tmp_path/'config.json').write_text(json.dumps(dict(**checkpoint.model_dump(mode='json'),weight_sha256='a'*64,keypoints=KEYPOINTS,
        policy={'inference_confidence':.01,'nms_iou':.45,'labels':[],'label_mapping':{}})))
    checkpoint_predict.predict_batch(tmp_path)
    box=json.loads((tmp_path/'results/image.json').read_text(encoding='utf-8'))['boxes'][0]
    assert box['keypoints']==[dict(name='鼻尖',x=25,y=15,visibility=2),dict(name='左耳',x=40,y=20,visibility=0)]


@pytest.mark.asyncio
async def test_pose_keypoints_survive_quick_preview_api(pclient, auth_headers, test_engine, monkeypatch):
    from services import checkpoint_validation as cp, validation
    box={**BOX,'score':.9,'keypoints':[dict(name=KEYPOINTS[0],x=20,y=10,visibility=2)]}

    async def snapshot(db,user,request,*,preview=False):
        assert preview and request.kind=='yolo_pose'
        checkpoint={**request.model_dump(),'weight_sha256':'a'*64,'image_digest':'sha256:'+'b'*64}
        return dict(source='checkpoint',id='a'*64,revision=1,name='best.pt',checkpoint=checkpoint,
                    execution=dict(id='owned',active=True,prepared=False))

    async def infer(*_):return dict(boxes=[box])
    async def validate(*_,**__):return None
    async def stop(db,run):
        run.model_snapshot={**run.model_snapshot,'execution':{**run.model_snapshot['execution'],'active':False}}

    for name, stub in [('snapshot',snapshot),('infer',infer),('validate_context',validate),('stop',stop)]:
        monkeypatch.setattr(cp,name,stub)
    response=submit_preview(pclient,auth_headers,picture('green'),{'checkpoint':{'kind':'yolo_pose','weight_path':'/models/best.pt'}})
    assert response.status_code==201,response.text
    assert await validation.process_one(async_sessionmaker(test_engine,expire_on_commit=False))
    detail=pclient.get('/api/model-previews/'+response.json()['id'],headers=auth_headers).json()
    assert detail['status']=='completed' and detail['items'][0]['predictions']==[box]
