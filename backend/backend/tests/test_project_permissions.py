from uuid import uuid4
from io import BytesIO
import pytest
from sqlalchemy import select
from models import User, Tenant, Project, Asset, Annotation, LibraryImage
from services.auth import create_access_token


@pytest.fixture
async def permissions(client, test_db, test_project, test_asset, auth_headers, test_engine, mock_image_data):
    from models import Base, ModelService, WorkActivityInterval
    from models.project_work import ProjectWorkJob, ProjectWorkItem, MatchQuery
    async with test_engine.begin() as conn:
        await conn.run_sync(lambda sync:Base.metadata.create_all(sync,tables=[ModelService.__table__,
            ProjectWorkJob.__table__,ProjectWorkItem.__table__,MatchQuery.__table__,WorkActivityInterval.__table__]))
    test_db.add(Tenant(id=2, tenant_name='foreign'))
    await test_db.flush()
    users=[User(id=id,tenant_id=tenant,username=f'member{id}',email=f'm{id}@example.test',
        password_hash='unused',role=role,is_active=active) for id,tenant,role,active in
        [(2,1,'user',True),(3,1,'annotator',True),(4,2,'user',True),(5,1,'user',False)]]
    hidden=Project(tenant_id=1,project_name='unassigned',task_type='detection')
    foreign=Project(tenant_id=2,project_name='foreign',task_type='detection')
    test_db.add_all([*users,hidden,foreign]);await test_db.flush()
    image=LibraryImage(tenant_id=1,original_name='hidden.jpg',blob_path='hidden.jpg',content_hash='hidden',
        file_size=1,source_type='upload',width=64,height=48)
    test_db.add(image);await test_db.flush()
    hidden_asset=Asset(project_id=hidden.id,image_id=image.id,original_name='hidden.jpg',blob_path='hidden.jpg',
        content_hash='hidden',file_size=1,source_type='upload',width=64,height=48,format='JPEG')
    test_db.add(hidden_asset);await test_db.flush()
    data={'boxes':[dict(x=1,y=1,width=4,height=4,label='person')]}
    annotations=[Annotation(asset_id=asset.id,annotation_data=data,version=1,is_latest=True,review_status='pending')
        for asset in [test_asset,hidden_asset]]
    test_db.add_all(annotations);await test_db.commit()
    from services.storage import get_storage
    for asset in (test_asset,hidden_asset):
        await get_storage().save_file(BytesIO(mock_image_data.getvalue()),asset.blob_path)
    return dict(admin=auth_headers,user={'Authorization':'Bearer '+create_access_token({'user_id':2})},
        peer={'Authorization':'Bearer '+create_access_token({'user_id':3})},project=test_project,
        asset=test_asset,hidden=hidden,hidden_asset=hidden_asset,foreign=foreign,annotations=annotations)


def assignments(client,p,ids):
    return client.put(f"/api/projects/{p['project'].id}/assignments",headers=p['admin'],json={'user_ids':ids})


@pytest.mark.parametrize('operation,field',[('preannotate_keypoints','annotation_id'),('preannotate','source_annotation_id')])
async def test_member_reviews_completed_outputs_during_preannotation(client,permissions,test_db,operation,field):
    from models.project_work import ProjectWorkJob, ProjectWorkItem
    p=permissions
    project=p['project']
    assert assignments(client,p,[3]).status_code==200
    reviewer=p['peer']
    job=ProjectWorkJob(project_id=project.id,user_id=1,operation=operation,model={'private':'hidden'},
        options={'workflow_id':str(uuid4()),'workflow_name':'烟雾根部','workflow_streaming':True,'prompt':'private'})
    test_db.add(job)
    await test_db.flush()
    current=p['annotations'][0]
    current.annotation_source='auto'
    test_db.add(ProjectWorkItem(job_id=job.id,asset_id=current.asset_id,status='completed',
        content_hash='sample',result={field:str(current.id)}))
    for status in ('running','completed','pending'):
        asset=Asset(project_id=project.id,original_name=status+'.jpg',blob_path=status+'.jpg',content_hash=status,
            file_size=10,source_type='upload',width=64,height=48,format='JPEG')
        test_db.add(asset)
        await test_db.flush()
        test_db.add(Annotation(asset_id=asset.id,annotation_data=current.annotation_data,version=1,is_latest=True,review_status='pending'))
        test_db.add(ProjectWorkItem(job_id=job.id,asset_id=asset.id,status=status,content_hash=status,result={field:str(uuid4())}))
    await test_db.commit()
    url=f'/api/projects/{project.id}/preannotation-batches'
    assert client.get(url,headers=p['user']).status_code==404
    response=client.get(url,headers=reviewer)
    assert response.status_code==200 and len(response.json())==1
    batch=response.json()[0]
    assert set(batch)=={'id','name','operation','created_at'} and batch['id']==str(job.id)
    assert batch['created_at'].endswith(('Z','+00:00'))
    query={'work_job_id':str(job.id),'review_status':'pending'}
    params={**query,'scope':'annotation','project_id':str(project.id)}
    assert client.get('/api/annotations',params=params,headers=p['user']).status_code==404
    rows=client.get('/api/annotations',params=params,headers=reviewer).json()
    assert rows['total']==1 and rows['items'][0]['id']==str(current.id)
    assert client.get('/api/assets',params=params,headers=reviewer).json()['total']==1
    nav=f'/api/assets/{current.asset_id}/neighbors'
    assert client.get(nav,params=query,headers=reviewer).json()['total']==1
    claim_url='/api/annotations/review-claims/'
    scope={'project_id':str(project.id),'work_job_id':str(job.id)}
    assert client.get(claim_url+'progress',params=scope,headers=reviewer).json()['remaining']==1
    fast=client.get(nav,params={**query,'quick':True},headers=reviewer).json()
    assert fast['matched'] and not fast['next_id'] and not fast['previous_id']
    management=f'/api/projects/{project.id}/annotation-queue'
    for action in ('list','preview','apply'):
        assert client.post(management+'/'+action,headers=reviewer,json={}).status_code==403
    assert client.post(claim_url+'acquire',headers=reviewer,json={**scope,'device_name':'missing-device'}).json()['asset_id'] is None
    claim=client.post(claim_url+'acquire',headers=reviewer,json={**scope,'preview':True}).json()
    assert claim['verified_job_id']==str(job.id) and claim['history'][0]['id']==str(current.id)
    assert claim['asset_id']==str(current.asset_id)
    assert client.post(claim_url+'acquire',headers=p['admin'],json=scope).json()['asset_id'] is None
    assert client.post(claim_url+'release',headers=reviewer,json=claim).status_code==200
    review=client.post(f'/api/annotations/{current.id}/review',headers=reviewer,json={'approved':True,'kind':'detection'})
    assert review.status_code==200,review.text
    assert client.get(nav,params=query,headers=reviewer).json()['total']==0
    assert client.get('/api/annotations',params=params,headers=reviewer).json()['total']==0
    duplicate=client.post(f'/api/annotations/{current.id}/review',headers=reviewer,
        json={'approved':False,'kind':'detection','pending_only':True})
    assert duplicate.status_code==409
    item=await test_db.scalar(select(ProjectWorkItem).where(ProjectWorkItem.job_id==job.id,ProjectWorkItem.status=='running'))
    written=await test_db.scalar(select(Annotation).where(Annotation.asset_id==item.asset_id))
    item.status='completed'
    item.result={field:str(written.id)}
    await test_db.commit()
    rows=client.get('/api/annotations',params=params,headers=reviewer).json()
    assert rows['total']==1 and rows['items'][0]['id']==str(written.id)
    updated=client.get(nav,params=query,headers=reviewer).json()
    assert updated['matched'] is False and updated['total']==1
    assert str(item.asset_id) in (updated['previous_id'],updated['next_id'])
    assert assignments(client,p,[]).status_code==200
    assert client.get(url,headers=reviewer).status_code==404


@pytest.mark.asyncio
async def test_project_search_filters_visible_names_before_pagination(client, permissions, test_db):
    p = permissions
    assert assignments(client, p, [2]).status_code == 200
    p['project'].project_name = 'Road_车辆检测'
    p['hidden'].project_name = 'Road_人员检测'
    p['foreign'].project_name = 'Road_外部项目'
    test_db.add_all([
        Project(tenant_id=1, project_name='RoadX车辆识别', task_type='detection'),
        Project(tenant_id=1, project_name='日常审核', task_type='detection'),
    ])
    await test_db.commit()

    def search(headers, keyword, **filters):
        response = client.get('/api/projects', headers=headers, params={'q': keyword, **filters})
        assert response.status_code == 200
        body = response.json()
        return body['total'], [project['project_name'] for project in body['items']]

    assert search(p['admin'], '  ROAD_  ', page_size=1)[0] == 2
    assert len(search(p['admin'], 'road_', page=2, page_size=1)[1]) == 1
    assert search(p['user'], '车辆') == (1, ['Road_车辆检测'])
    assert search(p['user'], '人员') == (0, [])
    assert search(p['admin'], 'ROAD_', task_type='caption') == (0, [])
    assert search(p['admin'], '   ')[0] == 4


def test_assignments_validate_atomically_and_empty_means_admin_only(client,permissions):
    p=permissions;url=f"/api/projects/{p['project'].id}/assignments"
    assert client.get(url,headers=p['admin']).json()=={'user_ids':[]}
    response=assignments(client,p,[3,2,2]);assert response.status_code==200,response.text
    assert response.json()=={'user_ids':[2,3]}
    for ids in ([4],[5],[1],[999]):
        assert assignments(client,p,ids).status_code==400
        assert client.get(url,headers=p['admin']).json()=={'user_ids':[2,3]}
    assert client.put(url,headers=p['admin'],json={'user_ids':['2']}).status_code==422
    assert client.get(url,headers=p['user']).status_code==403
    assert client.put(url,headers=p['user'],json={'user_ids':[2]}).status_code==403
    assert client.put(f"/api/projects/{p['foreign'].id}/assignments",headers=p['admin'],json={'user_ids':[2]}).status_code==404
    assert assignments(client,p,[]).status_code==200
    assert client.get('/api/projects',headers=p['user']).json()['total']==0
    assert client.get(f"/api/projects/{p['project'].id}",headers=p['admin']).status_code==200


@pytest.mark.parametrize('method,path',[
    ('POST','/api/projects'),('PUT','/api/projects/{project}'),('DELETE','/api/projects/{project}'),
    ('POST','/api/assets/upload'),('POST','/api/assets/batch-upload'),('DELETE','/api/assets/{asset}'),
    ('POST','/api/batch/assets/delete'),('POST','/api/assets/selection/delete'),('POST','/api/batch/assets/update-status'),
    ('GET','/api/model-repository'),('GET','/api/model-repository/{random}/download'),
    ('GET','/api/stats/dashboard'),('GET','/api/analytics'),('GET','/api/users'),
    ('POST','/api/automation/jobs'),('GET','/api/automation/jobs'),('GET','/api/automation/review-queue'),
    ('POST','/api/projects/{project}/work/jobs'),('GET','/api/projects/{project}/work/jobs'),
    ('POST','/api/projects/{project}/matches/review-jobs'),('POST','/api/image-semantics/jobs'),
    ('GET','/api/image-semantics/jobs'),('POST','/api/image-semantics/search'),
    ('POST','/api/images/batch-upload'),('DELETE','/api/annotations/{annotation}'),
    ('POST','/api/batch/annotations/delete'),('GET','/api/model-previews/config'),
    ('GET','/api/model-services'),('POST','/api/model-services/{random}/predict-keypoints'),
])
def test_ordinary_user_management_api_default_deny(client,permissions,method,path):
    p=permissions
    path=path.format(project=p['project'].id,asset=p['asset'].id,random=uuid4(),annotation=p['annotations'][0].id)
    assert client.request(method,path,headers=p['user'],json={}).status_code==403


def test_member_reads_saves_reviews_and_revocation_is_immediate(client,permissions):
    p=permissions;assert assignments(client,p,[2,3]).status_code==200
    project=str(p['project'].id);asset=str(p['asset'].id);ann=str(p['annotations'][0].id)
    assert [row['id'] for row in client.get('/api/projects',headers=p['user']).json()['items']]==[project]
    for suffix in ('', '/stats?scope=annotation'):
        assert client.get('/api/projects/'+project+suffix,headers=p['user']).status_code==200
    for suffix in ('','/neighbors','/content'):
        status=client.get('/api/assets/'+asset+suffix,headers=p['user']).status_code
        assert status==200
    for query in ('', '?project_id='+project,'?asset_id='+asset):
        rows=client.get('/api/annotations'+query,headers=p['user']).json()
        assert rows['total']==1 and rows['items'][0]['id']==ann
    saved=client.put('/api/annotations/'+ann,headers=p['user'],json={
        'base_version':1,'annotation_data':{'boxes':[dict(x=2,y=2,width=4,height=4,label='person')]}})
    assert saved.status_code==200,saved.text
    path='/api/annotations/'+saved.json()['id']
    assert client.post(path+'/review',headers=p['peer'],json={'approved':True}).status_code==200
    assert assignments(client,p,[]).status_code==200
    for url in ('/api/projects/'+project,'/api/assets/'+asset,'/api/assets/'+asset+'/content',path,
                f'/api/assets?project_id={project}',f'/api/assets/selection?project_id={project}'):
        assert client.get(url,headers=p['user']).status_code==404,url
    assert client.post(path+'/review',headers=p['user'],json={'approved':False}).status_code==404
    assert client.post('/api/annotations',headers=p['user'],json={
        'asset_id':asset,'base_version':2,'annotation_data':{'boxes':[]}}).status_code==404


@pytest.mark.asyncio
async def test_unassigned_objects_and_mixed_batch_cannot_be_accessed(client,permissions,test_db):
    p=permissions;assert assignments(client,p,[2]).status_code==200
    ann=p['annotations'][1]
    for url in (f"/api/projects/{p['hidden'].id}",f"/api/assets/{p['hidden_asset'].id}/content",
                f'/api/annotations/{ann.id}',f"/api/projects/{p['hidden'].id}/matches",
                f"/api/projects/{p['hidden'].id}/matches/smart-search/platforms"):
        assert client.get(url,headers=p['user']).status_code==404,url
    for action in ('approve','reject'):
        response=client.post('/api/batch/annotations/'+action,headers=p['user'],json=[str(a.id) for a in p['annotations']])
        assert response.status_code==404,response.text
        await test_db.refresh(p['annotations'][0]);assert p['annotations'][0].review_status=='pending'
        await test_db.commit()
    assert client.post('/api/batch/annotations/approve',headers=p['user'],json=[str(p['annotations'][0].id)]).status_code==200
    assert client.get('/api/images',headers=p['user']).json()['total']==0
    assert client.get(f"/api/images/{p['hidden_asset'].image_id}/content",headers=p['user']).status_code==404
    assert client.get(f"/api/images/{p['hidden_asset'].image_id}/content",headers=p['admin']).status_code==200
    assert client.get('/api/images',headers=p['user'],params={'source_project_id':str(p['hidden'].id)}).status_code==404


@pytest.mark.parametrize('approved',[True,False])
@pytest.mark.parametrize('batch',[True,False])
def test_assigned_member_can_review_negative(client,permissions,approved,batch):
    p=permissions;assert assignments(client,p,[2]).status_code==200
    result=client.put('/api/annotations/'+str(p['annotations'][0].id),headers=p['user'],json={
        'base_version':1,'annotation_data':{'boxes':[]}})
    assert result.status_code==200
    annotation_id=result.json()['id']
    path='/api/annotations/'+annotation_id
    url='/api/batch/annotations/'+('approve' if approved else 'reject') if batch else path+'/review'
    payload=[annotation_id] if batch else {'approved':approved,'kind':'detection'}
    assert client.post(url,headers=p['peer'],json=payload).status_code==404
    assert client.post(url,headers=p['user'],json=payload).status_code==200
    saved=client.get(path,headers=p['user']).json()
    assert saved['review_status']==('approved' if approved else 'rejected')
    assert saved['reviewer_id']==2


@pytest.mark.asyncio
async def test_ai_cannot_approve_negative_even_for_admin(permissions,test_db):
    from fastapi import HTTPException
    from services.annotations import review
    annotation=permissions['annotations'][0]
    annotation.annotation_data={'boxes':[],'negative':True}
    with pytest.raises(HTTPException) as error:
        await review(test_db,annotation,permissions['asset'],True,None,1,source='ai',kind='detection')
    assert error.value.status_code==403
    assert annotation.review_status=='pending'


def test_migration_can_deploy_without_unrelated_device_or_model_changes():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    script=ScriptDirectory.from_config(Config('alembic.ini'))
    assert len(script.get_heads())==1
    assert script.get_revision('036').down_revision=='035'
    assert script.get_revision('034').down_revision=='031'
    assert {revision.revision for revision in script.walk_revisions('031','034')}=={'034','031'}
    assert set(script.get_revision('035').down_revision)=={'033','034'}


@pytest.mark.asyncio
async def test_project_models_and_vector_judgment_are_scoped(client,permissions,test_db):
    from models import ModelService
    from models.project_work import ProjectWorkJob, ProjectWorkItem, MatchQuery
    p=permissions;assert assignments(client,p,[2,3]).status_code==200
    p['project'].task_type='vector'
    model=ModelService(tenant_id=1,key='embedding',name='Index model',kind='embedding',protocol='openai_embedding',
        base_url='http://private-model.test',endpoint='/embeddings',enabled=True,revision=2)
    stale=ModelService(tenant_id=1,key='stale',name='Changed model',kind='embedding',protocol='openai_embedding',
        base_url='http://private-model.test',endpoint='/embeddings',enabled=True,revision=2)
    test_db.add_all([model,stale]);await test_db.flush()
    for row in (model,stale):
        job=ProjectWorkJob(project_id=p['project'].id,user_id=1,operation='index',options={},
            model={'id':str(row.id),'revision':2 if row is model else 1})
        test_db.add(job);await test_db.flush()
        test_db.add(ProjectWorkItem(job_id=job.id,asset_id=p['asset'].id,content_hash='sample',status='completed'))
    query=MatchQuery(project_id=p['project'].id,query={'text':'query'},space={},hits=[{
        'asset_id':str(p['asset'].id),'content_hash':'sample','judgment':'unknown'}])
    test_db.add(query);await test_db.commit()
    base=f"/api/projects/{p['project'].id}"
    response=client.get(base+'/annotation-models',headers=p['user'])
    assert response.status_code==200,response.text
    assert response.json()==[dict(id=str(model.id),name=model.name,revision=2,kind='embedding',enabled=True,connection_check=None)]
    assert 'private-model' not in response.text
    assert client.get(f"/api/projects/{p['hidden'].id}/annotation-models",headers=p['user']).status_code==404
    match=base+'/matches/'+str(query.id)
    response=client.put(match,headers=p['user'],json={'asset_id':str(p['asset'].id),'judgment':'correct','base_version':1})
    assert response.status_code==200,response.text
    assert client.post(match+'/review',headers=p['peer'],json={
        'asset_id':str(p['asset'].id),'approved':True,'base_version':2}).status_code==200
    assert assignments(client,p,[]).status_code==200
    assert client.get(base+'/matches',headers=p['user']).status_code==404
    assert client.put(match,headers=p['user'],json={
        'asset_id':str(p['asset'].id),'judgment':'incorrect','base_version':3}).status_code==404


@pytest.mark.asyncio
async def test_revoke_during_vector_search_prevents_saving_results(client,permissions,test_db,monkeypatch):
    from models import ModelService
    from models.project_work import ProjectWorkJob,ProjectWorkItem,MatchQuery
    from services import project_work
    from services.milvus import space_key
    from services.image_semantics import model_snapshot
    p=permissions;assert assignments(client,p,[2]).status_code==200
    p['project'].task_type='vector'
    model=ModelService(tenant_id=1,key='embedding',name='Index',kind='embedding',protocol='openai_embedding',
        base_url='http://private-model.test',endpoint='/embeddings',model_name='embedding',enabled=True,revision=1)
    test_db.add(model);await test_db.commit()
    snapshot=await model_snapshot(test_db,1,model.id,'embedding')
    job=ProjectWorkJob(project_id=p['project'].id,user_id=1,operation='index',options={},model=snapshot)
    test_db.add(job);await test_db.flush()
    test_db.add(ProjectWorkItem(job_id=job.id,asset_id=p['asset'].id,content_hash='sample',status='completed',
        result={'space':space_key(snapshot),'vector_id':'vector-1'}))
    await test_db.commit()
    async def embedding(*args,**kwargs):
        import asyncio
        assert (await asyncio.to_thread(assignments,client,p,[])).status_code==200
        return [1.0]*2048
    async def search(*args,**kwargs):return []
    monkeypatch.setattr(project_work,'embedding',embedding)
    monkeypatch.setattr(project_work.Milvus,'search',search)
    result=client.post(f"/api/projects/{p['project'].id}/matches/search",headers=p['user'],json={
        'model_id':str(model.id),'text':'query'})
    assert result.status_code==404,result.text
    assert not (await test_db.scalars(select(MatchQuery))).all()


@pytest.mark.asyncio
async def test_member_image_query_only_uses_direct_project_references(client,permissions,test_db):
    p=permissions;assert assignments(client,p,[2]).status_code==200
    image_id=p['hidden_asset'].image_id
    p['annotations'][1].review_status='approved'
    p['asset'].device_info={'parent_image_id':str(image_id)}
    await test_db.commit()
    assert client.get('/api/images',headers=p['user']).json()['total']==0
    assert client.get(f'/api/images/{image_id}/content',headers=p['user']).status_code==404
    p['asset'].image_id=image_id
    await test_db.commit()
    assert [row['id'] for row in client.get('/api/images',headers=p['user']).json()['items']]==[str(image_id)]
    assert client.get(f'/api/images/{image_id}/content',headers=p['user']).status_code==200
    assert assignments(client,p,[]).status_code==200
    assert client.get(f'/api/images/{image_id}/content',headers=p['user']).status_code==404


@pytest.mark.asyncio
async def test_member_create_activity_scope_and_membership_foreign_keys(client,permissions,test_db):
    from datetime import datetime,timedelta,timezone
    from models import ProjectMember
    p=permissions;assert assignments(client,p,[2]).status_code==200
    asset=Asset(project_id=p['project'].id,original_name='new.jpg',blob_path='new.jpg',content_hash='new',
        file_size=1,source_type='upload',width=64,height=48)
    test_db.add(asset);await test_db.commit()
    result=client.post('/api/annotations',headers=p['user'],json={
        'asset_id':str(asset.id),'base_version':0,'annotation_data':{'boxes':[dict(x=1,y=1,width=2,height=2,label='person')]}})
    assert result.status_code==201,result.text
    now=datetime.now(timezone.utc)
    data=dict(project_id=str(p['project'].id),asset_id=str(asset.id),session_id=str(uuid4()),sequence=1,
        activity='annotation',started_at=(now-timedelta(seconds=5)).isoformat(),ended_at=now.isoformat())
    assert client.post('/api/analytics/activity',headers=p['user'],json=data).status_code==200
    data.update(project_id=str(p['hidden'].id),asset_id=str(p['hidden_asset'].id),sequence=2)
    assert client.post('/api/analytics/activity',headers=p['user'],json=data).status_code==404
    data.update(project_id=str(p['project'].id))
    assert client.post('/api/analytics/activity',headers=p['user'],json=data).status_code==404
    peer=await test_db.get(User,3)
    test_db.add(ProjectMember(project_id=p['hidden'].id,user_id=3));await test_db.commit()
    await test_db.delete(peer);await test_db.commit()
    assert (await test_db.scalars(select(ProjectMember).where(ProjectMember.user_id==3))).all()==[]
    await test_db.delete(p['project']);await test_db.commit()
    assert (await test_db.scalars(select(ProjectMember).where(ProjectMember.project_id==p['project'].id))).all()==[]


@pytest.mark.asyncio
@pytest.mark.parametrize('operation',['save','review'])
async def test_shared_write_rechecks_membership_after_asset_lookup(client,permissions,test_db,operation):
    from fastapi import HTTPException
    from services.annotations import save_annotation,review
    p=permissions;assert assignments(client,p,[2]).status_code==200
    assert assignments(client,p,[]).status_code==200
    test_db.info['current_user']={'id':2,'tenant_id':1,'role':'user'}
    with pytest.raises(HTTPException) as error:
        if operation=='save':
            await save_annotation(test_db,p['asset'],p['annotations'][0].annotation_data,1,2)
        else:
            await review(test_db,p['annotations'][0],p['asset'],True,None,2)
    assert error.value.status_code==404


async def test_review_claims_separate_reviewers_and_protect_decisions(client,permissions,test_db):
    p=permissions
    assert assignments(client,p,[2,3]).status_code==200
    url='/api/annotations/review-claims'
    project=str(p['project'].id)
    ann=p['annotations'][0]
    path=f'/api/annotations/{ann.id}'
    claim=dict(project_id=project,preferred_id=str(ann.asset_id))
    def post(actor,action,data):
        return client.post(f'{url}/{action}',headers=p[actor],json=data)
    def stats():
        return client.get(url+'/progress',params={'project_id':project},headers=p['user']).json()
    asset=Asset(project_id=p['project'].id,original_name='negative.jpg',blob_path='negative.jpg',
        content_hash='negative',file_size=10,source_type='upload',width=64,height=48,format='JPEG')
    test_db.add(asset)
    await test_db.flush()
    negative=Annotation(asset_id=asset.id,annotation_data={'boxes':[],'negative':True},version=1,is_latest=True,review_status='pending')
    test_db.add(negative)
    await test_db.commit()
    a=post('user','acquire',claim)
    assert a.status_code==200,a.text
    a=a.json()
    assert a['asset_id']==str(ann.asset_id)
    assert post('peer','acquire',{**claim,'q':'sample'}).json()['asset_id'] is None
    b=post('peer','acquire',claim).json()
    assert b['asset_id']==str(asset.id)
    assert stats()['remaining']==2 and stats()['claimed']==2
    assert post('user','renew',a).status_code==200
    assert post('peer','renew',a).status_code==409
    post('peer','release',a)
    assert client.post(path+'/review',headers=p['peer'],json={'approved':True}).status_code==409
    assert client.put(path,headers=p['peer'],json={'annotation_data':ann.annotation_data,'base_version':1}).status_code==409
    assert client.post('/api/batch/annotations/approve',headers=p['peer'],json=[str(ann.id)]).status_code==409
    assert client.post(path+'/review',headers=p['user'],json={'approved':True,'claim_token':a['token']}).status_code==200
    assert client.post(path+'/review',headers=p['peer'],json={'approved':False}).status_code==409
    assert client.post('/api/batch/annotations/reject',headers=p['peer'],json=[str(ann.id)]).status_code==409
    assert client.put(path,headers=p['peer'],json={'annotation_data':ann.annotation_data,'base_version':1,'expected_status':'pending'}).status_code==409
    assert post('peer','release',b).status_code==200
    assert post('peer','renew',b).status_code==409
    another=post('user','acquire',claim).json()
    assert another['asset_id']==str(asset.id)
    assert client.post(f'/api/annotations/{negative.id}/review',headers=p['user'],
        json={'approved':False,'claim_token':another['token']}).status_code==200
    assert stats()['remaining']==0 and stats()['claimed']==0
    assert stats()['reviewers']==[{'username':'member2','count':2}]
    assert post('user','acquire',claim).json()['asset_id'] is None


async def test_stale_normal_review_is_rejected(client,permissions):
    p=permissions
    assert assignments(client,p,[2,3]).status_code==200
    path=f"/api/annotations/{p['annotations'][0].id}/review"
    assert client.post(path,headers=p['user'],json={'approved':True}).status_code==200
    assert client.post(path,headers=p['peer'],json={'approved':False}).status_code==409


async def test_review_expiry_stale_tab_and_assignment_revocation(client,permissions,test_db):
    from datetime import datetime,timedelta
    from models.annotation import ReviewClaim
    p=permissions
    url='/api/annotations/review-claims/'
    project_id=str(p['project'].id)
    scope={'project_id':project_id}
    acquire=lambda actor:client.post(url+'acquire',headers=p[actor],json=scope)
    assert acquire('user').status_code==404
    assert client.get(url+'progress',headers=p['peer'],params=scope).status_code==404
    assert assignments(client,p,[2,3]).status_code==200
    old=acquire('user').json()
    assert client.post(url+'acquire',headers=p['peer'],json={**scope,'work_job_id':str(uuid4())}).status_code==404
    lease=await test_db.get(ReviewClaim,p['asset'].id)
    lease.expires_at=datetime.utcnow()-timedelta(seconds=1)
    await test_db.commit()
    assert client.post(url+'renew',headers=p['user'],json=old).status_code==409
    other=acquire('peer').json()
    assert other['asset_id']==old['asset_id'] and other['token']!=old['token']
    assert client.post(url+'release',headers=p['user'],json=old).status_code==200
    assert acquire('user').json()['asset_id'] is None
    assert client.post(f"/api/annotations/{p['annotations'][0].id}/review",headers=p['user'],
        json={'approved':True,'claim_token':old['token']}).status_code==409
    assert assignments(client,p,[2]).status_code==200
    assert client.post(url+'renew',headers=p['peer'],json=other).status_code==404
    assert client.post(url+'release',headers=p['peer'],json=other).status_code==200
    assert acquire('user').json()['asset_id']==str(p['asset'].id)


async def test_claim_keeps_annotation_filter(client, permissions):
    p = permissions
    assert assignments(client, p, [2]).status_code == 200
    url = '/api/annotations/review-claims/acquire'
    queue = {'project_id': str(p['project'].id), 'preferred_id': str(p['asset'].id), 'preview': True}
    def acquire(value):
        return client.post(url, headers=p['user'], json={**queue, 'annotation_filter': value})
    assert acquire('negative').json() == {'asset_id': None}
    assert acquire('unknown').status_code == 422
    assert acquire('annotated').json()['asset_id'] == queue['preferred_id']


async def test_review_and_next_respects_scope_and_returns_fresh_history(client, permissions, test_db):
    p=permissions
    assert assignments(client,p,[2,3]).status_code==200
    project=str(p['project'].id)
    first=p['annotations'][0]
    headers=p['user']
    for label in ('person','other'):
        asset=Asset(project_id=p['project'].id,original_name=label+'.jpg',blob_path='b',content_hash=label,
                    file_size=1,source_type='upload',width=64,height=48)
        test_db.add(asset)
        await test_db.flush()
        test_db.add(Annotation(asset_id=asset.id,annotation_data={'boxes':[{'label':label}]},version=1,
                               annotation_source='auto',is_latest=True,review_status='pending'))
        if label=='person':
            expected=str(asset.id)
    await test_db.commit()
    url='/api/annotations/review-claims/acquire'
    scope={'project_id':project,'label':'person','image_kind':'originals'}
    acquired=client.post(url,headers=headers,json={**scope,'preferred_id':str(first.asset_id),'preview':True}).json()
    assert acquired['history'][0]['asset_id']==str(first.asset_id)
    token=acquired['token']
    path=f'/api/annotations/{first.id}/review'
    body={'approved':True,'claim_token':token,'kind':'detection','pending_only':True,'next_queue':scope}
    assert client.post(path,headers=headers,json={**body,'next_queue':{'project_id':str(p['hidden'].id)}}).status_code==400
    response=client.post(path,headers=headers,json=body)
    assert response.status_code==200,response.text
    result=response.json()
    assert result['review_status']=='approved'
    nxt=result['next_claim']
    assert nxt['asset_id']==expected and nxt['history'][0]['asset_id']==expected
    assert nxt['history'][0]['is_latest']
    assert client.post(url,headers=p['peer'],json=scope).json()=={'asset_id':None}
    repeat=client.post(path,headers=headers,json=body)
    assert repeat.status_code==409
    r=client.post('/api/annotations/'+nxt['history'][0]['id']+'/review',headers=headers,
        json={**body,'claim_token':nxt['token'],'approved':False})
    assert r.json()['next_claim']=={'asset_id':None}
    assert r.json()['review_status']=='rejected'


async def test_negative_review_skips_unrelated_reads(client, permissions, test_db, test_engine):
    from sqlalchemy import event
    p = permissions
    assert assignments(client, p, [2]).status_code == 200
    current = p['annotations'][0]
    current.annotation_data = {'boxes': [], 'negative': True}
    await test_db.commit()
    statements = []
    def capture(conn, cursor, sql, params, context, many):
        if sql.lstrip().upper().startswith('SELECT'):
            statements.append(' '.join(sql.split()))
    event.listen(test_engine.sync_engine, 'before_cursor_execute', capture)
    path = f'/api/annotations/{current.id}'
    try:
        response = client.post(path+'/review', headers=p['user'], json={'kind':'detection','approved':True})
    finally:
        event.remove(test_engine.sync_engine, 'before_cursor_execute', capture)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['review_status'] == 'approved'
    assert result['updated_at'] == client.get(path, headers=p['user']).json()['updated_at']
    assert not any('FROM automation_items' in sql for sql in statements)
    assert sum('annotations.annotation_data' in sql.split(' FROM ')[0] for sql in statements) == 1
    assert not any(sql.startswith('SELECT annotations.asset_id FROM') for sql in statements)


async def test_review_survives_next_claim_failure(client, permissions, monkeypatch):
    from api import annotation_routes
    p=permissions
    assert assignments(client,p,[2]).status_code == 200
    current=p['annotations'][0]
    queue={'project_id':str(p['project'].id),'preview':True}
    claim=client.post('/api/annotations/review-claims/acquire',headers=p['user'],json=queue).json()
    assert claim['asset_id']==str(current.asset_id)
    async def unavailable(*args,**kwargs):
        raise TimeoutError()
    monkeypatch.setattr(annotation_routes,'reserve',unavailable)
    path=f'/api/annotations/{current.id}'
    response=client.post(path+'/review',headers=p['user'],json={'approved':True,'kind':'detection',
        'claim_token':claim['token'],'next_queue':queue})
    assert response.status_code==200
    assert response.json()['review_status']=='approved' and 'next_claim' not in response.json()
    assert client.get(path,headers=p['user']).json()['review_status']=='approved'


@pytest.mark.parametrize("status", ["approved", "rejected"])
async def test_reviewer_visibility(client, permissions, test_db, status):
    p = permissions
    assert assignments(client, p, [2, 3]).status_code == 200
    project = p["project"]
    original = p["annotations"][0]
    original.review_status = status
    original.reviewer_id = 2
    for i, reviewer in enumerate([3, 3, None]):
        asset = Asset(project_id=project.id, original_name=f"peer{i}.jpg", blob_path=f"peer{i}.jpg",
                      content_hash=f"peer{i}", file_size=1, source_type="upload")
        test_db.add(asset)
        await test_db.flush()
        test_db.add(Annotation(asset_id=asset.id, version=1, is_latest=True, review_status=status,
                               reviewer_id=reviewer, annotation_data=original.annotation_data))
    await test_db.commit()
    def read(user, path, **params):
        return client.get('/api/' + path, headers=p[user], params=params)
    args = dict(project_id=str(project.id), review_status=status)
    for endpoint in ("annotations", "assets", "assets/selection"):
        for user, total in (("admin", 4), ("user", 1), ("peer", 2)):
            res = read(user, endpoint, **args, page_size=1)
            assert res.status_code == 200, res.text
            assert res.json()["total"] == total
        assert read("admin", endpoint, **args, reviewer_id=3).json()["total"] == 2
        assert read("user", endpoint, **args, reviewer_id=3).status_code == 403
        assert read("peer", endpoint, project_id=str(project.id)).json()["total"] == 2
        assert read("user", endpoint, **args, reviewer_id=0).status_code == 422
    path = f"assets/{original.asset_id}"
    for url in (path, path+"/neighbors", path+"/content", "annotations/"+str(original.id),
                "annotations/"+path+"/events", "assets/"+str(asset.id)):
        assert read("peer", url).status_code == 404, url
    for actor in ("admin", "user"):
        nav = read(actor, path+"/neighbors", review_status=status, reviewer_id=2).json()
        assert nav["total"] == 1 and not nav["next_id"] and not nav["previous_id"]
    assert read("peer", "annotations", latest_only=False).json()["total"] == 2
    assert client.post(f"/api/annotations/{original.id}/review", headers=p["peer"],
                       json={"approved": True, "expected_status": status}).status_code == 409
    stats = read("peer", "annotations/review-claims/progress", project_id=str(project.id)).json()
    assert stats["reviewers"] == [{"username": "member3", "count": 2}]
