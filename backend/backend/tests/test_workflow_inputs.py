"""Isolated workflow selection, queue navigation and second-pass inference."""
from uuid import UUID
import httpx
import pytest
from sqlalchemy import select

from models import Annotation, Asset
from models.project_work import ProjectWorkItem
from services import project_work
from tests.test_project_work import work_env
from tests.test_workflow_ai_assistant import assistant


@pytest.mark.asyncio
async def test_filtered_queue_and_workflow(client, auth_headers, work_env):
    env = work_env
    env.project.task_type = 'detection'
    env.project.label_schema = {'labels':['person'], 'keypoints':['nose']}
    pid = str(env.project.id)
    ids = []
    for i, (source, state) in enumerate([('auto','pending'), ('manual','pending'), ('auto','approved'),
                                          ('auto','rejected'), ('manual','approved'), ('auto','pending')]):
        asset = Asset(project_id=env.project.id, original_name=f'{i}.jpg', blob_path='dummy',
                      content_hash=f'filter-{i}', file_size=1, source_type='upload')
        env.db.add(asset)
        await env.db.flush()
        ids.append(str(asset.id))
        boxes = [] if i<4 else [{'label':'person','x':1,'y':1,'width':4,'height':4,
            'keypoints':[] if i==4 else [{'name':'nose','visibility':2,'x':1,'y':2}]}]
        env.db.add(Annotation(asset_id=asset.id, annotation_data={'boxes':boxes,'negative':not boxes},
                              version=1,is_latest=True,review_status=state,annotation_source=source))
    await env.db.commit()
    def matches(status, **params):
        r = client.get('/api/assets', headers=auth_headers, params=dict(project_id=pid, annotation_filter=status, **params))
        assert r.status_code == 200, r.text
        return {item['id'] for item in r.json()['items']}
    first = str(env.asset.id)
    assert matches('unannotated') == {first}
    assert matches('annotated') == set(ids)
    assert matches('negative') == set(ids[:4])
    assert matches('ai_empty') == {ids[0]}
    assert matches('unannotated_or_ai_empty') == {first, ids[0]}
    assert matches('approved', label='person', keypoint_status='missing_keypoints') == {ids[4]}
    assert matches('pending', keypoint_status='with_keypoints') == {ids[5]}
    assert matches('rejected') == {ids[3]}
    queue = client.get(f'/api/assets/{first}/neighbors', headers=auth_headers,
        params={'annotation_filter':'unannotated','annotation_kind':'detection'})
    assert queue.json()['total']==1
    path = f'/api/projects/{pid}/work/workflows'
    body = dict(steps=[dict(operation='preannotate', model_id=str(env.models[0].id))],
                input_filter={'status':'unannotated'})
    assert client.post(path+'/dry-run',headers=auth_headers,json={**body,'sample_asset_ids':[ids[2]]}).status_code in (400,404)
    assert client.post(path,headers=auth_headers,json={**body,'input_filter':{'status':'oops'}}).status_code==422
    r = client.post(path,headers=auth_headers,json=body)
    assert r.status_code==201,r.text
    job = r.json()['id']
    assert client.get(path+'/'+job,headers=auth_headers).json()['input_filter']['status']=='unannotated'
    assert (await env.db.scalars(select(ProjectWorkItem.asset_id).where(ProjectWorkItem.job_id==UUID(job)))).all()==[env.asset.id]


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['hit','reviewed','claimed','empty'])
async def test_retry_only_pending_model_empty(client, auth_headers, work_env, monkeypatch, outcome):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from models.annotation import ReviewClaim
    env = work_env
    env.project.task_type='detection'
    env.project.label_schema={'labels':['person']}
    ann=Annotation(asset_id=env.asset.id, annotation_data={'boxes':[],'negative':True},
                   version=1,is_latest=True,review_status='pending',annotation_source='auto')
    env.db.add(ann)
    await env.db.commit()
    url = f'/api/projects/{env.project.id}/work/workflows'
    payload = dict(steps=[dict(operation='preannotate',model_id=str(env.models[0].id))],
                   input_filter={'status':'unannotated_or_ai_empty'})
    r=client.post(url,headers=auth_headers,json=payload)
    assert r.status_code==201,r.text
    if outcome=='claimed':
        env.db.add(ReviewClaim(asset_id=env.asset.id,user_id=env.user.id,token=uuid4(),
                               expires_at=datetime.utcnow()+timedelta(minutes=2)))
        await env.db.commit()
    calls=[]
    async def detect(*args,**kwargs):
        calls.append(True)
        if outcome=='empty':
            return {'boxes':[]}
        if outcome=='reviewed':
            async with env.sessions() as db:
                current=await db.get(Annotation,ann.id)
                current.review_status='approved'
                await db.commit()
        return {'boxes':[dict(label='person',x=1,y=2,width=4,height=5,score=.9)]}
    monkeypatch.setattr(project_work,'infer',detect)
    async with httpx.AsyncClient() as worker:
        assert await project_work.process_one(env.sessions,worker)
    assert calls==([] if outcome=='claimed' else [True])
    async with env.sessions() as db:
        latest=await db.scalar(select(Annotation).where(Annotation.asset_id==env.asset.id,Annotation.is_latest.is_(True)))
        assert latest.version==(2 if outcome=='hit' else 1)
        assert latest.review_status==('approved' if outcome=='reviewed' else 'pending')
        assert latest.annotation_data['negative']==(outcome!='hit')
    if outcome in ('hit','reviewed'):
        assert client.post(url,headers=auth_headers,json=payload).status_code==400


def test_ai_inputs(client,assistant):
    pid,model,headers,replies,requests=assistant
    replies.append({'action':'apply_workflow','reply':'已生成','workflow':{'name':'补标','steps':[
        {'operation':'preannotate','model_id':None,'labels':['person']}]}})
    r=client.post(f'/api/projects/{pid}/workflows/ai/chat',headers=headers,json={
        'mode':'generate','model_id':model,'messages':[{'role':'user','content':'换个模型只预标注未标注的裁剪图'}]})
    assert r.status_code==200,r.text
    assert r.json()['workflow']['input_filter']['status']=='unannotated'
    assert r.json()['workflow']['image_kind']=='crops'
    assert 'input_filter' in requests[0][0]['content']


@pytest.mark.asyncio
async def test_ai_switches_existing_detector_and_respects_explicit_name(client,assistant,test_db):
    from models import ModelService
    pid,model,headers,replies,_=assistant
    detectors = [ModelService(tenant_id=1,key=name,name=name,kind='detection',protocol='model_service',
        base_url='http://fixture.invalid',endpoint='/detect',model_name=name,labels=['person'],enabled=True)
        for name in ('Alpha','Beta')]
    test_db.add_all(detectors)
    await test_db.commit()
    original = {'name':'补标', 'steps':[{'node_key':'p','operation':'preannotate','model_id':str(detectors[0].id),
                 'labels':['person'],'prompt':''}], 'input_filter':{'status':'unannotated'}}
    for instruction in ('只标未标注图片，换个模型补标','使用 Beta 重新标注未标注的图片'):
        replies.append({'action':'apply_workflow','reply':'已生成','workflow':original})
        result=client.post(f'/api/projects/{pid}/workflows/ai/chat',headers=headers,json={
            'mode':'refine','model_id':model,'current_workflow':original,
            'messages':[{'role':'user','content':instruction}]})
        assert result.status_code==200,result.text
        assert result.json()['workflow']['steps'][0]['model_id']==str(detectors[1].id)


@pytest.mark.asyncio
async def test_approved_negative_never_inferred_in_trial_or_run(client, auth_headers, work_env, monkeypatch):
    from services import workflow_dry_run
    env = work_env
    env.project.task_type='detection'
    env.project.label_schema={'labels':['person']}
    ann=Annotation(asset_id=env.asset.id, annotation_data={'boxes':[],'negative':True},
                   version=1,is_latest=True,review_status='approved',annotation_source='auto')
    env.db.add(ann)
    await env.db.commit()
    calls=[]
    async def unexpected(*args,**kwargs):
        calls.append(True)
        return {'boxes':[]}
    monkeypatch.setattr(workflow_dry_run,'infer',unexpected)
    monkeypatch.setattr(project_work,'infer',unexpected)
    url=f'/api/projects/{env.project.id}/work/workflows'
    body={'steps':[{'operation':'preannotate','model_id':str(env.models[0].id)}],'input_filter':{'status':'negative'}}
    trial=client.post(url+'/dry-run',headers=auth_headers,json=body)
    assert trial.status_code==200,trial.text
    assert client.post(url,headers=auth_headers,json=body).status_code==201
    async with httpx.AsyncClient() as worker:
        assert await project_work.process_one(env.sessions,worker)
    assert not calls
    async with env.sessions() as db:
        latest=await db.scalar(select(Annotation).where(Annotation.asset_id==env.asset.id,Annotation.is_latest.is_(True)))
        assert latest.id==ann.id and latest.review_status=='approved'
