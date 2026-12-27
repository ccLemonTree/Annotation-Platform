from uuid import uuid4
import pytest
from sqlalchemy import select
from models import Asset,Annotation,ImageCollection,ImageCollectionMember,LibraryImage
from tests.test_project_work import work_env


@pytest.mark.asyncio
async def test_export_summary_cache_respects_scope_and_review_changes(
        client,auth_headers,test_db,test_project,test_asset,monkeypatch):
    from api import export_routes
    calls=[]
    summarize=export_routes.detection_summary
    async def count(*args):
        calls.append(1)
        return await summarize(*args)
    monkeypatch.setattr(export_routes,'detection_summary',count)
    box=dict(x=0,y=0,width=1,height=1,label='人')
    ann=Annotation(project_id=test_project.id,asset_id=test_asset.id,annotation_data={'boxes':[box,box]},
        review_status='pending',is_latest=True)
    test_db.add(ann)
    await test_db.commit()
    url=f'/api/export/projects/{test_project.id}/summary'
    def read(**params):
        return client.get(url,headers=auth_headers,params=params)
    assert read().json()['all']=={'images':1,'images_by_label':{'人':1}}
    assert read().json()['approved']['images']==0 and len(calls)==1
    assert read(image_kind='crops').json()['all']['images']==0 and len(calls)==2
    assert read(work_job_id=str(uuid4())).status_code==404
    ann.review_status='approved'
    await test_db.commit()
    assert read().json()['approved']['images']==1 and len(calls)==3
    ann.annotation_data={'boxes':[{**box,'width':-1}]}
    await test_db.commit()
    assert read().status_code==400
    assert read().status_code==400 and len(calls)==5


@pytest.mark.asyncio
async def test_crop_only_queue_neighbors_and_original_write_guard(client,auth_headers,test_db,test_project,test_asset):
    test_project.label_schema={'labels':['人'],'annotation_scope':'crops'}
    crop=Asset(project_id=test_project.id,original_name='crop.png',blob_path='owned/crop.png',content_hash='crop',
        source_type='model_crop',file_size=10,width=20,height=30,format='PNG',annotation_status='pending')
    test_db.add(crop);test_project.total_assets=2;await test_db.commit()
    path='/api/assets?project_id='+str(test_project.id)
    assert client.get(path,headers=auth_headers).json()['total']==2
    scoped=client.get(path+'&scope=annotation',headers=auth_headers).json()
    assert [row['id'] for row in scoped['items']]==[str(crop.id)]
    originals=client.get(path+'&image_kind=originals',headers=auth_headers).json()
    assert [row['id'] for row in originals['items']]==[str(test_asset.id)]
    neighbors=client.get('/api/assets/'+str(crop.id)+'/neighbors',headers=auth_headers).json()
    assert neighbors['total']==1 and neighbors['next_id'] is None and neighbors['previous_id'] is None
    assert client.get('/api/assets/'+str(test_asset.id)+'/neighbors',headers=auth_headers).status_code==409
    result=client.post('/api/annotations',headers=auth_headers,json={'asset_id':str(test_asset.id),'annotation_data':{'boxes':[]}})
    assert result.status_code==409
    test_db.add_all([Annotation(asset_id=asset.id,annotation_data={'boxes':[]},version=1,is_latest=True,
        review_status='pending') for asset in [test_asset,crop]])
    await test_db.commit()
    annotations=client.get('/api/annotations',headers=auth_headers,params={'project_id':str(test_project.id),'scope':'annotation'}).json()
    assert [row['asset_id'] for row in annotations['items']]==[str(crop.id)]
    exported=client.get('/api/export/projects/'+str(test_project.id)+'/export',headers=auth_headers,params={'format':'json'}).json()
    assert [row['id'] for row in exported['assets']]==[str(crop.id)]
    summary=client.get('/api/export/projects/'+str(test_project.id)+'/summary',headers=auth_headers).json()
    assert summary['all']['images']==1 and summary['approved']['images']==0
    stats=client.get('/api/projects/'+str(test_project.id)+'/stats?scope=annotation',headers=auth_headers).json()
    assert stats['total_assets']==1


@pytest.mark.asyncio
async def test_legacy_crops_cannot_be_listed_selected_or_attached(client,auth_headers,test_db,test_project):
    image=LibraryImage(tenant_id=test_project.tenant_id,original_name='private.png',blob_path='crops/private.png',
        content_hash='private',source_type='model_crop',file_size=10,width=20,height=30)
    test_db.add(image);await test_db.commit()
    assert client.get('/api/images',headers=auth_headers).json()['total']==0
    assert client.get('/api/images/selection',headers=auth_headers).json()['image_ids']==[]
    assert client.post('/api/images/associate',headers=auth_headers,json={'project_id':str(test_project.id),'image_ids':[str(image.id)]}).status_code==404
    assert client.get('/api/images/'+str(image.id)+'/content',headers=auth_headers).status_code==404


def test_annotation_scope_config_rejects_unknown_values():
    from schemas.project import ProjectCreate
    with pytest.raises(ValueError):ProjectCreate(project_name='scope',task_type='vector',label_schema={'annotation_scope':'invalid'})


@pytest.mark.asyncio
async def test_collection_annotation_queue_includes_crops_of_member_originals(client,auth_headers,test_db,test_project,test_asset):
    image=LibraryImage(tenant_id=test_project.tenant_id,original_name='original.png',blob_path='original.png',
        content_hash=test_asset.content_hash,source_type='upload',file_size=10,width=64,height=48)
    group=ImageCollection(tenant_id=test_project.tenant_id,name='input')
    test_db.add_all([image,group]);await test_db.flush()
    test_asset.image_id=image.id
    test_db.add(ImageCollectionMember(collection_id=group.id,image_id=image.id))
    crops=[Asset(project_id=test_project.id,original_name=f'crop-{n}.png',blob_path=f'crop-{n}.png',
        content_hash=f'crop-{n}',source_type='model_crop',file_size=10,width=20,height=30,
        device_info={'parent_image_id':str(root)}) for n,root in enumerate((image.id,test_asset.id,uuid4()))]
    test_db.add_all(crops);await test_db.commit()
    filters={'project_id':str(test_project.id),'collection_id':str(group.id)}
    annotation_filters={**filters,'scope':'annotation'}
    all_rows=client.get('/api/assets',headers=auth_headers,params=annotation_filters).json()
    assert {item['id'] for item in all_rows['items']}=={str(test_asset.id),str(crops[0].id),str(crops[1].id)}
    neighbors=client.get(f'/api/assets/{crops[0].id}/neighbors',headers=auth_headers,
        params={'collection_id':str(group.id),'image_kind':'crops'}).json()
    assert neighbors['matched'] and neighbors['total']==2
    direct=client.get('/api/assets/selection',headers=auth_headers,params=filters).json()
    assert direct['asset_ids']==[str(test_asset.id)]
    test_project.label_schema={'annotation_scope':'crops'};await test_db.commit()
    groups=client.get('/api/assets/collections',headers=auth_headers,
        params={'project_id':str(test_project.id),'include_source_collections':True}).json()
    assert [row['id'] for row in groups]==[str(group.id)]


@pytest.mark.asyncio
async def test_filter_result_scope_is_shared_by_review_stats_and_freeze(client,auth_headers,work_env):
    from uuid import UUID
    from models.project_work import ProjectWorkJob, ProjectWorkItem
    from tests.test_p2_exports import populate

    env = work_env
    pid = str(env.project.id)
    images = populate(client,auth_headers,pid)
    job = ProjectWorkJob(project_id=env.project.id,user_id=env.user.id,operation='img_filter',model={},
        options={'workflow_id':'fixture','workflow_name':'过滤','workflow_step':0,'title':'清晰度筛选'})
    env.db.add(job)
    await env.db.flush()
    for n,(aid,_) in enumerate(images):
        row = await env.db.get(Asset,UUID(aid))
        row.source_type = 'model_crop'
        env.db.add(ProjectWorkItem(job_id=job.id,asset_id=row.id,content_hash=row.content_hash,
            status='completed',result={'passed':not n}))
    for status in ['pending','rejected',None]:
        row = Asset(project_id=env.project.id,source_type='model_crop',original_name=f'{status}.png',
            blob_path='fixture',content_hash=f'fixture-{status}',width=64,height=48,file_size=10)
        env.db.add(row)
        await env.db.flush()
        if status:
            env.db.add(Annotation(asset_id=row.id,annotation_data={'boxes':[],'negative':True},version=1,
                is_latest=True,review_status=status))
        env.db.add(ProjectWorkItem(job_id=job.id,asset_id=row.id,content_hash=row.content_hash,
            status='completed',result={'passed':True}))
    await env.db.commit()
    params={'work_job_id':str(job.id),'image_kind':'crops'}
    def get(url,**query):
        resp=client.get('/api/'+url,params=query,headers=auth_headers)
        assert resp.status_code==200,resp.text
        return resp.json()
    steps=get(f'projects/{pid}/annotation-scopes')
    assert len(steps)==1 and steps[0]['id']==str(job.id) and steps[0]['title']=='清晰度筛选'
    assert steps[0]['created_at'].endswith(('Z','+00:00'))
    assert 'options' not in steps[0] and 'model' not in steps[0]
    stats_url=f'projects/{pid}/stats'
    stats=get(stats_url,scope='annotation',**params)
    assert (stats['total_assets'],stats['annotated_count'],stats['reviewed_count'])==(4,3,1)
    assert stats['pending_count']==stats['rejected_count']==1
    assert stats['work_job_id']==str(job.id) and stats['image_kind']=='crops'
    assert get(stats_url,scope='annotation')['total_assets']==6
    assert get(stats_url,scope='annotation',work_job_id=str(job.id),image_kind='originals')['total_assets']==0
    assert get('annotations',scope='annotation',project_id=pid,**params)['total']==3
    assert get('annotations/review-claims/progress',project_id=pid,**params)['remaining']==1
    root=f'export/projects/{pid}'
    summary=get(root+'/summary',**params)
    assert summary['approved']['images']==1 and summary['all']['images']==2
    body={**params,'approved_only':True,'selection':{'mode':'none'}}
    preview=client.post('/api/'+root+'/splits/preview',headers=auth_headers,json=body).json()
    assert preview['scope_total']==4 and preview['review_counts']=={'approved':1}
    with_pending=client.post('/api/'+root+'/splits/preview',headers=auth_headers,
        json={**body,'approved_only':False}).json()
    assert with_pending['review_counts']=={'approved':1,'pending':1}
    assert with_pending['excluded_counts']=={'unannotated':1,'rejected':1}
    assert preview['excluded_counts']=={'pending':1,'unannotated':1,'rejected':1}
    frozen=client.post('/api/'+root+'/snapshots',headers=auth_headers,json={**body,'preview_token':preview['preview_token']})
    assert frozen.status_code==201,frozen.text
    assert [a['asset_id'] for a in frozen.json()['manifest']['assets']]==[images[0][0]]
    assert client.get('/api/'+stats_url,params={'scope':'annotation','work_job_id':str(uuid4())},headers=auth_headers).status_code==404
    assert client.get('/api/'+stats_url,params={'scope':'annotation','image_kind':'bogus'},headers=auth_headers).status_code==422
