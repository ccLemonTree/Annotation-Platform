"""Isolated PostgreSQL analytics regression and optional large synthetic benchmark."""
import asyncio
from datetime import datetime
from time import perf_counter
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from sqlalchemy import insert, inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from models import Annotation, Asset, Project, Tenant, User
from schemas.analytics import AnalyticsRange
from services.annotation_analytics import annotation_analytics
from tests.test_database_closeout_postgres import bootstrap_module, isolated_pg


def test_platform_analytics_postgres(isolated_pg):
    engine, config = isolated_pg
    project_id = uuid4()
    count = 12400
    with engine.begin() as conn:
        bootstrap_module().bootstrap_database(conn)
        conn.execute(insert(Tenant).values(id=1, tenant_name='fixture'))
        conn.execute(insert(Project).values(id=project_id, tenant_id=1, project_name='fixture', task_type='detection'))
        conn.execute(insert(User).values(id=1, tenant_id=1, username='fixture', email='test@example.invalid',
                                        role='admin', password_hash='unused'))
    command.downgrade(config, '064')
    command.upgrade(config, '065')
    assert 'ix_ann_events_created' in {x['name'] for x in inspect(engine).get_indexes('annotation_events')}
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO annotation_events(id,project_id,asset_id,user_id,action,detail,created_at)
            SELECT gen_random_uuid(),:pid,gen_random_uuid(),1,
                CASE WHEN i<=:n-100 THEN 'create' ELSE 'approve' END,
                jsonb_build_object('source', CASE WHEN i<=:n-100 THEN 'auto' ELSE 'manual' END,
                                   'annotation_id',gen_random_uuid(), 'annotation_data',repeat('a',400)),
                CASE WHEN i<=:n-100 THEN timestamp '2026-11-01' ELSE timestamp '2026-12-15' END
            FROM generate_series(1,:n) i
        """),dict(n=count,pid=project_id))
        conn.execute(text('ANALYZE annotation_events'))
        for data in ({'labels':['person']}, {'boxes':None}, {'boxes':[]}, {'boxes':[{'label':'smoke'}]}):
            asset_id = uuid4()
            conn.execute(insert(Asset).values(id=asset_id,project_id=project_id,original_name='fixture.jpg',
                blob_path='fixture.jpg',content_hash=str(asset_id),file_size=1,source_type='upload'))
            conn.execute(insert(Annotation).values(asset_id=asset_id,project_id=project_id,version=1,is_latest=True,
                annotation_data=data,annotation_source='auto',review_status='approved'))

    async def check():
        async_engine = create_async_engine(engine.url.set(drivername='postgresql+asyncpg'))
        actor = SimpleNamespace(tenant_id=1)
        try:
            async with async_sessionmaker(async_engine)() as db:
                for start in [datetime(2026,12,14), None]:
                    then = perf_counter()
                    result = await annotation_analytics(db,actor,None,AnalyticsRange.model_construct(start=start,end=None),'workload')
                    print('events', count, 'from', start, 'seconds', round(perf_counter()-then,3))
                    assert result['workload']['human_review_events']==100
                    assert result['workload']['automatic_annotation_events']==(0 if start else count-100)
                quality=await annotation_analytics(db,actor,project_id,AnalyticsRange(),'quality')
                assert quality['quality']['total']==4
                assert quality['quality']['negative_samples']==1
                assert quality['quality']['categories']==[{'label':'smoke','boxes':1,'assets':1}]
        finally:
            await async_engine.dispose()
    asyncio.run(check())
