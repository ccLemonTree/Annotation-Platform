from uuid import uuid4
import pytest
from models import Asset, ProjectWorkJob, ProjectWorkItem, Annotation
from tests.test_project_work import work_env


@pytest.mark.asyncio
async def test_json_filter_respects_manual_queue_after_late_import(client,auth_headers,work_env):
    env=work_env
    pid=str(env.project.id)
    url=f'/api/projects/{pid}/annotation-queue'
    body={'ids':[str(env.asset.id)]}
    token=client.post(url+'/preview',json=body,headers=auth_headers).json()['preview_token']
    assert client.post(url+'/apply',json={**body,'preview_token':token},headers=auth_headers).json()['affected']==1
    crop=Asset(project_id=env.project.id,source_type='model_crop',original_name='plate.png',
        blob_path='fixture',content_hash='plate',width=64,height=48,file_size=10)
    env.db.add(crop)
    await env.db.flush()
    for asset in (env.asset,crop):
        env.db.add(Annotation(asset_id=asset.id,version=1,is_latest=True,review_status='pending',
            annotation_source='import_json',annotation_data={'labels':['车牌'],'import_source':{'source':'json_labels'}}))
    await env.db.commit()
    params={'project_id':pid,'annotation_source':'import_json'}
    assert client.get('/api/annotations',params=params,headers=auth_headers).json()['total']==2
    result=client.get('/api/annotations',params={**params,'scope':'annotation'},headers=auth_headers).json()
    assert [row['asset_id'] for row in result['items']]==[str(crop.id)]
    # Imported image labels are visible in the archive but cannot be reviewed as detection boxes.
    for filters in ({'annotation_source':'import_json'},{'label':'车牌'}):
        pending=client.get('/api/annotations',params={'project_id':pid,'scope':'annotation',
            'review_status':'pending',**filters},headers=auth_headers).json()
        assert pending['total']==0
        claim=client.post('/api/annotations/review-claims/acquire',headers=auth_headers,
            json={'project_id':pid,'preferred_id':str(crop.id),'exact':True,**filters})
        assert claim.json()['asset_id'] is None


@pytest.mark.asyncio
async def test_opt_in_latest_claim_preserves_older_pages(client,auth_headers,work_env):
    env=work_env
    aid=str(env.asset.id)
    env.db.add_all([Annotation(asset_id=env.asset.id,project_id=env.project.id,version=n,is_latest=n==121,
        review_status='pending',annotation_source='manual',annotation_data={'boxes':[]}) for n in range(1,122)])
    await env.db.commit()
    scope={'project_id':str(env.project.id),'preferred_id':aid,'exact':True,'preview':True}
    url='/api/annotations/review-claims/'
    for options,count in (({},100),({'latest_only':True},1)):
        record=client.post(url+'acquire',headers=auth_headers,json={**scope,**options}).json()
        assert len(record['history'])==count
        assert record['history'][0]['version']==121
        client.post(url+'release',headers=auth_headers,json={'asset_id':aid,'token':record['token']})
    params={'asset_id':aid,'latest_only':False,'page_size':20,'page':7}
    records=client.get('/api/annotations',headers=auth_headers,params={**params,'summary_only':True}).json()
    assert records['total']==121 and [a['version'] for a in records['items']]==[1]
    oldest=records['items'][0]
    assert oldest['annotation_data']=={}
    full=client.get('/api/annotations',headers=auth_headers,params=params).json()['items'][0]
    assert full['annotation_data']=={'boxes':[]}
    detail=client.get('/api/annotations/'+oldest['id'],headers=auth_headers).json()
    assert detail['asset_id']==aid and detail['annotation_data']==full['annotation_data']


@pytest.mark.asyncio
async def test_project_cards_follow_manual_scope(client,auth_headers,work_env):
    env=work_env
    pid=str(env.project.id)
    env.project.label_schema={'annotation_scope':'crops','labels':['car']}
    crop=Asset(project_id=env.project.id,source_type='model_crop',original_name='one.jpg',
        blob_path='fixture',content_hash='one',width=64,height=48,file_size=10)
    env.db.add(crop)
    env.project.total_assets=2
    await env.db.commit()
    def card():
        item=client.get('/api/projects',params={'include_queue_counts':True},headers=auth_headers).json()['items'][0]
        assert item['total_assets']==2
        return item['queue_counts']
    assert 'queue_counts' not in client.get('/api/projects',headers=auth_headers).json()['items'][0]
    assert card()==dict(total_assets=1,annotated_count=0,reviewed_count=0,excluded_count=0)
    def change(state):
        url=f'/api/projects/{pid}/annotation-queue/'
        scope={'state':state,'status':'unannotated','image_kind':'crops'}
        token=client.post(url+'preview',json=scope,headers=auth_headers).json()['preview_token']
        assert client.post(url+'apply',json={**scope,'preview_token':token},headers=auth_headers).json()['affected']==1
    change('active')
    assert card()==dict(total_assets=0,annotated_count=0,reviewed_count=0,excluded_count=1)
    stats=client.get(f'/api/projects/{pid}/stats?scope=annotation',headers=auth_headers).json()
    assert stats['total_assets']==0 and stats['excluded_count']==1
    change('excluded')
    env.db.add(Annotation(asset_id=crop.id,version=1,is_latest=True,review_status='approved',
        annotation_source='manual',annotation_data={'boxes':[],'negative':True}))
    await env.db.commit()
    assert card()==dict(total_assets=1,annotated_count=1,reviewed_count=1,excluded_count=0)


@pytest.mark.asyncio
async def test_queue_management(client,auth_headers,work_env):
    env=work_env
    pid=str(env.project.id)
    url=f'/api/projects/{pid}/annotation-queue'
    job=ProjectWorkJob(id=uuid4(),project_id=env.project.id,user_id=env.user.id,operation='filter',model={'config':{'name':'TestLLM'},'revision':1},
        options={'workflow_name':'模糊_搜索','workflow_step':0,'workflow_started':True})
    job.options['workflow_id']=str(job.id)
    env.db.add(job)
    assets=[env.asset]
    for n in range(4):
        a=Asset(project_id=env.project.id,source_type='model_crop',original_name=f'cut{n}.png',
            blob_path='fixture',content_hash=f'fixture-{n}',width=64,height=48,file_size=10)
        env.db.add(a)
        assets.append(a)
    await env.db.flush()
    for a,status,result in zip(assets,['completed']*3+['failed','pending'],
            [{'passed':False},{'passed':True},{'passed':False},{},{}]):
        env.db.add(ProjectWorkItem(job_id=job.id,asset_id=a.id,content_hash=a.content_hash,status=status,result=result))
    env.db.add(Annotation(asset_id=assets[2].id,annotation_data={'boxes':[],'negative':True},
        version=1,is_latest=True,annotation_source='manual',review_status='pending'))
    await env.db.commit()
    def post(action,body,code=200):
        r=client.post(url+'/'+action,json=body,headers=auth_headers)
        assert r.status_code==code,r.text
        return r.json()
    def get(path,**params):
        r=client.get('/api/'+path,params=params,headers=auth_headers)
        assert r.status_code==200,r.text
        return r.json()
    filt={'job_id':str(job.id),'outcome':'miss'}
    assert post('list',filt)['total']==2
    assert post('preview',{**filt,'status':'unannotated'})['allowed']==1
    assert post('preview',{**filt,'status':'negative'})['manual']==1
    assert post('preview',{'label':'absent'})['total']==0
    assert post('list',{**filt,'outcome':'hit'})['total']==1
    post('list',{'outcome':'miss'},422)
    post('list',{'job_id':str(uuid4())},404)
    p=post('preview',filt)
    assert (p['total'],p['allowed'])==(2,1)
    data={**filt,'preview_token':p['preview_token']}
    post('apply',{**data,'q':'cut'},409)
    batch=post('apply',data)
    assert batch['affected']==1
    post('apply',data,409)
    assert get('assets',project_id=pid,scope='annotation')['total']==4
    assert get('assets',project_id=pid)['total']==5
    assert get(f'projects/{pid}/stats',scope='annotation')['total_assets']==4
    assert get(f'assets/{assets[1].id}/neighbors')['total']==4
    assert get(f'projects/{pid}/work/workflows',q='不存在')==[]
    assert len(get(f'projects/{pid}/work/workflows',q='_搜',lightweight=True))==1
    restore={'state':'excluded','batch_id':batch['batch_id']}
    assert post('list',restore)['total']==1
    restore['status']='unannotated'
    post('apply',{**restore,'preview_token':post('preview',restore)['preview_token']})
    assert get('assets',project_id=pid,scope='annotation')['total']==5

    from datetime import datetime,timedelta
    from models.annotation import ReviewClaim
    plate=ProjectWorkJob(id=uuid4(),project_id=env.project.id,user_id=env.user.id,operation='plate_ocr',
        model={'config':{'name':'OCR'}},options={'workflow_id':'ocr'})
    env.db.add(plate)
    await env.db.flush()
    for a,plates in zip(assets,[[],[{'status':'review','plate':''}],[{'status':'accepted','plate':'ABC'}]]):
        env.db.add(ProjectWorkItem(job_id=plate.id,asset_id=a.id,content_hash=a.content_hash,
            result={'plates':plates},status='completed'))
    await env.db.commit()
    def plate_ids(outcome):
        return [r['id'] for r in post('list',{'job_id':str(plate.id),'outcome':outcome})['items']]
    assert plate_ids('miss')==[str(env.asset.id)]
    assert plate_ids('review')==plate_ids('empty_text')==[str(assets[1].id)]
    assert plate_ids('accepted')==[str(assets[2].id)]
    assert post('preview',{'job_id':str(plate.id),'outcome':'hit'})['other_hit']==1
    assert post('preview',{})['processing']==1
    auto=Annotation(asset_id=assets[3].id,annotation_data={'boxes':[],'negative':True},version=1,
        is_latest=True,annotation_source='auto',review_status='pending')
    env.db.add(auto)
    await env.db.commit()
    body={'ids':[str(assets[3].id)]}
    token=post('preview',body)['preview_token']
    claim=ReviewClaim(asset_id=assets[3].id,user_id=env.user.id,token=uuid4(),expires_at=datetime.utcnow()+timedelta(minutes=5))
    env.db.add(claim)
    await env.db.commit()
    assert post('preview',body)['claimed']==1
    post('apply',{**body,'preview_token':token},409)
    await env.db.delete(claim)
    await env.db.commit()
    before=get(f'export/projects/{pid}/summary')
    post('apply',{**body,'preview_token':post('preview',body)['preview_token']})
    assert get('annotations',project_id=pid,scope='annotation')['total']==1
    assert get('annotations/review-claims/progress',project_id=pid)['remaining']==1
    assert get(f'export/projects/{pid}/summary')==before
    assert get(f'projects/{pid}/stats',scope='export')['total_assets']==5
    assert get('assets',project_id=pid,scope='annotation',annotation_source='manual')['total']==1
    assert get(f'assets/{assets[1].id}/neighbors',q='cut0')['total']==1
    assert get(f'assets/{assets[1].id}/neighbors',q='cut0',quick=True)['next_id'] is None
    post('preview',{'state':'all'},422)
    post('list',{'outcome':'garbage'},422)
    pre=ProjectWorkJob(id=uuid4(),project_id=env.project.id,user_id=env.user.id,operation='preannotate',
        model={},options={'workflow_id':str(uuid4()),'workflow_step':1})
    env.db.add(pre)
    await env.db.flush()
    for a,result in zip(assets,[{'detected_count':0},{'detected_count':2},{'reason':'保留已有标注'}]):
        env.db.add(ProjectWorkItem(job_id=pre.id,asset_id=a.id,content_hash=a.content_hash,
            result=result,status='completed'))
    auto.review_by_kind={'detection':'rejected'}
    await env.db.commit()
    for outcome,a in zip(('miss','hit','skipped'),assets):
        response=post('list',{'job_id':str(pre.id),'outcome':outcome})
        assert response['total']==1 and response['items'][0]['id']==str(a.id)
    post('apply',{**body,'state':'excluded','preview_token':post('preview',{**body,'state':'excluded'})['preview_token']})
    assert post('preview',body)['manual']==1
