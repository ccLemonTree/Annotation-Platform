"""Isolated workflow selection, queue navigation and second-pass inference."""
from uuid import UUID, uuid4
import httpx
import pytest
from sqlalchemy import select

from models import Annotation, Asset
from models.project_work import ProjectWorkItem, ProjectWorkJob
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
    negatives = {'project_id':pid, 'annotation_filter':'negative', 'image_kind':'originals'}
    selection = client.get('/api/assets/selection',headers=auth_headers,params=negatives)
    assert selection.headers['X-Annotation-Input-Filter']=='1'
    assert set(selection.json()['asset_ids'])==set(ids[:4])
    assert client.get('/api/assets/selection',headers=auth_headers,params={**negatives,'image_kind':'crops'}).json()['total']==0
    assert client.get('/api/assets/'+ids[0]+'/neighbors',headers=auth_headers,params=negatives).json()['total']==4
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

    await env.db.commit()
    delete_path = '/api/batch/assets/delete'
    def delete_negatives(targets):
        return client.post(delete_path, headers=auth_headers, params={'negative_project_id':pid}, json=targets)
    for other in (first, ids[4]):
        assert delete_negatives([ids[0], other]).status_code == 409
    assert matches('negative') == set(ids[:4])
    assert delete_negatives([ids[0]]).json()['affected_count'] == 1
    assert delete_negatives(selection.json()['asset_ids']).status_code == 409
    assert delete_negatives(sorted(matches('negative'))).json()['affected_count'] == 3
    assert matches('all') == {first, *ids[4:]}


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


@pytest.mark.asyncio
async def test_reusable_sources_match_result_images_and_filters(client, auth_headers, work_env):
    env=work_env
    env.project.task_type='detection'
    env.project.label_schema={'labels':['person']}
    other=Asset(project_id=env.project.id,original_name='other.png',blob_path='other',
                source_type='upload',content_hash='other',file_size=1,width=64,height=48)
    env.db.add(other)
    await env.db.flush()
    env.db.add(Annotation(asset_id=other.id,annotation_data={'boxes':[],'negative':True},version=1,
                          is_latest=True,review_status='approved'))
    root=str(uuid4())
    def job(op, step, title, **extra):
        row=ProjectWorkJob(id=UUID(root) if step==0 else uuid4(),project_id=env.project.id,user_id=env.user.id,
            operation=op,model={'id':None,'revision':0,'config':{'api_key':'never-return-this'}},
            options=dict(workflow_id=root,workflow_name='安全帽清洗',workflow_step=step,
                         title=title,workflow_started=True,**extra))
        env.db.add(row)
        return row
    filtered=job('img_filter',0,'清晰度过滤')
    boxes=job('preannotate',1,'人头预标注')
    review=job('ai_review',2,'审核佩戴状态')
    crop=job('crop',3,'人员裁剪',labels=['person'])
    attrs=job('attributes',4,'属性分析')
    script=job('script',5,'衍生图片')
    hidden=job('crop',6,'已删除',workflow_hidden=True)
    await env.db.flush()
    def item(owner,asset,result,status='completed'):
        env.db.add(ProjectWorkItem(job_id=owner.id,asset_id=asset.id,status=status,
                                   content_hash=asset.content_hash,result=result))
    item(filtered,env.asset,{'passed':True})
    item(filtered,other,{'passed':False})
    item(boxes,env.asset,{})
    item(boxes,other,{})
    item(review,env.asset,{})
    item(review,other,{},'running')
    item(crop,env.asset,{'asset_ids':[str(other.id),str(other.id),str(env.asset.id),str(uuid4())]})
    item(attrs,env.asset,{'attribute_skipped':True})
    item(script,env.asset,{'asset_ids':[str(other.id)]})
    item(script,other,{'passed':True})
    item(hidden,env.asset,{'asset_ids':[str(other.id)]})
    await env.db.commit()
    base=f'/api/projects/{env.project.id}/work'
    from unittest.mock import patch
    with patch('services.project_work.summaries',side_effect=AssertionError('unexpected progress scan')):
        preview=client.get(base+'/workflows?lightweight=true',headers=auth_headers)
    assert preview.status_code==200 and 'never-return-this' not in preview.text
    assert preview.json()[0]['id']==root
    assert preview.json()[0]['steps']==['清晰度过滤','人头预标注','审核佩戴状态','人员裁剪','属性分析','衍生图片']
    assert client.get(base+'/workflows?lightweight=true&page=2',headers=auth_headers).json()==[]
    res=client.get(base+'/input-sources',headers=auth_headers)
    assert res.status_code==200,res.text
    assert 'never-return-this' not in res.text
    rows={x['id']:x for x in res.json()['items']}
    assert str(hidden.id) not in rows
    for source,n in [(filtered,1),(boxes,2),(review,1),(crop,2),(attrs,0),(script,1)]:
        option=rows[str(source.id)]
        assert option['workflow_id']==root and option['output_count']==n
        actual=client.get('/api/assets',headers=auth_headers,params={'project_id':str(env.project.id),'work_job_id':str(source.id)})
        assert actual.json()['total']==n
    assert rows[str(crop.id)]['target_labels']==['person']
    assert rows[str(review.id)]['disabled_reason'] and rows[str(attrs.id)]['disabled_reason']
    assert not rows[str(filtered.id)]['disabled_reason']
    for q,n in [('安全帽清洗',6),('清晰度',1),('人头预标注',1),('不存在',0)]:
        result=client.get(base+'/input-sources',headers=auth_headers,params={'q':q})
        assert len(result.json()['items'])==n
    body={'steps':[{'operation':'img_filter','img_filter_config':{'min_width':2}}],
          'source_job_id':str(filtered.id),'input_filter':{'status':'unannotated'}}
    trial=client.post(base+'/workflows/dry-run',headers=auth_headers,json=body)
    assert trial.status_code==200 and trial.json()['sample_count']==1,trial.text
    created=client.post(base+'/workflows',headers=auth_headers,json=body)
    assert created.status_code==201,created.text
    assert (await env.db.scalars(select(ProjectWorkItem.asset_id).where(
        ProjectWorkItem.job_id==UUID(created.json()['id'])))).all()==[env.asset.id]
    for blocked in (hidden,review):
        for endpoint in ('/workflows','/workflows/dry-run'):
            assert client.post(base+endpoint,headers=auth_headers,json={**body,'source_job_id':str(blocked.id)}).status_code in (404,409)


@pytest.mark.asyncio
async def test_source_paging_and_legacy_batches(client,auth_headers,work_env,monkeypatch):
    from datetime import datetime,timedelta
    from models import Project
    env=work_env
    base=f'/api/projects/{env.project.id}/work/input-sources'
    foreign=Project(tenant_id=env.project.tenant_id,project_name='其他项目',task_type='detection')
    env.db.add(foreign)
    await env.db.flush()
    root=uuid4()
    def add(n,operation,options,*,id=None,project=None,follow=False):
        job=ProjectWorkJob(id=id or uuid4(),project_id=(project or env.project).id,user_id=env.user.id,
            operation=operation,model={'config':{'labels':['person']}},options=options,follow_uploads=follow,
            created_at=datetime(2026,1,1)+timedelta(days=n))
        env.db.add(job)
        return job
    batch=add(0,'crop',{'batch_root':str(root)},id=root)
    sibling=add(1,'crop',{'batch_root':str(root)})
    add(26,'crop',{'queue_deleted':True})
    add(27,'caption',{})
    add(28,'crop',{'parent_job_id':str(uuid4())})
    outside=add(29,'crop',{},project=foreign)
    jobs=[]
    for n in range(22):
        key=uuid4()
        jobs.append(add(n+2,'filter',dict(workflow_name='同名流程',workflow_id=str(key),workflow_step=0,
            title='历史步骤' if not n else f'画面过滤 {n}'),id=key,follow=n==21))
    await env.db.flush()
    for job in [batch,sibling,*jobs]:
        env.db.add(ProjectWorkItem(job_id=job.id,asset_id=env.asset.id,content_hash='fixture',status='completed',
            result={'asset_ids':[str(env.asset.id)]} if job.operation=='crop' else {'passed':True}))
    await env.db.commit()
    def fetch(**params):
        r=client.get(base,headers=auth_headers,params=params)
        assert r.status_code==200,r.text
        return r.json()
    first=fetch(selected_id=str(batch.id))
    assert first['has_more'] and len(first['items'])==20
    assert first['items'][0]['disabled_reason']=='请先关闭自动接收新图'
    assert first['selected']['output_count']==1
    assert len({row['workflow_id'] for row in first['items']})==20
    second=fetch(page=2)
    assert not second['has_more'] and len(second['items'])==3
    assert second['items'][-1]==first['selected']
    assert fetch(q='历史步骤')['items']==[second['items'][1]]
    assert fetch(selected_id=str(outside.id))['selected'] is None
    assert not fetch(q='%')['items']
    assert client.get(base,headers=auth_headers,params={'page':0}).status_code==422
    assert client.get(base,headers=auth_headers,params={'q':'x'*151}).status_code==422
    # Opening the menu and resolving a deep link must never enumerate output images.
    from services import project_workflow
    monkeypatch.setattr(project_workflow, 'output_ids', lambda *_: pytest.fail('unexpected output scan'))
    quick=fetch(lightweight=True)
    assert quick['has_more'] and len(quick['items'])==20
    assert quick['items'][0]['disabled_reason']=='请先关闭自动接收新图'
    assert all(row['output_count'] is None for row in quick['items'])
    selected=fetch(lightweight=True,selected_id=str(batch.id))
    assert selected['selected']['id']==str(batch.id) and not selected['items']
    assert fetch(lightweight=True,selected_id=str(outside.id))['selected'] is None
