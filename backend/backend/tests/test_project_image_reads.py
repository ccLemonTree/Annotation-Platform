from uuid import UUID, uuid4

import pytest
from sqlalchemy import event

from models import Annotation, Asset, ImageCollection, ImageCollectionMember, LibraryImage
from services.image_library import attach_workflow_crops


@pytest.mark.asyncio
async def test_annotation_summary_filtered_paging_and_stale_anchor(client, auth_headers, test_db, test_project, test_engine):
    from datetime import datetime
    from sqlalchemy import select
    pid=test_project.id
    for index in range(9):
        asset=Asset(id=uuid4(),project_id=pid,original_name=f'Example-{index}.jpg',
            blob_path='x',content_hash=str(index),file_size=1,source_type='upload')
        test_db.add(asset)
        await test_db.flush()
        test_db.add(Annotation(project_id=pid,asset_id=asset.id,version=1+(index==1),
            created_at=datetime(2026,1,1+(index==2)),annotation_source='auto',review_status='pending',
            annotation_data={'boxes':[{'label':'car' if index<8 else 'bike','payload':'x'*1024}]}))
    test_project.total_assets=9
    await test_db.commit()
    params={'scope':'annotation','project_id':str(pid),'review_status':'pending','label':'car','q':'ExAmPlE'}
    def read(**kw):
        response=client.get('/api/annotations',headers=auth_headers,params={**params,**kw})
        assert response.status_code==200,response.text
        return response.json()
    full=read()
    assert len(full['items'])==8 and full['items'][0]['annotation_data']['boxes'][0]['payload']=='x'*1024
    counts=[]
    def record(conn,cursor,sql,*args):
        if 'count(' in sql.lower() and 'FROM annotations' in sql:counts.append(sql)
    event.listen(test_engine.sync_engine,'before_cursor_execute',record)
    try:
        options={'summary_only':True,'page_size':2}
        rows=[]
        for page in range(1,5):
            result=read(**options,page=page,after_id=rows[-1]['id']) if rows else read(**options)
            assert result['total']==8
            rows.extend(result['items'])
        assert [r['id'] for r in rows]==[r['id'] for r in full['items']]
        assert all(r['annotation_data']=={'box_count':1} for r in rows)
        assert len(counts)==1
        assert read(**options,page=4,after_id=str(uuid4()))['items']==rows[-2:]
        assert read(**options,label='bike')['total']==1
        current=await test_db.scalar(select(Annotation).where(Annotation.asset_id==UUID(rows[1]['asset_id'])))
        current.review_status='approved'
        await test_db.commit()
        updated=read(**options,page=2,after_id=rows[1]['id'])
        assert updated['total']==7 and updated['items']==rows[3:5]
        assert read(**options,page=4)['items']==rows[-1:]
        assert read(**options,page=5)['items']==[]
    finally:
        event.remove(test_engine.sync_engine,'before_cursor_execute',record)


@pytest.mark.asyncio
async def test_asset_totals_reuse_count_and_follow_committed_writes(
    client, auth_headers, test_engine, test_db, test_project, test_asset, mock_image_data,
):
    params = {'project_id': str(test_project.id), 'page_size': 1}
    counts = []

    def record_count(conn, cursor, sql, params, context, executemany):
        if 'count(' in sql.lower() and 'FROM assets' in sql:
            counts.append(sql)

    def read(**query):
        response = client.get('/api/assets', headers=auth_headers, params={**params, **query})
        assert response.status_code == 200, response.text
        return response.json()['total']

    event.listen(test_engine.sync_engine, 'before_cursor_execute', record_count)
    try:
        assert read() == read(page=2) == 1
        assert len(counts) == 1
        assert read(q='not found') == 0
        uploaded = client.post('/api/assets/upload', params={'project_id': params['project_id']},
            files={'file': ('second.jpg', mock_image_data, 'image/jpeg')}, headers=auth_headers)
        assert uploaded.status_code == 201, uploaded.text
        assert read() == read(image_kind='originals') == 2
        assert client.delete(f'/api/assets/{test_asset.id}', headers=auth_headers).status_code == 204
        assert read() == read(image_kind='originals') == 1
        crop = Asset(original_name='crop.jpg', blob_path='crop.jpg', content_hash='crop',
            file_size=1, source_type='model_crop')
        await attach_workflow_crops(test_db, test_project.id, test_project.tenant_id, [crop])
        await test_db.commit()
        assert read() == 2
        assert read(image_kind='crops') == read(image_kind='originals') == 1
    finally:
        event.remove(test_engine.sync_engine, 'before_cursor_execute', record_count)


@pytest.mark.asyncio
async def test_asset_total_expires_for_writes_outside_project_counter(
    client, auth_headers, test_db, test_project, test_asset, monkeypatch,
):
    from api import asset_routes

    clock = 100
    monkeypatch.setattr(asset_routes, 'monotonic', lambda: clock)
    query = {'project_id': str(test_project.id), 'page_size': 1}
    assert client.get('/api/assets', headers=auth_headers, params=query).json()['total'] == 1
    test_db.add(Asset(project_id=test_project.id, original_name='raw.jpg', blob_path='raw.jpg',
        content_hash='raw', file_size=1, source_type='upload'))
    await test_db.commit()
    clock += asset_routes.ASSET_TOTAL_TTL + 1
    assert client.get('/api/assets', headers=auth_headers, params=query).json()['total'] == 2


@pytest.mark.asyncio
async def test_project_collection_lookup_starts_from_project_assets(
    client, auth_headers, test_engine, test_db, test_project,
):
    queries = []

    def capture_collections(conn, cursor, sql, params, context, executemany):
        if 'FROM image_collections' in sql:
            queries.append((sql, params))

    event.listen(test_engine.sync_engine, 'before_cursor_execute', capture_collections)
    try:
        result = client.get('/api/assets/collections', headers=auth_headers,
            params={'project_id': str(test_project.id)})
    finally:
        event.remove(test_engine.sync_engine, 'before_cursor_execute', capture_collections)
    assert result.status_code == 200, result.text
    assert result.json() == []
    ((sql, params),) = queries
    connection = await test_db.connection()
    plan = (await connection.exec_driver_sql(f'EXPLAIN QUERY PLAN {sql}', params)).all()
    scans = [row[-1] for row in plan]
    assert all('CORRELATED' not in scan for scan in scans), scans
    assert any('ix_assets_project_image (project_id=' in scan for scan in scans), scans


@pytest.mark.asyncio
async def test_project_collections_keep_both_legacy_crop_root_ids(client, auth_headers, test_db, test_project):
    test_project.label_schema = {'annotation_scope': 'crops'}
    groups = [ImageCollection(tenant_id=test_project.tenant_id, name=name)
        for name in ('image', 'asset', 'direct', 'unrelated')]
    images = [LibraryImage(tenant_id=test_project.tenant_id, original_name='x.jpg', blob_path='x.jpg',
        content_hash=str(uuid4()), file_size=1, source_type='upload') for _ in groups]
    test_db.add_all([*groups, *images])
    await test_db.flush()
    root = Asset(id=uuid4(), project_id=test_project.id, image_id=images[1].id, original_name='root.jpg',
        blob_path='root.jpg', content_hash='root', file_size=1, source_type='upload')
    test_db.add_all([root, *(ImageCollectionMember(collection_id=group.id, image_id=image.id)
        for group, image in zip(groups, images, strict=True))])
    for parent in (str(images[0].id), root.id.hex, 'invalid-parent'):
        test_db.add(Asset(project_id=test_project.id, image_id=images[2].id,
            original_name='crop.jpg', blob_path='crop.jpg', content_hash=parent, file_size=1,
            source_type='model_crop', device_info={'parent_image_id': parent}))
    await test_db.commit()
    for include, names in [(False, ['direct']), (True, ['asset', 'direct', 'image'])]:
        result = client.get('/api/assets/collections', headers=auth_headers,
            params={'project_id': str(test_project.id), 'include_source_collections': include})
        assert result.status_code == 200, result.text
        assert [row['name'] for row in result.json()] == names


@pytest.mark.asyncio
async def test_project_platform_options_scan_assets_once(client, auth_headers, test_engine, test_db, test_project):
    for index, info in enumerate([
        {'platform_name': 'primary', 'sources': [{'plat_id': 'legacy'}, {'platform_name': ''}]},
        {'platform_name': '', 'plat_id': 'direct-fallback', 'sources': [{'platform_name': 'primary'}]},
        {'sources': [{'platform_name': ''}]},
    ]):
        test_db.add(Asset(project_id=test_project.id, original_name='x.jpg', blob_path='x.jpg',
            content_hash=str(index), file_size=1, source_type='upload', device_info=info))
    await test_db.commit()
    asset_reads = []

    def record_assets(conn, cursor, sql, params, context, executemany):
        asset_reads.append(sql.count('FROM assets'))

    event.listen(test_engine.sync_engine, 'before_cursor_execute', record_assets)
    try:
        result = client.get('/api/images/source-platforms', headers=auth_headers,
            params={'project_id': str(test_project.id)})
    finally:
        event.remove(test_engine.sync_engine, 'before_cursor_execute', record_assets)
    assert result.status_code == 200, result.text
    assert result.json() == ['direct-fallback', 'legacy', 'primary', '@upload']
    assert sum(asset_reads) == 1


@pytest.mark.asyncio
async def test_display_counts_merge_concurrent_reads_and_expire(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from services import project_read_counts as reads

    project = SimpleNamespace(id=uuid4(), tenant_id=1, updated_at=None, total_assets=2,
                              annotated_count=1, reviewed_count=0, task_type='detection', label_schema={})
    clock = 100
    monkeypatch.setattr(reads, 'monotonic', lambda: clock)
    calls = []
    async def execute(stmt):
        calls.append(stmt)
        await asyncio.sleep(0)
        return SimpleNamespace(one=lambda: (len(calls),))
    db = SimpleNamespace(get_bind=lambda: 'test', execute=execute)
    def query(role='admin'):
        return reads.project_counts(db,project,('stats',role,None,'all'),'count')
    assert await asyncio.gather(*(query() for _ in range(10))) == [(1,)] * 10
    assert await query('annotator') == (2,)
    assert await query() == (1,)
    project.reviewed_count += 1
    assert await query() == (3,)
    clock += 6
    assert await query() == (4,)
