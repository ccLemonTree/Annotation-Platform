"""Run only against the disposable PostgreSQL fixture."""
import asyncio
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from sqlalchemy import insert, inspect
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.review_claim_routes import Queue, acquire
from models import Annotation, Asset, Project, Tenant, User
from tests.test_database_closeout_postgres import bootstrap_module, isolated_pg


def test_concurrent_claims_and_migration(isolated_pg):
    engine, config = isolated_pg
    project_id = uuid4()
    assets = [uuid4() for _ in range(4)]
    with engine.begin() as conn:
        bootstrap_module().bootstrap_database(conn)
        conn.execute(insert(Tenant).values(id=1, tenant_name='fixture'))
        conn.execute(insert(Project).values(id=project_id, tenant_id=1, project_name='fixture', task_type='detection'))
        for uid in range(1, 7):
            conn.execute(insert(User).values(id=uid, tenant_id=1, username=f'user{uid}',
                email=f'user{uid}@example.test', password_hash='unused'))
        for asset_id in assets:
            conn.execute(insert(Asset).values(id=asset_id, project_id=project_id, original_name='fixture.jpg',
                blob_path='fixture.jpg', content_hash=str(asset_id), file_size=1, source_type='upload'))
            conn.execute(insert(Annotation).values(asset_id=asset_id, project_id=project_id, version=1,
                annotation_data={'boxes': [], 'negative': True}, is_latest=True, review_status='pending'))
    command.downgrade(config, '063')
    assert not inspect(engine).has_table('review_claims')
    command.upgrade(config, '064')
    assert inspect(engine).has_table('review_claims')

    command.upgrade(config,'head')

    async def race():
        async_engine = create_async_engine(engine.url.set(drivername='postgresql+asyncpg'))
        sessions = async_sessionmaker(async_engine, expire_on_commit=False)
        async def take(uid):
            async with sessions() as db:
                return await acquire(Queue(project_id=project_id, preferred_id=assets[0]), db,
                                     SimpleNamespace(id=uid, tenant_id=1))
        try:
            results = await asyncio.gather(*(take(uid) for uid in range(1, 7)))
            assigned = [row['asset_id'] for row in results if row['asset_id']]
            assert len(assigned) == len(assets) and set(assigned) == set(assets)
        finally:
            await async_engine.dispose()
    asyncio.run(race())
