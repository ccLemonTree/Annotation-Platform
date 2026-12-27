"""Deleting a project crop removes live annotations/candidates, preserving its source."""
import pytest
from sqlalchemy import event, select
from models import Asset,Annotation,Project
from models.project_work import ProjectWorkJob,ProjectWorkItem,MatchQuery
from tests.test_project_work import work_env
from uuid import UUID, uuid4


@pytest.mark.asyncio
async def test_crop_label_choices_exclude_deleted_crops_and_project_history(client,auth_headers,work_env):
    s=work_env
    s.project.label_schema={'labels':['sam3_person','sam3_truck','person','car']}
    for i,label in enumerate(['person','person','sam3_car','sam3_truck']):
        s.db.add(Asset(project_id=s.project.id,original_name=f'crop-{i}.png',blob_path=s.asset.blob_path,
            content_hash=f'labels-{i}',file_size=1,width=10,height=10,source_type='model_crop',
            device_info={'crop':{'box':{'label':label}}}))
    s.asset.device_info={'crop':{'box':{'label':'sam3_boat'}}}
    await s.db.commit()
    url=f'/api/projects/{s.project.id}/crop-labels'
    assert client.get(url,headers=auth_headers).json()==['person','sam3_car','sam3_truck']
    crop=await s.db.scalar(select(Asset).where(Asset.project_id==s.project.id,Asset.content_hash=='labels-3'))
    crop_id=crop.id;await s.db.commit()
    assert client.delete(f'/api/assets/{crop_id}',headers=auth_headers).status_code==204
    assert client.get(url,headers=auth_headers).json()==['person','sam3_car']
    assert client.get(url).status_code==401


@pytest.mark.asyncio
async def test_delete_crop_preserves_original_and_updates_queue_counts_and_history(client,auth_headers,work_env):
    from services.storage import get_storage
    s=work_env;s.project.task_type='vector';s.project.label_schema={'annotation_scope':'crops'}
    crop=Asset(project_id=s.project.id,original_name='private-crop.png',blob_path=s.asset.blob_path,content_hash='crop-fixture',
        file_size=s.asset.file_size,width=64,height=48,format='PNG',source_type='model_crop',annotation_status='reviewed',
        device_info={'crop':{'parent_asset_id':str(s.asset.id)}})
    s.db.add(crop);await s.db.flush()
    annotation=Annotation(asset_id=crop.id,version=1,is_latest=True,annotation_data={'description':'裁剪图描述'},review_status='approved',reviewer_id=s.user.id)
    job=ProjectWorkJob(project_id=s.project.id,user_id=s.user.id,operation='index',model={'id':str(s.models[2].id),'revision':1},options={})
    s.db.add_all([annotation,job]);await s.db.flush()
    item=ProjectWorkItem(job_id=job.id,asset_id=crop.id,content_hash=crop.content_hash,status='completed',result={'vector_id':'fixture'})
    query=MatchQuery(project_id=s.project.id,query={'text':'人'},space={'revision':1},hits=[{
        'asset_id':str(crop.id),'image_id':None,'original_name':crop.original_name,'content_hash':crop.content_hash,'score':.9,'judgment':'correct'}])
    s.db.add_all([item,query]);s.project.total_assets=2;s.project.annotated_count=1;s.project.reviewed_count=1;await s.db.commit()
    crop_id,annotation_id,item_id=crop.id,annotation.id,item.id
    original_id,original_blob=s.asset.id,s.asset.blob_path
    before=client.get('/api/projects/'+str(s.project.id)+'/matches',headers=auth_headers).json()
    assert before[0]['hits'][0]['source_type']=='model_crop'
    assert client.delete('/api/assets/'+str(crop_id),headers=auth_headers).status_code==204
    assert client.get('/api/assets/'+str(crop_id),headers=auth_headers).status_code==404
    assert client.get('/api/assets/'+str(original_id),headers=auth_headers).status_code==200
    assert client.get('/api/assets',headers=auth_headers,params={'project_id':str(s.project.id),'scope':'annotation'}).json()['total']==0
    stats=client.get('/api/projects/'+str(s.project.id)+'/stats',headers=auth_headers).json()
    assert (stats['total_assets'],stats['annotated_count'],stats['reviewed_count'])==(1,0,0)
    history=client.get('/api/projects/'+str(s.project.id)+'/matches',headers=auth_headers).json()
    assert len(history)==1 and history[0]['hits']==[]
    async with s.sessions() as db:
        assert await db.get(Annotation,annotation_id) is None
        assert (await db.get(ProjectWorkItem,item_id)).asset_id is None
        assert (await db.get(Asset,original_id)).blob_path==original_blob
    assert await get_storage().file_exists(original_blob)


@pytest.mark.asyncio
async def test_batch_crop_delete_updates_counts_once_and_preserves_source(client,auth_headers,work_env):
    from services.storage import get_storage
    s=work_env;s.project.task_type='vector';s.project.label_schema={'annotation_scope':'crops'}
    crops=[]
    for i in range(2):
        crop=Asset(project_id=s.project.id,original_name=f'crop-{i}.png',blob_path=s.asset.blob_path,content_hash=f'crop-{i}',
            file_size=1,width=64,height=48,source_type='model_crop',annotation_status='reviewed' if i==0 else 'pending')
        s.db.add(crop);crops.append(crop)
    await s.db.flush()
    s.db.add(Annotation(asset_id=crops[0].id,version=1,is_latest=True,annotation_data={'description':'已通过裁剪图'},review_status='approved',reviewer_id=s.user.id))
    s.db.add(MatchQuery(project_id=s.project.id,query={'text':'人'},space={'revision':1},hits=[{
        'asset_id':str(crop.id),'original_name':crop.original_name,'score':.9,'judgment':'correct'} for crop in crops]))
    s.project.total_assets=3;s.project.annotated_count=1;s.project.reviewed_count=1;await s.db.commit()
    ids=[str(crop.id) for crop in crops]
    result=client.post('/api/batch/assets/delete',headers=auth_headers,json=[*ids,ids[0]])
    assert result.status_code==200 and result.json()['affected_count']==2
    assert all(client.get('/api/assets/'+id,headers=auth_headers).status_code==404 for id in ids)
    assert client.get('/api/assets/'+str(s.asset.id),headers=auth_headers).status_code==200
    stats=client.get('/api/projects/'+str(s.project.id)+'/stats',headers=auth_headers).json()
    assert (stats['total_assets'],stats['annotated_count'],stats['reviewed_count'])==(1,0,0)
    assert client.get('/api/projects/'+str(s.project.id)+'/matches',headers=auth_headers).json()[0]['hits']==[]
    assert client.get('/api/annotations',headers=auth_headers,params={'project_id':str(s.project.id)}).json()['total']==0
    assert await get_storage().file_exists(s.asset.blob_path)


@pytest.mark.asyncio
async def test_bulk_crop_delete_over_driver_limit(client,auth_headers,work_env,test_engine):
    s=work_env
    count=66000
    ids=[UUID('a'+uuid4().hex[1:]) for _ in range(count)]
    await s.db.execute(Asset.__table__.insert(),[
        dict(id=id,project_id=s.project.id,original_name='crop.png',blob_path=s.asset.blob_path,
            content_hash=f'bulk-{i}',file_size=1,source_type='model_crop')
        for i,id in enumerate(ids)])
    s.project.total_assets=count+1
    await s.db.commit()

    def enforce_driver_limit(conn,cursor,statement,parameters,context,executemany):
        if not executemany:
            assert len(parameters)<=32767,'bulk deletion exceeds asyncpg argument limit'

    event.listen(test_engine.sync_engine,'before_cursor_execute',enforce_driver_limit)
    try:
        response=client.post('/api/batch/assets/delete',headers=auth_headers,json=[str(id) for id in ids])
    finally:
        event.remove(test_engine.sync_engine,'before_cursor_execute',enforce_driver_limit)
    assert response.status_code==200,response.text
    assert response.json()['affected_count']==count
    assert client.get('/api/assets/'+str(s.asset.id),headers=auth_headers).status_code==200
    stats=client.get('/api/projects/'+str(s.project.id)+'/stats',headers=auth_headers).json()
    assert stats['total_assets']==1


@pytest.mark.asyncio
async def test_filtered_delete_preview_rechecks_ids_edits_and_filters(client,auth_headers,work_env):
    env=work_env
    pid=env.project.id
    url='/api/assets/selection'
    inputs={'project_id':str(pid),'q':'pLaTe','image_kind':'crops','preview':True}
    def preview(**filters):
        return client.get(url,headers=auth_headers,params={**inputs,**filters})
    def confirm(token,**filters):
        return client.post(url+'/delete',headers=auth_headers,params={**inputs,**filters},json={'preview_token':token})
    rows=[Asset(id=uuid4(),project_id=pid,source_type='model_crop',original_name=f'plate-{i}.png',
        blob_path='fixture',content_hash=f'test-{i}',file_size=1,width=64,height=48) for i in range(3)]
    env.db.add_all(rows)
    env.project.total_assets=4
    await env.db.commit()
    assert preview(unsupported='x').status_code==422
    assert preview(q='missing').json()['total']==0
    snap=preview().json()
    assert snap['total']==3 and set(snap)=={'preview_token','total'}
    token=snap['preview_token']
    assert confirm('').status_code==422
    assert confirm(token,q='plate-').status_code==409
    assert confirm(token,project_id=str(uuid4())).status_code==404
    env.db.add(Annotation(asset_id=rows[1].id,project_id=pid,annotation_data={'boxes':[],'negative':True},
        is_latest=True,version=1,review_status='pending'))
    await env.db.commit()
    assert confirm(token).status_code==409
    assert preview().json()['total']==3
    assert preview(label='car').headers['X-Annotation-Label-Filter']=='1'
    current=preview(annotation_filter='negative').json()
    assert current['total']==1
    assert confirm(current['preview_token']).status_code==409
    assert confirm(current['preview_token'],annotation_filter='negative').json()['affected_count']==1
    assert confirm(current['preview_token'],annotation_filter='negative').status_code==409
    assert preview().json()['total']==2
    keep=[str(rows[0].id),str(rows[2].id)]
    assert preview(keep_ids=keep).json()['total']==0
    assert preview(keep_ids=['not-an-id']).status_code==422
    assert preview(keep_ids=[str(uuid4()) for _ in range(101)]).status_code==422
    filtered=preview(keep_ids=keep[:1])
    assert filtered.headers['X-Asset-Keep-Filter']=='1' and filtered.json()['total']==1
    token=filtered.json()['preview_token']
    assert confirm(token,keep_ids=keep[1:]).status_code==409
    assert confirm(token).status_code==409
    assert confirm(token,keep_ids=keep[:1]).json()['affected_count']==1
    assert client.get(f'/api/assets/{keep[0]}',headers=auth_headers).status_code==200
    assert client.get(f'/api/assets/{env.asset.id}',headers=auth_headers).status_code==200


@pytest.mark.asyncio
async def test_all_asset_selection_includes_every_page_and_respects_source_and_scope(client,auth_headers,work_env):
    s=work_env;s.project.label_schema={'annotation_scope':'crops'}
    for i in range(25):
        s.db.add(Asset(project_id=s.project.id,original_name=f'crop-{i}.png',blob_path=s.asset.blob_path,content_hash=f'crop-all-{i}',
            file_size=1,width=64,height=48,source_type='model_crop',annotation_status='pending'))
    s.project.total_assets=26;await s.db.commit()
    path='/api/assets/selection';params={'project_id':str(s.project.id)}
    result=client.get(path,headers=auth_headers,params=params)
    assert result.status_code==200,result.text
    assert result.json()['total']==len(set(result.json()['asset_ids']))==26
    scoped=client.get(path,headers=auth_headers,params={**params,'scope':'annotation'}).json()
    assert scoped['total']==25 and str(s.asset.id) not in scoped['asset_ids']
    originals=client.get(path,headers=auth_headers,params={**params,'image_kind':'originals'}).json()
    assert originals['asset_ids']==[str(s.asset.id)]
    assert client.get(path,headers=auth_headers,params={**params,'image_kind':'crops'}).json()['total']==25
    assert client.get(path,headers=auth_headers,params={**params,'scope':'annotation','image_kind':'originals'}).json()['total']==0
    assert client.get(path,headers=auth_headers,params={**params,'annotation_status':'reviewed'}).json()['total']==0
    assert client.get(path,headers=auth_headers,params={'project_id':str(uuid4())}).status_code==404
    assert client.get(path,params=params).status_code==401
    deleted=client.post('/api/batch/assets/delete',headers=auth_headers,json=scoped['asset_ids'])
    assert deleted.status_code==200 and deleted.json()['affected_count']==25
    assert client.get('/api/assets',headers=auth_headers,params={**params,'scope':'annotation'}).json()['total']==0
    assert client.get('/api/assets/'+str(s.asset.id),headers=auth_headers).status_code==200
