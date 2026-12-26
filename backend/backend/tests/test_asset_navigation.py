from datetime import datetime
from io import BytesIO
from uuid import UUID, uuid4
import pytest
from PIL import Image
from sqlalchemy import select
from models import Asset, Project, Tenant
from services.storage import get_storage


def test_asset_lookup_skips_count_only_when_requested(client, auth_headers, test_project, test_asset, test_engine):
    from sqlalchemy import event
    statements = []
    def capture(conn, cursor, sql, params, context, many):
        statements.append(sql.lower())

    params = {'project_id': str(test_project.id), 'scope': 'annotation', 'page_size': 1}
    event.listen(test_engine.sync_engine, 'before_cursor_execute', capture)
    try:
        result = client.get('/api/assets', headers=auth_headers, params={**params, 'include_total': False})
        assert result.status_code == 200
        assert result.json()['total'] is None
        assert result.json()['items'][0]['id'] == str(test_asset.id)
        assert not any('count(' in sql and 'from assets' in sql for sql in statements)
        assert client.get('/api/assets', headers=auth_headers, params=params).json()['total'] == 1
        assert client.get('/api/assets', headers=auth_headers, params={**params, 'include_total': 'bad'}).status_code == 422
    finally:
        event.remove(test_engine.sync_engine, 'before_cursor_execute', capture)


@pytest.mark.asyncio
@pytest.mark.parametrize('operation,error', [('file_exists', ValueError), ('save_file', PermissionError)])
async def test_local_preview_cache_failure_still_returns_preview(client,auth_headers,test_asset,monkeypatch,operation,error):
    storage=get_storage()
    image=BytesIO()
    Image.new('RGB',(240,120),'blue').save(image,'PNG')
    await storage.save_file(BytesIO(image.getvalue()),test_asset.blob_path)
    original=getattr(storage,operation)

    async def unavailable(*args):
        if args[-1].startswith('.previews/'):
            raise error('preview cache unavailable')
        return await original(*args)

    monkeypatch.setattr(storage,operation,unavailable)
    url=f'/api/assets/{test_asset.id}/content'
    response=client.get(url,headers=auth_headers,params={'preview':'true'})
    assert response.status_code==200 and Image.open(BytesIO(response.content)).size==(240,120)
    assert client.get(url,headers=auth_headers).content==image.getvalue()


@pytest.mark.asyncio
async def test_annotation_image_preview_keeps_original_bytes(client,auth_headers,test_asset):
    buffer=BytesIO()
    Image.new('RGB',(2400,1200),'blue').save(buffer,'JPEG')
    original=buffer.getvalue()
    await get_storage().save_file(BytesIO(original),test_asset.blob_path)

    url=f'/api/assets/{test_asset.id}/content'
    preview=client.get(url,headers=auth_headers,params={'preview':'true'})
    assert preview.status_code==200
    assert preview.headers['content-type']=='image/jpeg'
    with Image.open(BytesIO(preview.content)) as picture:
        assert picture.size==(1280,640)
    assert len(preview.content)<len(original)
    assert client.get(url,headers=auth_headers).content==original
    etag=preview.headers['etag']
    assert preview.headers['cache-control']=='private, max-age=86400, immutable'
    small=client.get(url,headers={**auth_headers,'If-None-Match':etag},params={'preview':True,'thumbnail':True})
    assert small.status_code==200 and small.headers['etag']!=etag
    with Image.open(BytesIO(small.content)) as picture:
        assert picture.size==(256,128)
    assert client.get(url,headers=auth_headers,params={'thumbnail':'bad'}).status_code==422
    assert client.get(url,params={'thumbnail':True}).status_code in (401,403)
    storage=get_storage()
    assert list((storage.base_path/'.previews').rglob('*_1280.jpg'))
    assert list((storage.base_path/'.previews').rglob('*_256.jpg'))
    await storage.delete_file(test_asset.blob_path)
    assert client.get(url,headers=auth_headers,params={'thumbnail':True}).content==small.content
    assert client.get(url,headers=auth_headers,params={'preview':'true'}).content==preview.content
    conditional=client.get(url,headers={**auth_headers,'If-None-Match':etag},params={'preview':'true'})
    assert conditional.status_code==304 and not conditional.content
    assert float(conditional.headers['x-process-time'])>=0


@pytest.mark.asyncio
async def test_review_filter_latest_versions_intersects_labels_and_preserves_navigation(client,auth_headers,test_db,test_project):
    from models import Annotation
    ids=[UUID(f'cccccccc-0000-4000-8000-{i+1:012x}') for i in range(6)]
    for id in ids:
        test_db.add(Asset(id=id,project_id=test_project.id,original_name=f'{id}.jpg',blob_path='fixture.jpg',content_hash=str(id),
            file_size=1,width=64,height=48,source_type='upload',created_at=datetime(2026,10,15)))
    await test_db.flush()
    for index,status,label in [(0,'pending','person'),(1,'approved','person'),(2,'rejected','person'),(3,'pending','bike'),(5,'approved',None)]:
        test_db.add(Annotation(asset_id=ids[index],version=2 if index==3 else 1,is_latest=True,review_status=status,
            annotation_data={'boxes':[] if label is None else [dict(label=label,x=1,y=2,width=3,height=4)]}))
    test_db.add(Annotation(asset_id=ids[3],version=1,is_latest=False,review_status='approved',annotation_data={'boxes':[{'label':'person'}]}))
    await test_db.commit()
    query=dict(project_id=str(test_project.id),scope='annotation',review_status='pending',page_size=1)
    response=client.get('/api/assets',headers=auth_headers,params=query)
    assert response.status_code==200 and response.headers.get('X-Annotation-Review-Filter')=='1'
    assert response.json()['total']==2 and response.json()['items'][0]['id']==str(ids[3])
    assert client.get('/api/assets',headers=auth_headers,params={**query,'page':2}).json()['items'][0]['id']==str(ids[0])
    selected=client.get('/api/assets/selection',headers=auth_headers,params=query)
    assert selected.headers.get('X-Annotation-Review-Filter')=='1' and selected.json()['asset_ids']==[str(ids[3]),str(ids[0])]
    matches=client.get('/api/assets',headers=auth_headers,params={**query,'label':'person'}).json()
    assert matches['total']==1 and matches['items'][0]['id']==str(ids[0])
    assert client.get('/api/assets',headers=auth_headers,params={**query,'review_status':'approved'}).json()['total']==2
    url='/api/assets/'+str(ids[3])+'/neighbors'
    neighbor=client.get(url,headers=auth_headers,params={'review_status':'pending'})
    assert neighbor.headers.get('X-Annotation-Review-Filter')=='1'
    assert neighbor.json()==dict(position=1,total=2,previous_id=None,next_id=str(ids[0]),matched=True)
    outside=client.get('/api/assets/'+str(ids[1])+'/neighbors',headers=auth_headers,params={'review_status':'pending'}).json()
    assert outside==dict(position=0,total=2,previous_id=str(ids[3]),next_id=str(ids[0]),matched=False)
    empty=client.get(url,headers=auth_headers,params={'review_status':'pending','label':'absent'}).json()
    assert empty==dict(position=0,total=0,previous_id=None,next_id=None,matched=False)
    for endpoint,extra in [('/api/assets',{'project_id':str(test_project.id)}),('/api/assets/selection',{'project_id':str(test_project.id)}),(url,{})]:
        assert client.get(endpoint,headers=auth_headers,params={**extra,'review_status':'invalid'}).status_code==422


@pytest.mark.asyncio
async def test_crop_label_filter_uses_crop_metadata_for_annotation_navigation(client,auth_headers,test_db,test_project):
    from models import Annotation,ProjectMember,User
    from services.auth import create_access_token

    test_project.task_type='caption'
    ids=[UUID(f'cccccccc-0000-4000-8000-{i+1:012x}') for i in range(5)]
    for id,label,source,status in zip(ids,['car','sam3_Car','truck','car','car'],
            ['model_crop','model_crop','model_crop','upload','model_crop'],
            ['pending','pending','pending','pending','approved']):
        test_db.add(Asset(id=id,project_id=test_project.id,original_name=f'{id}.jpg',blob_path='fixture.jpg',
            content_hash=str(id),file_size=1,source_type=source,created_at=datetime(2026,11,12),
            device_info={'crop':{'box':{'label':label}}}))
        await test_db.flush()
        test_db.add(Annotation(asset_id=id,version=1,is_latest=True,review_status=status,
            annotation_data={'description':'裁剪图'}))
    await test_db.commit()

    filters=dict(crop_label='car',review_status='pending',annotation_kind='image')
    listing=client.get('/api/assets',headers=auth_headers,
        params={**filters,'project_id':str(test_project.id),'scope':'annotation','page':2,'page_size':1})
    assert listing.status_code==200 and listing.headers.get('X-Asset-Crop-Label-Filter')=='1'
    assert listing.json()['total']==2 and listing.json()['items'][0]['id']==str(ids[0])
    neighbors=client.get(f'/api/assets/{ids[1]}/neighbors',headers=auth_headers,params=filters)
    assert neighbors.headers.get('X-Asset-Crop-Label-Filter')=='1'
    assert neighbors.json()==dict(position=1,total=2,previous_id=None,next_id=str(ids[0]),matched=True)
    outside=client.get(f'/api/assets/{ids[2]}/neighbors',headers=auth_headers,params={'crop_label':'sam3_car'})
    assert outside.json()==dict(position=0,total=3,previous_id=str(ids[4]),next_id=str(ids[1]),matched=False)
    combined={**filters,'crop_label':['car','truck','sam3_car']}
    listing=client.get('/api/assets',headers=auth_headers,
        params={**combined,'project_id':str(test_project.id),'scope':'annotation'})
    assert [row['id'] for row in listing.json()['items']]==[str(id) for id in ids[2::-1]]
    neighbors=client.get(f'/api/assets/{ids[2]}/neighbors',headers=auth_headers,params=combined)
    assert neighbors.json()==dict(position=1,total=3,previous_id=None,next_id=str(ids[1]),matched=True)
    assert client.get(f'/api/assets/{ids[2]}/neighbors',headers=auth_headers,
        params={**combined,'crop_label':['car','']}).status_code==422
    member=User(tenant_id=test_project.tenant_id,username='crop-reviewer',email='crop-reviewer@fixture.test',
        role='user',is_active=True,password_hash='unused')
    test_db.add(member)
    await test_db.commit()
    headers={'Authorization':'Bearer '+create_access_token({'user_id':member.id})}
    path=f'/api/projects/{test_project.id}/crop-labels'
    assert client.get(path,headers=headers).status_code==404
    test_db.add(ProjectMember(project_id=test_project.id,user_id=member.id))
    await test_db.commit()
    assert client.get(path,headers=headers).json()==['car','sam3_Car','truck']


@pytest.mark.asyncio
async def test_review_filter_respects_crop_scope_and_current_review_changes(client,auth_headers,test_db,test_project,test_asset):
    from models import Annotation
    test_project.label_schema={'annotation_scope':'crops','labels':['person']}
    crop=Asset(project_id=test_project.id,original_name='crop.jpg',blob_path='crop.jpg',content_hash='crop',file_size=1,width=64,height=48,source_type='model_crop')
    test_db.add(crop);await test_db.flush()
    rows=[]
    for asset in (test_asset,crop):
        row=Annotation(asset_id=asset.id,version=1,is_latest=True,review_status='pending',annotation_data={'boxes':[]})
        test_db.add(row);rows.append(row)
    await test_db.commit()
    query=dict(project_id=str(test_project.id),scope='annotation',review_status='pending')
    page=client.get('/api/assets',headers=auth_headers,params=query).json()
    assert page['total']==1 and page['items'][0]['id']==str(crop.id)
    assert client.get('/api/assets/'+str(test_asset.id)+'/neighbors',headers=auth_headers,params={'review_status':'pending'}).status_code==409
    assert client.post('/api/annotations/'+str(rows[1].id)+'/review',headers=auth_headers,json={'approved':True}).status_code==200
    neighbor=client.get('/api/assets/'+str(crop.id)+'/neighbors',headers=auth_headers,params={'review_status':'pending'}).json()
    assert neighbor==dict(position=0,total=0,previous_id=None,next_id=None,matched=False)


@pytest.mark.asyncio
async def test_filename_search_filters_all_pages_selection_and_source(client,auth_headers,test_db,test_project):
    names=['Fire_cam_01.JPG','fire_cam_02.jpg','fireXcam_03.jpg','烟火%_现场.jpg','烟火XX现场.jpg']
    ids=[]
    for index,name in enumerate(names):
        asset=Asset(project_id=test_project.id,original_name=name,blob_path='test.jpg',content_hash=str(index),
            file_size=1,source_type='model_crop' if index==1 else 'upload',created_at=datetime(2026,10,15))
        test_db.add(asset);await test_db.flush();ids.append(str(asset.id))
    other=Project(tenant_id=test_project.tenant_id,project_name='other',task_type='detection')
    test_db.add(other);await test_db.flush()
    test_db.add(Asset(project_id=other.id,original_name=names[0],blob_path='other.jpg',content_hash='other',file_size=1,source_type='upload'))
    await test_db.commit()
    query=dict(project_id=str(test_project.id),q=' FIRE_CAM_ ',page_size=1)
    response=client.get('/api/assets',headers=auth_headers,params=query)
    assert response.status_code==200,response.text
    assert response.headers['X-Asset-Filename-Filter']=='1'
    assert response.json()['total']==2
    first=response.json()['items'][0]['id']
    second=client.get('/api/assets',headers=auth_headers,params={**query,'page':2}).json()['items'][0]['id']
    assert {first,second}==set(ids[:2])
    selected=client.get('/api/assets/selection',headers=auth_headers,params=query)
    assert selected.headers['X-Asset-Filename-Filter']=='1'
    assert selected.json()['asset_ids']==[first,second]
    for kind,expected in [('originals',[ids[0]]),('crops',[ids[1]])]:
        page=client.get('/api/assets',headers=auth_headers,params={**query,'image_kind':kind}).json()
        assert page['total']==1 and [row['id'] for row in page['items']]==expected
    literal=client.get('/api/assets',headers=auth_headers,params={**query,'q':'%_'}).json()
    assert literal['total']==1 and literal['items'][0]['id']==ids[3]
    assert client.get('/api/assets',headers=auth_headers,params={**query,'q':'not-found'}).json()['total']==0
    assert client.get('/api/assets',headers=auth_headers,params={**query,'q':'  '}).json()['total']==5
    assert client.get('/api/assets',headers=auth_headers,params={**query,'q':'x'*256}).status_code==422


@pytest.mark.asyncio
async def test_label_filter_uses_latest_annotation_for_list_selection_and_neighbors(client,auth_headers,test_db,test_project):
    from models import Annotation
    ids=[UUID(f'bbbbbbbb-0000-4000-8000-{i+1:012x}') for i in range(5)]
    test_project.label_schema={'labels':['fire','smoke','star']}
    for id in ids:
        test_db.add(Asset(id=id,project_id=test_project.id,original_name=f'{id}.jpg',blob_path='test.jpg',
            content_hash=str(id),file_size=1,source_type='upload',created_at=datetime(2026,10,15)))
    await test_db.flush()
    for index,label in [(0,'fire'),(1,'smoke'),(2,'fire')]:
        test_db.add(Annotation(asset_id=ids[index],annotation_data={'boxes':[{'label':label}]},version=1,is_latest=True))
    test_db.add_all([Annotation(asset_id=ids[3],annotation_data={'boxes':[{'label':'fire'}]},version=1,is_latest=False),
        Annotation(asset_id=ids[3],annotation_data={'boxes':[{'label':'smoke'}]},version=2,is_latest=True),
        Annotation(asset_id=ids[4],annotation_data={'boxes':[]},version=1,is_latest=True)])
    await test_db.commit()
    query=dict(project_id=str(test_project.id),scope='annotation',label='fire',page_size=1)
    response=client.get('/api/assets',headers=auth_headers,params=query)
    assert response.headers['X-Annotation-Label-Filter']=='1'
    page=response.json()
    assert page['total']==2 and page['items'][0]['id']==str(ids[2]),page
    page2=client.get('/api/assets',headers=auth_headers,params={**query,'page':2}).json()
    assert page2['items'][0]['id']==str(ids[0])
    selected=client.get('/api/assets/selection',headers=auth_headers,params=query).json()
    assert selected['asset_ids']==[str(ids[2]),str(ids[0])]
    neighbors=client.get('/api/assets/'+str(ids[2])+'/neighbors',headers=auth_headers,params={'label':'fire'}).json()
    assert neighbors==dict(position=1,total=2,previous_id=None,next_id=str(ids[0]))
    outside=client.get('/api/assets/'+str(ids[1])+'/neighbors',headers=auth_headers,params={'label':'fire'})
    assert outside.status_code==200,outside.text
    assert outside.json()==dict(position=0,total=2,previous_id=str(ids[2]),next_id=str(ids[0]),matched=False)
    empty=client.get('/api/assets/'+str(ids[1])+'/neighbors',headers=auth_headers,params={'label':'star'})
    assert empty.status_code==200 and empty.json()==dict(position=0,total=0,previous_id=None,next_id=None,matched=False)
    assert client.get('/api/assets',headers=auth_headers,params={**query,'label':'star'}).json()['total']==0
    assert client.get('/api/assets',headers=auth_headers,params={k:v for k,v in query.items() if k!='label'}).json()['total']==5
    latest=await test_db.scalar(select(Annotation).where(Annotation.asset_id==ids[2],Annotation.is_latest.is_(True)))
    latest.is_latest=False
    test_db.add(Annotation(asset_id=ids[2],annotation_data={'boxes':[]},version=2,is_latest=True))
    await test_db.commit()
    after_save=client.get('/api/assets/'+str(ids[2])+'/neighbors',headers=auth_headers,params={'label':'fire'})
    assert after_save.status_code==200 and after_save.json()==dict(position=0,total=1,previous_id=None,next_id=str(ids[0]),matched=False)


@pytest.mark.asyncio
async def test_tied_asset_paging_and_neighbors(client,auth_headers,test_db,test_project):
    ids=[UUID(f'aaaaaaaa-0000-4000-8000-{i+1:012x}') for i in range(205)]
    for id in ids:
        test_db.add(Asset(id=id,project_id=test_project.id,original_name=f'{id}.jpg',blob_path='test.jpg',
            content_hash=str(id),file_size=1,source_type='upload',created_at=datetime(2026,10,15)))
    test_db.add(Tenant(id=99,tenant_name='foreign'));await test_db.flush()
    foreign=Project(tenant_id=99,project_name='foreign',task_type='detection');test_db.add(foreign);await test_db.flush()
    foreign_asset=Asset(project_id=foreign.id,original_name='foreign.jpg',blob_path='foreign.jpg',
        content_hash='foreign',file_size=1,source_type='upload');test_db.add(foreign_asset);await test_db.flush()
    foreign_id=str(foreign_asset.id);await test_db.commit()
    actual=[]
    for page in range(1,4):
        result=client.get('/api/assets',headers=auth_headers,params={'project_id':str(test_project.id),'page':page,'page_size':100})
        assert result.status_code==200,result.text
        actual.extend(item['id'] for item in result.json()['items'])
    assert actual==list(map(str,reversed(ids)))
    for index in (0,99,100,204):
        response=client.get(f'/api/assets/{actual[index]}/neighbors',headers=auth_headers)
        assert response.status_code==200,response.text
        assert response.json()=={'position':index+1,'total':205,
            'previous_id':actual[index-1] if index else None,'next_id':actual[index+1] if index<204 else None}
    assert client.get(f'/api/assets/{actual[0]}/neighbors').status_code==401
    for id in (str(uuid4()),foreign_id):
        assert client.get(f'/api/assets/{id}/neighbors',headers=auth_headers).status_code==404


@pytest.mark.asyncio
async def test_project_collection_filter_keeps_list_and_navigation_in_one_group(client,auth_headers,test_db,test_project):
    from models.image import LibraryImage
    from models.image_collection import ImageCollection,ImageCollectionMember
    first=ImageCollection(tenant_id=test_project.tenant_id,name='第一批')
    second=ImageCollection(tenant_id=test_project.tenant_id,name='第二批')
    unused=ImageCollection(tenant_id=test_project.tenant_id,name='其他项目')
    test_db.add_all([first,second,unused]);await test_db.flush()
    test_db.add(Tenant(id=99,tenant_name='other-collection-tenant'));await test_db.flush()
    foreign=ImageCollection(tenant_id=99,name='不可见图片集');test_db.add(foreign);await test_db.flush()
    images=[LibraryImage(tenant_id=test_project.tenant_id,original_name=f'{i}.jpg',blob_path=f'{i}.jpg',
        content_hash=f'collection-{i}',file_size=1,source_type='upload') for i in range(3)]
    test_db.add_all(images);await test_db.flush()
    assets=[Asset(id=UUID(f'dddddddd-0000-4000-8000-{[1,3,2][i]:012x}'),project_id=test_project.id,image_id=image.id,original_name=image.original_name,
        blob_path=image.blob_path,content_hash=image.content_hash,file_size=1,source_type='upload',
        created_at=datetime(2026,10,15)) for i,image in enumerate(images)]
    test_db.add_all(assets)
    test_db.add_all([ImageCollectionMember(collection_id=first.id,image_id=images[0].id),
        ImageCollectionMember(collection_id=first.id,image_id=images[1].id),
        ImageCollectionMember(collection_id=second.id,image_id=images[1].id),
        ImageCollectionMember(collection_id=second.id,image_id=images[2].id),
        ImageCollectionMember(collection_id=foreign.id,image_id=images[0].id)])
    await test_db.commit()
    groups=client.get('/api/assets/collections',headers=auth_headers,params={'project_id':str(test_project.id)})
    assert groups.status_code==200,groups.text
    assert {row['id'] for row in groups.json()}=={str(first.id),str(second.id)}
    params={'project_id':str(test_project.id),'scope':'annotation','collection_id':str(first.id),'page_size':1}
    page=client.get('/api/assets',headers=auth_headers,params=params)
    assert page.status_code==200,page.text
    assert page.headers['X-Asset-Collection-Filter']=='1' and page.json()['total']==2
    assert page.json()['items'][0]['id']==str(assets[1].id)
    assert client.get('/api/assets',headers=auth_headers,params={**params,'page':2}).json()['items'][0]['id']==str(assets[0].id)
    neighbor=client.get(f'/api/assets/{assets[1].id}/neighbors',headers=auth_headers,params={'collection_id':str(first.id)})
    assert neighbor.headers['X-Asset-Collection-Filter']=='1'
    assert neighbor.json()==dict(position=1,total=2,previous_id=None,next_id=str(assets[0].id),matched=True)
    outside=client.get(f'/api/assets/{assets[2].id}/neighbors',headers=auth_headers,params={'collection_id':str(first.id)})
    assert outside.json()==dict(position=0,total=2,previous_id=str(assets[1].id),next_id=str(assets[0].id),matched=False)
    assert client.get('/api/assets',headers=auth_headers,params={**params,'collection_id':str(foreign.id)}).json()['total']==0
    selection=client.get('/api/assets/selection',headers=auth_headers,params=params)
    assert selection.status_code==200,selection.text
    assert selection.headers['X-Asset-Collection-Filter']=='1'
    assert selection.json()['asset_ids']==[str(assets[1].id),str(assets[0].id)]
    assert client.get('/api/assets/selection',headers=auth_headers,params={**params,'collection_id':str(foreign.id)}).json()['asset_ids']==[]
    assert client.get('/api/assets/collections',headers=auth_headers,params={'project_id':str(uuid4())}).status_code==404
