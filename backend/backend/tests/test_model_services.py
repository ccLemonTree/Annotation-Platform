import json
from io import BytesIO
import httpx
import pytest
import pytest_asyncio
from PIL import Image


@pytest_asyncio.fixture(autouse=True)
async def model_table(test_engine):
    from models.model_service import ModelService
    async with test_engine.begin() as connection:
        await connection.run_sync(lambda conn: ModelService.__table__.create(conn, checkfirst=True))


def config(**changes):
    return dict(key='detector', name='Detector', kind='detection', protocol='model_service',
                base_url='http://detector.test', endpoint='/detect/test', **changes)


def test_model_config_crud_and_validation(client, auth_headers):
    response = client.post('/api/model-services', headers=auth_headers, json=config())
    assert response.status_code == 201, response.text
    record = response.json()
    assert record['revision'] == 1
    assert client.get('/api/model-services', headers=auth_headers).json()[0]['id'] == record['id']
    assert client.post('/api/model-services', headers=auth_headers, json=config()).status_code == 409
    for values in [dict(base_url='file:///etc'), dict(endpoint='//other.test/detect'),
                   dict(endpoint='/../admin'), dict(protocol='openai_embedding'), dict(confidence=2),
                   dict(api_key_env='DB_PASSWORD')]:
        payload=config();payload.update(values)
        assert client.post('/api/model-services', headers=auth_headers, json=payload).status_code == 422
    payload=config();payload['enabled']=False
    updated=client.put('/api/model-services/'+record['id'],headers=auth_headers,json=payload)
    assert updated.status_code == 200, updated.text
    assert updated.json()['revision'] == 2
    assert client.get('/api/model-services',params={'enabled':True},headers=auth_headers).json()==[]
    assert client.delete('/api/model-services/'+record['id'],headers=auth_headers).status_code==204
    assert client.get('/api/model-services').status_code==401


def test_captcha_model_selection_requires_enabled_visual_chat(client, auth_headers):
    route = '/api/model-services/captcha-model'
    detector = client.post('/api/model-services', headers=auth_headers, json=config()).json()
    assert client.put(route, headers=auth_headers, json={'model_id': detector['id']}).status_code == 400
    data = dict(key='captcha-vision', name='OCR', kind='caption', protocol='openai_chat',
                base_url='http://vision.test/v1', endpoint='/chat/completions', model_name='vision')
    model = client.post('/api/model-services', headers=auth_headers, json=data).json()
    assert client.put(route, headers=auth_headers, json={'model_id':model['id']}).json() == {'model_id':model['id']}
    assert client.get(route, headers=auth_headers).json() == {'model_id':model['id']}
    assert client.put(route, headers=auth_headers, json={'model_id':None}).json() == {'model_id':None}


@pytest.mark.asyncio
async def test_saved_key_lifecycle_and_authenticated_requests(client, auth_headers, test_db, monkeypatch, caplog):
    from sqlalchemy import select
    from models import ModelService
    from services import model_inference
    from services.image_semantics import model_snapshot, validate_snapshots

    root = '/api/model-services'
    legacy = 'legacy-test-key'
    first, replacement = 'saved-test-key', 'replacement-test-key'
    monkeypatch.setenv('MODEL_API_KEY_TEST_LIFECYCLE', legacy)
    payload = dict(key='text', name='Text model', kind='llm', protocol='openai_chat',
                   base_url='http://model.test/v1', endpoint='/chat/completions',
                   model_name='fixture-model', api_key_env='MODEL_API_KEY_TEST_LIFECYCLE')
    sent = []
    echo_key = False

    def upstream(request):
        sent.append(request.headers.get('Authorization'))
        if echo_key:
            return httpx.Response(200, json={'reflected': sent[-1]})
        if request.url.path.endswith('/models'):
            return httpx.Response(200, json={'data': [{'id': 'fixture-model'}]})
        return httpx.Response(200, json={'choices': [{'message': {'content': 'fixture response'}}]})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(model_inference.httpx, 'AsyncClient',
                        lambda **kwargs: original_client(transport=httpx.MockTransport(upstream), **kwargs))

    def assert_public(response, expected):
        assert response.status_code in (200, 201), response.text
        data = response.json()
        assert not {'api_key', 'api_key_encrypted', 'clear_api_key'} & data.keys()
        assert data['has_api_key'] is expected
        assert all(key not in response.text for key in (first, replacement, legacy))
        return data

    invalid = client.post(root, headers=auth_headers, json={**payload, 'api_key': first + '\ninvalid'})
    assert invalid.status_code == 422 and first not in invalid.text
    record = assert_public(client.post(root, headers=auth_headers, json={**payload, 'api_key': first}), True)
    path = root + '/' + record['id']
    row = await test_db.scalar(select(ModelService).where(ModelService.key == 'text'))
    encrypted = row.api_key_encrypted
    assert encrypted and first not in encrypted
    snapshot = await model_snapshot(test_db, row.tenant_id, row.id, 'llm')
    assert first not in json.dumps(snapshot) and encrypted not in json.dumps(snapshot)
    configs = await validate_snapshots(test_db, row.tenant_id, [snapshot], lock=False)
    assert model_inference.headers(configs[record['id']]) == {'Authorization': 'Bearer ' + first}
    assert encrypted not in repr(configs)
    await test_db.commit()

    assert_public(client.put(path, headers=auth_headers, json={**payload, 'api_key': '  '}), True)
    await test_db.refresh(row)
    assert row.api_key_encrypted == encrypted
    await test_db.commit()
    assert client.post(path + '/test', headers=auth_headers).status_code == 200
    assert client.post(path + '/predict', headers=auth_headers, json={'prompt': 'hello'}).status_code == 200
    assert sent == ['Bearer ' + first] * 2

    assert_public(client.put(path, headers=auth_headers, json={**payload, 'api_key': replacement}), True)
    assert client.post(path + '/test', headers=auth_headers).status_code == 200
    assert sent[-1] == 'Bearer ' + replacement
    listing = client.get(root, headers=auth_headers)
    assert listing.json()[0]['has_api_key'] is True
    assert all(key not in listing.text for key in (first, replacement, legacy, encrypted))

    echo_key = True
    for suffix, data in (('/test', None), ('/predict', {'prompt': 'hello'})):
        reflected = client.post(path + suffix, headers=auth_headers, json=data)
        assert reflected.status_code == 502 and replacement not in reflected.text
    assert replacement not in client.get(root, headers=auth_headers).text
    echo_key = False

    assert_public(client.put(path, headers=auth_headers, json={**payload, 'api_key': first, 'clear_api_key': True}), False)
    await test_db.refresh(row)
    assert row.api_key_encrypted is None
    await test_db.commit()
    assert client.post(path + '/test', headers=auth_headers).status_code == 200
    assert client.post(path + '/predict', headers=auth_headers, json={'prompt': 'hello'}).status_code == 200
    assert sent[-2:] == ['Bearer ' + legacy] * 2
    assert all(key not in caplog.text for key in (first, replacement, legacy))


def test_model_api_key_migration_upgrade_and_downgrade():
    from pathlib import Path
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, inspect, text

    scripts = ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini')))
    migration = scripts.get_revision('062')
    assert migration.down_revision == '061'
    with create_engine('sqlite://').begin() as conn:
        conn.execute(text('CREATE TABLE model_services (api_key_env VARCHAR(100))'))
        conn.execute(text("INSERT INTO model_services VALUES ('QWEN_API_KEY')"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.module.upgrade()
            assert conn.execute(text('SELECT * FROM model_services')).one() == ('QWEN_API_KEY', None)
            migration.module.downgrade()
        assert [column['name'] for column in inspect(conn).get_columns('model_services')] == ['api_key_env']


def test_model_connection_state_is_separate_from_enabled_and_survives_refresh(client, auth_headers, monkeypatch):
    from fastapi import HTTPException
    from api import model_service_routes as routes
    record = client.post('/api/model-services', headers=auth_headers, json=config()).json()
    assert record.get('connection_check') is None
    async def offline(_):
        raise HTTPException(504, '模型服务超时，请稍后重试')
    monkeypatch.setattr(routes, 'test_connection', offline)
    assert client.post(f"/api/model-services/{record['id']}/test", headers=auth_headers).status_code == 504
    checked = client.get('/api/model-services', headers=auth_headers).json()[0]
    assert checked['enabled'] is True
    assert checked['connection_check']['status'] == 'offline'
    assert checked['connection_check']['checked_revision'] == 1
    assert checked['connection_check']['checked_at']
    async def online(_):
        return {'ok': True, 'detail': '模型ID可用'}
    monkeypatch.setattr(routes, 'test_connection', online)
    assert client.post(f"/api/model-services/{record['id']}/test", headers=auth_headers).status_code == 200
    assert client.get('/api/model-services', headers=auth_headers).json()[0]['connection_check']['status'] == 'online'
    payload = config(); payload['enabled'] = False
    changed = client.put(f"/api/model-services/{record['id']}", headers=auth_headers, json=payload)
    assert changed.status_code == 200
    assert changed.json()['connection_check'] is None


@pytest.mark.asyncio
async def test_old_model_probe_cannot_overwrite_new_configuration(client, auth_headers, monkeypatch, test_engine):
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from api import model_service_routes as routes
    from models import ModelService
    from uuid import UUID
    record = client.post('/api/model-services', headers=auth_headers, json=config()).json()
    async def changed_during_probe(_):
        async with async_sessionmaker(test_engine)() as db:
            await db.execute(update(ModelService).where(ModelService.id == UUID(record['id'])).values(revision=2))
            await db.commit()
        return {'ok': True, 'detail': '旧地址可连接'}
    monkeypatch.setattr(routes, 'test_connection', changed_during_probe)
    response = client.post(f"/api/model-services/{record['id']}/test", headers=auth_headers)
    assert response.status_code == 409, response.text
    latest = client.get('/api/model-services', headers=auth_headers).json()[0]
    assert latest['connection_check'] is None


@pytest.mark.asyncio
async def test_detection_adapter_uses_multipart_and_normalizes_boxes():
    from schemas.model_service import ModelServiceConfig
    from services.model_inference import infer
    calls=[]
    def handler(request):
        calls.append(request)
        assert request.headers['content-type'].startswith('multipart/form-data; boundary=')
        assert b'name="image"' in request.content and b'name="conf"' in request.content
        return httpx.Response(200,json={'detections':[{'class':'raw_fire','bbox':[-1,2,45,50],'score':.9}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model=ModelServiceConfig(**config(label_mapping={'raw_fire':'fire'}))
        result=await infer(model,b'image',40,30,client=client)
    assert result['boxes']==[dict(label='fire',x=0,y=2,width=40,height=28,score=.9)]
    assert result['warnings'] and len(calls)==1


@pytest.mark.asyncio
async def test_grounding_prompt_and_uncalibrated_confidence_warning():
    from schemas.model_service import ModelServiceConfig
    from services.model_inference import infer
    def handler(request):
        assert b'name="prompt"' in request.content and b'electric bicycle' in request.content
        assert b'name="conf"' not in request.content and b'name="nms"' not in request.content
        return httpx.Response(200, json={'detections':[
            {'class':'electric bicycle','bbox':[1,2,10,20],'score':.5}], 'score_type':'uncalibrated'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        values=config(confidence=.99);values['endpoint']='/detect/grounding'
        result=await infer(ModelServiceConfig(**values), b'image', 30, 30,
                           prompt='electric bicycle', client=client)
    assert len(result['boxes'])==1 and 'score' not in result['boxes'][0]
    assert result['score_type']=='uncalibrated'
    assert any('未提供' in message for message in result['warnings'])


@pytest.mark.parametrize('endpoint,score_type', [('/detect/test','uncalibrated'),('/detect/grounding',None)])
def test_unscored_results_do_not_require_or_filter_a_placeholder(endpoint,score_type):
    from schemas.model_service import ModelServiceConfig
    from services.model_inference import detection_result
    values=config(confidence=.99);values['endpoint']=endpoint
    rows=[{'class':'car','bbox':[1,2,10,20]}, {'class':'car','bbox':[2,3,11,21],'score':None}]
    result=detection_result({'detections':rows,'score_type':score_type},ModelServiceConfig(**values),30,30)
    assert len(result['boxes'])==2 and all('score' not in box for box in result['boxes'])


@pytest.mark.asyncio
async def test_embedding_and_chat_use_multimodal_messages_and_validate_results():
    from fastapi import HTTPException
    from schemas.model_service import ModelServiceConfig
    from services.model_inference import infer
    def handler(request):
        body=json.loads(request.content)
        assert body['messages'][0]['content'][1]['image_url']['url'].startswith('data:image/jpeg;base64,')
        return httpx.Response(200,json={'data':[{'embedding':[.1,.2,.3]}]})
    image=BytesIO();Image.new('RGB',(10,10)).save(image,'PNG')
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model=ModelServiceConfig(key='embed',name='Embedding',kind='embedding',protocol='openai_embedding',
            base_url='http://embed.test/v1',endpoint='/embeddings',model_name='/models/wemm_embedding_2b')
        result=await infer(model,image.getvalue(),10,10,client=client)
    assert result['embedding_dimensions']==3 and result['embedding_preview']==[.1,.2,.3]
    for vector in ([10**350], [0., 0.], [True], [1e308] * 4):
        response = httpx.Response(200, json={'data': [{'embedding': vector}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as client:
            with pytest.raises(HTTPException) as error:
                await infer(model, image.getvalue(), 10, 10, client=client)
            assert error.value.status_code == 502


@pytest.mark.asyncio
async def test_predict_is_readonly_scoped_and_rejects_stale_config(client,auth_headers,test_db,test_engine,test_asset,mock_image_data,monkeypatch):
    from sqlalchemy import select,func,update
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from models import Annotation, ModelService, Tenant
    from services.storage import get_storage
    from api import model_service_routes
    await get_storage().save_file(mock_image_data,test_asset.blob_path)
    record=client.post('/api/model-services',headers=auth_headers,json=config()).json()
    calls=[]
    async def fake_infer(*args):
        calls.append(args)
        return {'kind':'detection','boxes':[dict(label='fire',x=1,y=2,width=3,height=4,score=.8)],'warnings':[]}
    monkeypatch.setattr(model_service_routes,'infer',fake_infer)
    url='/api/model-services/'+record['id']+'/predict'
    result=client.post(url,headers=auth_headers,json={'asset_id':str(test_asset.id)})
    assert result.status_code==200,result.text
    assert result.json()['config_revision']==1 and len(calls)==1
    assert await test_db.scalar(select(func.count(Annotation.id)))==0
    assert client.post(url,headers=auth_headers,json={}).status_code==422
    assert client.post(url,headers=auth_headers,json={'asset_id':str(test_asset.id),'image_id':str(test_asset.id)}).status_code==422
    test_db.add(Tenant(id=99,tenant_name='foreign'));await test_db.flush()
    foreign=ModelService(tenant_id=99,**{**config(),'key':'foreign'})
    test_db.add(foreign);await test_db.commit()
    assert client.post('/api/model-services/'+str(foreign.id)+'/predict',headers=auth_headers,json={'asset_id':str(test_asset.id)}).status_code==404
    async def stale_infer(*args):
        async with async_sessionmaker(test_engine)() as db:
            await db.execute(update(ModelService).where(ModelService.key=='detector',ModelService.tenant_id==1).values(revision=2))
            await db.commit()
        return await fake_infer(*args)
    monkeypatch.setattr(model_service_routes,'infer',stale_infer)
    assert client.post(url,headers=auth_headers,json={'asset_id':str(test_asset.id)}).status_code==409
    payload=config();payload['enabled']=False
    client.put('/api/model-services/'+record['id'],headers=auth_headers,json=payload)
    assert client.post(url,headers=auth_headers,json={'asset_id':str(test_asset.id)}).status_code==400


@pytest.mark.asyncio
async def test_normal_user_cannot_access_model_config(client,auth_headers,test_db,test_user):
    from services.auth import create_access_token
    test_user.role='annotator';await test_db.commit()
    token=create_access_token({'user_id':test_user.id,'tenant_id':test_user.tenant_id,'username':test_user.username})
    headers={'Authorization':'Bearer '+token}
    assert client.get('/api/model-services',headers=headers).status_code==403
    assert client.post('/api/model-services',headers=headers,json=config()).status_code==403
    assert client.post('/api/model-services/defaults',headers=headers).status_code==403


@pytest.mark.asyncio
async def test_invalid_model_responses_and_timeout_do_not_leak_upstream_details():
    from fastapi import HTTPException
    from schemas.model_service import ModelServiceConfig
    from services.model_inference import infer
    model=ModelServiceConfig(**config())
    for data in [{'detections':[{'class':'fire','bbox':[1,1,0,2],'score':.8}]},
                 {'detections':[{'class':'fire','bbox':[1,1,2,10**350],'score':.8}]},
                 {'detections':[{'class':'fire','bbox':[1,1,2,2],'score':10**350}]},
                 {'detections':[{'class':'fire','bbox':[1,1,2,2],'score':'secret'}]}, {'unexpected':'secret'}]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,json=data))) as client:
            with pytest.raises(HTTPException) as error:await infer(model,b'image',10,10,client=client)
            assert error.value.status_code==502 and 'secret' not in error.value.detail
    def timeout(request):raise httpx.ReadTimeout('secret',request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
        with pytest.raises(HTTPException) as error:await infer(model,b'image',10,10,client=client)
        assert error.value.status_code==504 and 'secret' not in error.value.detail


def test_known_defaults_are_idempotent_and_do_not_overwrite_edits(client,auth_headers):
    response=client.post('/api/model-services/defaults',headers=auth_headers)
    assert response.status_code==200,response.text
    records=response.json();assert len(records)==9
    assert next(row for row in records if row['key']=='rfdetr_fire_sahi')['enabled'] is False
    qwen=next(row for row in records if row['key']=='qwen')
    payload={key:value for key,value in qwen.items() if key not in ('id','revision','connection_check','has_api_key')};payload['name']='My Qwen'
    assert client.put('/api/model-services/'+qwen['id'],headers=auth_headers,json=payload).status_code==200
    again=client.post('/api/model-services/defaults',headers=auth_headers).json()
    assert len(again)==9 and next(row for row in again if row['key']=='qwen')['name']=='My Qwen'


def test_unregistered_training_contract_accepts_project_uuid():
    from uuid import uuid4
    from api.training_routes import CreateTrainingRequest
    project_id=uuid4()
    request=CreateTrainingRequest(project_id=str(project_id),task_name='test',model_type='yolo',config_yaml='{}',dataset_version='v1')
    assert request.project_id==project_id
