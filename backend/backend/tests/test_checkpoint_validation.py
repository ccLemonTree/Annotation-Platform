"""Offline checkpoint validation uses isolated storage and simulated remote transport."""
from uuid import UUID
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.test_model_preview import pclient, upload
from tests.test_validation import validation_tables, vclient, ready, create_set


def checkpoint(**changes):
    return {**dict(server_id='default', kind='yolo26', weight_path='/models/best.pt', device='cpu', class_names=[]), **changes}


@pytest.fixture
def remote(monkeypatch):
    from services import checkpoint_validation as service
    calls=[]
    async def probe(db,user,request):
        calls.append(request)
        return dict(source='checkpoint',id='a'*64,revision=1,name='best.pt',
            checkpoint={**request.model_dump(mode='json'),'server':{'id':'default','name':'fixture','revision':0},
            'weight_sha256':'a'*64,'image_digest':'sha256:'+'b'*64},execution={'id':'11111111-1111-4111-8111-111111111111','active':True,'prepared':False})
    monkeypatch.setattr(service,'snapshot',probe)
    return calls


def test_checkpoint_request_is_exclusive_and_validated():
    from schemas.validation import ValidationRunCreate
    from pydantic import ValidationError
    set_id='22222222-2222-4222-8222-222222222222'
    request=ValidationRunCreate(set_id=set_id,checkpoint=checkpoint())
    assert request.model_id is None and request.checkpoint.weight_path=='/models/best.pt'
    for fields in ({}, {'model_id':set_id,'checkpoint':checkpoint()}, {'checkpoint':checkpoint(weight_path='/etc/passwd')},
                   {'checkpoint':checkpoint(kind='swift_sft')}, {'checkpoint':checkpoint(device='0')}):
        with pytest.raises(ValidationError):ValidationRunCreate(set_id=set_id,**fields)


@pytest.mark.asyncio
async def test_checkpoint_creation_and_worker_reuse_metrics(vclient,auth_headers,ready,remote,test_engine,test_db,monkeypatch):
    from services import checkpoint_validation as cp, validation
    from models.validation import ValidationRun
    dataset=create_set(vclient,auth_headers,ready)
    response=vclient.post('/api/validation/runs',headers=auth_headers,json={'set_id':dataset['id'],'checkpoint':checkpoint()})
    assert response.status_code==201,response.text
    run=response.json();assert run['model']['source']=='checkpoint' and run['model']['weight_sha256']=='a'*64
    async def infer(sessions,current,sample):
        assert current.model_snapshot['checkpoint']['weight_path']=='/models/best.pt'
        return dict(boxes=[dict(label='person',x=1,y=2,width=10,height=20,score=.95)])
    async def validate(db,current,lock=False):return None
    async def stop(db,current):
        current.model_snapshot={**current.model_snapshot,'execution':{**current.model_snapshot['execution'],'active':False}}
    monkeypatch.setattr(cp,'infer',infer);monkeypatch.setattr(cp,'validate_context',validate);monkeypatch.setattr(cp,'stop',stop)
    assert await validation.process_one(async_sessionmaker(test_engine,expire_on_commit=False))
    report=vclient.get('/api/validation/runs/'+run['id']+'/report',headers=auth_headers).json()
    assert report['run']['status']=='completed' and report['run']['metrics']['tp']==1
    assert report['run']['metrics']['fp']==report['run']['metrics']['fn']==0
    await test_db.refresh(ready['annotation']);assert ready['annotation'].version==1


@pytest.mark.asyncio
async def test_upload_failure_is_reported_for_the_whole_batch(vclient,auth_headers,ready,remote,test_engine,monkeypatch):
    from uuid import uuid4
    from fastapi import HTTPException
    from models.validation import ValidationSet
    from services import checkpoint_validation as cp,validation
    dataset=create_set(vclient,auth_headers,ready)
    sessions=async_sessionmaker(test_engine,expire_on_commit=False)
    async with sessions() as db:
        row=await db.get(ValidationSet,UUID(dataset['id']))
        row.samples=[row.samples[0],{**row.samples[0],'asset_id':str(uuid4())}]
        row.total=2;await db.commit()
    run=vclient.post('/api/validation/runs',headers=auth_headers,json={'set_id':dataset['id'],'checkpoint':checkpoint()}).json()
    message='验证图片包上传失败，尚未启动推理：文件上传超时'
    async def infer(*args):raise HTTPException(504,message)
    async def validate(*args,**kwargs):return None
    async def stop(db,current):
        current.model_snapshot={**current.model_snapshot,'execution':{**current.model_snapshot['execution'],'active':False}}
    monkeypatch.setattr(cp,'infer',infer);monkeypatch.setattr(cp,'validate_context',validate);monkeypatch.setattr(cp,'stop',stop)
    assert await validation.process_one(sessions)
    report=vclient.get('/api/validation/runs/'+run['id']+'/report',headers=auth_headers).json()
    assert report['run']['status']=='failed' and report['run']['error']==message
    assert len(report['items'])==2 and all(item['error']==message for item in report['items'])
    assert not await validation.process_one(sessions)


@pytest.mark.asyncio
async def test_checkpoint_creation_still_requires_admin(vclient,auth_headers,ready,remote,test_db,test_user):
    dataset=create_set(vclient,auth_headers,ready)
    # Authentication and role checks run before any remote probe.
    assert vclient.post('/api/validation/runs',json={'set_id':dataset['id'],'checkpoint':checkpoint()}).status_code==401
    test_user.role='annotator';await test_db.commit()
    assert vclient.post('/api/validation/runs',headers=auth_headers,json={'set_id':dataset['id'],'checkpoint':checkpoint()}).status_code==403
    assert not remote


@pytest.mark.asyncio
async def test_checkpoint_cancel_discards_late_prediction(vclient,auth_headers,ready,remote,test_engine,monkeypatch):
    from services import checkpoint_validation as cp, validation
    dataset=create_set(vclient,auth_headers,ready)
    run=vclient.post('/api/validation/runs',headers=auth_headers,json={'set_id':dataset['id'],'checkpoint':checkpoint()}).json()
    async def validate(db,current,lock=False):return None
    async def stop(db,current):
        current.model_snapshot={**current.model_snapshot,'execution':{**current.model_snapshot['execution'],'active':False}}
    async def infer(sessions,current,sample):
        assert vclient.post('/api/validation/runs/'+run['id']+'/cancel',headers=auth_headers).status_code==200
        return dict(boxes=[dict(label='person',x=1,y=2,width=10,height=20,score=.95)])
    monkeypatch.setattr(cp,'infer',infer);monkeypatch.setattr(cp,'validate_context',validate);monkeypatch.setattr(cp,'stop',stop)
    await validation.process_one(async_sessionmaker(test_engine,expire_on_commit=False))
    report=vclient.get('/api/validation/runs/'+run['id']+'/report',headers=auth_headers).json()
    assert report['run']['status']=='canceled' and not report['run']['remote_active']
    assert report['items'][0]['status']=='canceled' and not report['items'][0]['predictions']


@pytest.mark.asyncio
async def test_failed_stop_retains_reservation_and_prevents_retry(vclient,auth_headers,ready,remote,monkeypatch):
    from services import checkpoint_validation as cp
    from fastapi import HTTPException
    dataset=create_set(vclient,auth_headers,ready)
    run=vclient.post('/api/validation/runs',headers=auth_headers,json={'set_id':dataset['id'],'checkpoint':checkpoint()}).json()
    async def stop(db,current):raise HTTPException(503,'timeout')
    async def validate(db,current,lock=False):return None
    monkeypatch.setattr(cp,'stop',stop);monkeypatch.setattr(cp,'validate_context',validate)
    canceled=vclient.post('/api/validation/runs/'+run['id']+'/cancel',headers=auth_headers).json()
    assert canceled['remote_active'] and canceled['status']=='canceled'
    assert vclient.post('/api/validation/runs/'+run['id']+'/retry',headers=auth_headers).status_code==409


@pytest.mark.asyncio
async def test_manual_checkpoint_probes_hash_and_freezes_server(test_db,test_user,monkeypatch):
    from services import checkpoint_validation as cp
    from schemas.validation import CheckpointInput
    async def probe(db,run,action):
        assert action=='probe' and run.model_snapshot['checkpoint']['weight_path']=='/models/best.pt'
        return dict(weight_sha256='c'*64,image_digest='sha256:'+'d'*64)
    monkeypatch.setattr(cp,'remote',probe)
    snapshot=await cp.snapshot(test_db,test_user,CheckpointInput(**checkpoint()))
    assert snapshot['checkpoint']['weight_sha256']=='c'*64 and snapshot['execution']['active']
    assert snapshot['checkpoint']['server']['id']=='default'


@pytest.mark.asyncio
@pytest.mark.parametrize('status',['running','starting','stopping','unknown','draft','completed','failed','canceled'])
async def test_active_training_checkpoint_is_preview_only(status,monkeypatch):
    from types import SimpleNamespace
    from config.settings import settings
    from fastapi import HTTPException
    from schemas.validation import CheckpointInput
    from services import checkpoint_validation as cp,training_runs
    user=SimpleNamespace(tenant_id=1)
    training=SimpleNamespace(status=status,output_dir='/runs/owned',kind='yolo26',server={'id':'default','name':settings.GPU_SERVER_NAME},
        config={'output_subdir':'train','image':'fixture-image'})
    calls=[]
    async def scoped(*args):return training
    async def server(*args):return {'id':'default','name':'fixture','revision':0}
    async def probe(db,run,action):
        calls.append(action)
        assert run.model_snapshot['checkpoint']['image']=='fixture-image'
        return dict(weight_sha256='c'*64,image_digest='sha256:'+'d'*64)
    monkeypatch.setattr(training_runs,'scoped',scoped);monkeypatch.setattr(training_runs,'server_snapshot',server)
    monkeypatch.setattr(cp,'remote',probe)
    request=CheckpointInput(**checkpoint(training_run_id='11111111-1111-4111-8111-111111111111',weight_path='/runs/owned/train/best.pt'))
    if status in ('draft',*training_runs.ACTIVE):
        with pytest.raises(HTTPException) as error:await cp.snapshot(None,user,request)
        assert error.value.status_code==409 and not calls
    if status=='draft':
        with pytest.raises(HTTPException) as error:await cp.snapshot(None,user,request,preview=True)
        assert error.value.status_code==409 and not calls
    else:
        result=await cp.snapshot(None,user,request,preview=True)
        assert result['checkpoint']['weight_sha256']=='c'*64 and calls==['probe']
        for changes in ({'weight_path':'/other/best.pt'},{'kind':'rfdetr_medium','class_names':['fire']}):
            with pytest.raises(HTTPException) as error:await cp.snapshot(None,user,request.model_copy(update=changes),preview=True)
            assert error.value.status_code==400 and calls==['probe']


@pytest.mark.asyncio
@pytest.mark.parametrize('backend,cross', [('docker', False), ('docker', True), ('k8s', True)])
@pytest.mark.parametrize('entry_point', ['dataset', 'image', 'video'])
async def test_training_artifact_runs_on_selected_server(
    pclient, vclient, ready, auth_headers, test_engine, tmp_path, monkeypatch, backend, cross, entry_point,
):
    import json
    from hashlib import sha256
    from pathlib import Path
    from types import SimpleNamespace
    from uuid import uuid4
    from config.settings import settings
    from models.validation import ValidationRun
    from services import checkpoint_validation as cp, model_preview_video, training_runs

    source = '嘉善移动' if backend == 'k8s' else 'training'
    source_id = str(uuid4()) if cross else 'default'
    training = SimpleNamespace(id=uuid4(), status='completed', kind='yolo26', output_dir='/runs/owned',
        server={'id': source_id, 'name': source},
        config={'execution_backend': backend, 'output_subdir': 'train', 'image': 'training-image'})
    target = {'id': 'default', 'name': 'validation', 'revision': 0}
    weight = b'isolated test checkpoint'
    digest = sha256(weight).hexdigest()
    logical = '/runs/owned/train/best.pt'
    physical = '/mount/owned/train/best.pt' if backend == 'k8s' else logical
    calls = []
    staged = {}

    async def scoped(db, identifier, tenant):
        assert identifier == training.id
        return training

    async def receipt(db, run, action, **values):
        assert run is training and action == 'artifact' and values.pop('path') == 'best.pt'
        calls.append('artifact')
        return dict(path=physical, logical_path=logical, bytes=len(weight), sha256=digest)

    async def server(db, identifier, tenant):
        assert identifier == target['id']
        return target

    async def connection(db, run):
        return None

    def bridge(name, request):
        if 'download' in request:
            assert name == source and request['download']['remotePath'] == physical
            Path(request['download']['localPath']).write_bytes(weight)
            calls.append('download')
            return {}
        assert name == target['name']
        if 'upload' in request:
            upload = request['upload']
            staged[upload['remotePath']] = Path(upload['localPath']).read_bytes()
            return {}
        payload = request['payload']
        action = payload['action']
        calls.append(action)
        config = payload['config']
        assert config['weight_path'] == logical
        directory = '/ai/chen/validation/runs/'+payload['execution']
        if action == 'probe':
            assert config['image'] == 'target-image'
            return {'weight_sha256': digest, 'image_digest': 'sha256:'+'b'*64}
        if action == 'stage':
            return {'directory': directory}
        assert action == 'start' and directory+'/input.zip' in staged
        assert (staged.get(directory+'/checkpoint.part') == weight) == cross
        return {'started': True}

    monkeypatch.setattr(cp, 'ROOT', tmp_path)
    (tmp_path/'services').mkdir()
    (tmp_path/'services/checkpoint_predict.py').write_text('# isolated worker', encoding='utf-8')
    monkeypatch.setattr(training_runs, 'scoped', scoped)
    monkeypatch.setattr(training_runs, 'server_snapshot', server)
    monkeypatch.setattr(training_runs, 'remote', receipt)
    monkeypatch.setattr(training_runs, 'connection', connection)
    monkeypatch.setattr(training_runs, 'bridge', bridge)
    monkeypatch.setattr(settings, 'GPU_SERVER_NAME', target['name'])
    payload = {'checkpoint': checkpoint(weight_path=logical, training_run_id=str(training.id), image='target-image')}
    if entry_point == 'dataset':
        dataset = create_set(vclient, auth_headers, ready)
        response = vclient.post('/api/validation/runs', headers=auth_headers, json={**payload, 'set_id': dataset['id']})
    elif entry_point == 'image':
        response = upload(pclient, auth_headers, ready['content'], payload)
    else:
        def preview_frames(stream, directory, interval):
            assert interval == 1
            (Path(directory)/'source').write_bytes(stream.read())
            frame = Path(directory)/'frame.jpg'
            frame.write_bytes(ready['content'])
            return {'duration': 1}, [frame]
        monkeypatch.setattr(model_preview_video, 'prepare', preview_frames)
        response = pclient.post('/api/model-previews', headers=auth_headers,
            data={'request': json.dumps({**payload, 'video_interval': 1})},
            files={'files': ('clip.mp4', b'test video', 'video/mp4')})
    assert response.status_code == 201, response.text
    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    async with sessions() as db:
        run = await db.get(ValidationRun, UUID(response.json()['id']))
    await cp.prepare(sessions, run)
    assert run.model_snapshot['execution']['prepared']
    assert calls.count('download') == int(cross)
    assert calls[-1] == 'start'


@pytest.mark.parametrize('kind', ['yolo26', 'embedding'])
@pytest.mark.parametrize('tampered', [False, True])
def test_target_rehashes_received_checkpoint(tmp_path, kind, tampered):
    import hashlib
    import zipfile
    from services import checkpoint_executor as executor

    expected = b'model'
    data = b'wrong' if tampered else expected
    part = tmp_path/'checkpoint.part'
    digest = hashlib.sha256(expected).hexdigest()
    if kind == 'embedding':
        with zipfile.ZipFile(part, 'w') as archive:
            archive.writestr('adapter_model.safetensors', data)
        digest = executor.manifest_sha256([dict(path='adapter_model.safetensors', sha256=digest)])
    else:
        part.write_bytes(data)
    config = dict(kind=kind, weight_path='/training/best.pt', source_sha256=digest, source_bytes=len(expected))
    if tampered:
        with pytest.raises(ValueError, match='SHA256'):
            executor.receive_weight(tmp_path, config)
        return
    weight, identity = executor.receive_weight(tmp_path, config)
    file = weight/'adapter_model.safetensors' if kind == 'embedding' else weight
    assert file.read_bytes() == expected and identity == digest and not part.exists()


def test_target_base_model_is_required_and_pinned_for_transferred_lora(tmp_path):
    from services.checkpoint_executor import transferred_identity

    base = tmp_path/'base'
    config = dict(kind='embedding', base_model_path=str(base))
    with pytest.raises(ValueError, match='模型目录'):
        transferred_identity(config, 'a'*64)
    base.mkdir()
    (base/'config.json').write_text('{}')
    weights = base/'model.safetensors'
    weights.write_bytes(b'model-v1')
    original = transferred_identity(config, 'a'*64)
    weights.write_bytes(b'model-v2')
    assert original != transferred_identity(config, 'a'*64)


@pytest.mark.asyncio
async def test_k8s_lora_source_probe_uses_training_directory_manifest(monkeypatch):
    from types import SimpleNamespace
    from config.settings import settings
    from services import checkpoint_validation as cp, training_runs

    training = SimpleNamespace(output_dir='/pv/job', config={'execution_backend': 'k8s', 'output_subdir': 'train'})
    files = [dict(path='adapter_config.json', bytes=10, sha256='a'*64),
             dict(path='adapter_model.safetensors', bytes=20, sha256='b'*64)]
    async def remote(db, run, action, **values):
        assert run is training and action == 'model_directory'
        assert values == dict(input_kind='adapter', path='checkpoint-30', entry='adapter_config.json')
        return dict(files=files)
    monkeypatch.setattr(training_runs, 'remote', remote)
    monkeypatch.setattr(settings, 'MAX_ARCHIVE_UPLOAD_SIZE', 5)
    receipt, digest = await cp.source_receipt(None, training, dict(
        weight_path='/pv/job/train/checkpoint-30', kind='embedding', base_model_path='/inference/base'))
    assert receipt['files'] == files and receipt['bytes'] == 30
    assert digest == cp.manifest_sha256(files)


def test_predictor_loads_weights_once_for_batch_and_keeps_class_mapping(tmp_path,monkeypatch):
    import json,sys,types
    from PIL import Image
    from services import checkpoint_predict as cp
    root=tmp_path;inputs=root/'input';inputs.mkdir()
    samples=[]
    for i in range(2):
        image=inputs/(str(i)+'.png');Image.new('RGB',(32,24)).save(image)
        samples.append(dict(asset_id=str(i),file=image.name,sha256=cp.sha(image),width=32,height=24))
    (inputs/'manifest.json').write_text(json.dumps(samples))
    (root/'config.json').write_text(json.dumps(dict(kind='yolo26',weight_path='/weights/best.pt',weight_sha256='weight',
        device='cpu',class_names=[],policy=dict(inference_confidence=.001,nms_iou=.45,labels=[],label_mapping={'person':'人'}))))
    original_sha=cp.sha;monkeypatch.setattr(cp,'sha',lambda path:'weight' if str(path).startswith('/weights/') else original_sha(path))
    loaded=[]
    class Tensor:
        def __init__(self,value):self.value=value
        def cpu(self):return self
        def tolist(self):return self.value
    class YOLO:
        names={0:'person'};task='detect'
        def __init__(self,path):loaded.append(path)
        def predict(self,*args,**kwargs):return [types.SimpleNamespace(boxes=types.SimpleNamespace(xyxy=Tensor([[1,2,11,12]]),conf=Tensor([.9]),cls=Tensor([0])))]
    monkeypatch.setitem(sys.modules,'ultralytics',types.SimpleNamespace(YOLO=YOLO))
    cp.predict_batch(root)
    assert len(loaded)==1
    assert all(json.loads((root/'results'/(str(i)+'.json')).read_text())['boxes'][0]['label']=='人' for i in range(2))


@pytest.mark.asyncio
async def test_prepare_transfers_verified_batch_and_persists_attempt(vclient,auth_headers,ready,remote,test_engine,monkeypatch):
    import json,zipfile
    from services import checkpoint_validation as cp,training_runs
    from models.validation import ValidationRun,ValidationSet
    from uuid import uuid4
    dataset=create_set(vclient,auth_headers,ready)
    sessions=async_sessionmaker(test_engine,expire_on_commit=False);actions=[];uploads=[];checks=[]
    async with sessions() as db:
        row=await db.get(ValidationSet,UUID(dataset['id']))
        row.samples=[{**row.samples[0],'asset_id':str(uuid4())} for _ in range(25)]
        row.total=25;await db.commit()
    created=vclient.post('/api/validation/runs',headers=auth_headers,json={'set_id':dataset['id'],'checkpoint':checkpoint()}).json()
    async def validate(db,current,lock=False):return None
    async def call(db,current,action,**values):
        actions.append(action)
        if action=='stage':return {'directory':'/owned/validation/attempt'}
        assert action=='start' and len(values['archive_sha256'])==64 and 'from rfdetr import RFDETR' in values['script']
        return {'started':True}
    async def connection(db,run):return None
    def upload(server,payload):
        with zipfile.ZipFile(payload['upload']['localPath']) as archive:
            manifest=json.loads(archive.read('manifest.json'))
            assert len(manifest)==25 and archive.read(manifest[0]['file'])==ready['content']
        uploads.append(payload['upload']['remotePath'])
    monkeypatch.setattr(cp,'validate_context',validate);monkeypatch.setattr(cp,'remote',call)
    monkeypatch.setattr(training_runs,'connection',connection);monkeypatch.setattr(training_runs,'bridge',upload)
    original=cp.active
    async def active(*args,**kwargs):
        checks.append(1)
        return await original(*args,**kwargs)
    monkeypatch.setattr(cp,'active',active);monkeypatch.setattr(cp,'monotonic',lambda:0,raising=False)
    async with sessions() as db:run=await db.get(ValidationRun,UUID(created['id']))
    await cp.prepare(sessions,run)
    async with sessions() as db:
        current=await db.get(ValidationRun,run.id)
        assert current.model_snapshot['execution']['prepared']
    assert actions==['stage','start'] and uploads==['/owned/validation/attempt/input.zip']
    assert len(checks)<=5, 'Preparing each image must not query the run context separately'


@pytest.mark.asyncio
async def test_restart_stops_old_attempt_and_never_relaunches(vclient,auth_headers,ready,remote,test_engine,monkeypatch):
    import asyncio
    import database
    from services import checkpoint_validation as cp,validation
    dataset=create_set(vclient,auth_headers,ready)
    run=vclient.post('/api/validation/runs',headers=auth_headers,json={'set_id':dataset['id'],'checkpoint':checkpoint()}).json()
    stopped=[]
    async def stop(db,current):
        stopped.append(str(current.id));current.model_snapshot={**current.model_snapshot,'execution':{**current.model_snapshot['execution'],'active':False}}
    async def idle(sessions):await asyncio.Event().wait()
    monkeypatch.setattr(cp,'stop',stop);monkeypatch.setattr(validation,'run_worker',idle);monkeypatch.setattr(validation,'_worker',None)
    monkeypatch.setattr(database,'AsyncSessionLocal',async_sessionmaker(test_engine,expire_on_commit=False))
    try:
        await validation.start_worker()
        report=vclient.get('/api/validation/runs/'+run['id']+'/report',headers=auth_headers).json()
        assert stopped==[run['id']] and report['run']['status']=='failed' and not report['run']['remote_active']
        assert report['items'][0]['status']=='failed'
    finally:await validation.stop_worker()


def test_executor_stop_cleans_only_owned_temporary_inputs(tmp_path,monkeypatch):
    import pathlib,sys,types
    from services import checkpoint_executor as executor
    execution='44444444-4444-4444-8444-444444444444'
    payload=dict(action='stage',run_id='33333333-3333-4333-8333-333333333333',execution=execution,
        config=dict(weight_path='/models/best.pt',weight_sha256='a'*64))
    monkeypatch.setattr(executor,'Path',lambda value:tmp_path if str(value)=='/ai/chen/validation/runs' else pathlib.Path(value))
    monkeypatch.setattr(executor,'state',lambda *args:None)
    monkeypatch.setitem(sys.modules,'fcntl',types.SimpleNamespace(LOCK_EX=2,flock=lambda *args:None))
    root=pathlib.Path(executor.execute(payload)['directory'])
    (root/'input').mkdir();(root/'input'/'sample.img').write_bytes(b'image')
    (root/'input.zip').write_bytes(b'archive');(root/'results').mkdir()
    (root/'results'/'sample.json').write_text('{}')
    payload['action']='stop'
    assert executor.execute(payload)==dict(stopped=True)
    assert not (root/'input').exists() and not (root/'input.zip').exists()
    assert (root/'results'/'sample.json').read_text()=='{}' and (root/'owner.json').exists() and (root/'.canceled').exists()

def test_preview_probe_legacy_python(tmp_path,monkeypatch):
    from services import checkpoint_executor as executor
    from types import SimpleNamespace
    weight=tmp_path/'best.pt'
    weight.write_bytes(b'checkpoint')
    def legacy_run(args,*,stdout,stderr,universal_newlines,timeout):
        assert args==['docker','image','inspect','test-image']
        assert stdout==stderr==executor.subprocess.PIPE and universal_newlines and timeout==30
        return SimpleNamespace(returncode=0,stdout='[{"Id":"sha256:test"}]',stderr='')
    monkeypatch.setattr(executor.subprocess,'run',legacy_run)
    result=executor.execute(dict(action='probe',config=dict(weight_path=str(weight.resolve()),image='test-image',kind='yolo',device='cpu')))
    assert result['image_digest']=='sha256:test'
