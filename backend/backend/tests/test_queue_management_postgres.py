import pytest
import pytest_asyncio
from sqlalchemy.pool import NullPool
from alembic import command
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine
from tests.test_database_closeout_postgres import isolated_pg, bootstrap_module
from tests.test_project_work import work_env
from tests.test_queue_management import (
    test_queue_management, test_opt_in_latest_claim_preserves_older_pages, test_project_cards_follow_manual_scope,
    test_json_filter_respects_manual_queue_after_late_import,
)
from tests.test_annotation_scope import test_export_summary_cache_respects_scope_and_review_changes
from tests.test_project_image_reads import test_annotation_summary_filtered_paging_and_stale_anchor
from tests.test_project_ingest import test_annotation_import_batches_preserve_versions_counters_and_errors
from tests.test_crop_deletion import test_filtered_delete_preview_rechecks_ids_edits_and_filters
from tests.test_project_workflow import test_history_details_reuse_one_aggregate_and_stay_scoped


@pytest.fixture
def migrated(isolated_pg):
    engine,config=isolated_pg
    with engine.begin() as conn:
        bootstrap_module().bootstrap_database(conn)
    command.downgrade(config,'065')
    assert not inspect(engine).has_table('queue_exclusions')
    command.upgrade(config,'066')
    assert inspect(engine).has_table('queue_exclusions')
    return engine.url


@pytest_asyncio.fixture
async def test_engine(migrated):
    db=create_async_engine(migrated.set(drivername='postgresql+asyncpg'),poolclass=NullPool)
    yield db
    await db.dispose()


@pytest.mark.asyncio
async def test_claim_prefetch_checks_batch_version_and_skips_excluded(work_env):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.review_claim_routes import Queue, acquire
    from models import Annotation, Asset, ProjectWorkItem, ProjectWorkJob
    from models.asset import QueueExclusion

    s = work_env
    job = ProjectWorkJob(id=uuid4(), project_id=s.project.id, user_id=s.user.id,
        operation='plate_ocr', model={}, options={'workflow_id':str(uuid4())})
    s.db.add(job)
    now = datetime.utcnow()
    ids = [uuid4() for _ in range(4)]
    for i, aid in enumerate(ids):
        asset = Asset(id=aid, project_id=s.project.id, original_name=f'{i}.jpg',
            content_hash=str(aid), file_size=1, blob_path='fixture', source_type='model_crop',
            created_at=now-timedelta(seconds=i))
        s.db.add(asset)
        await s.db.flush()
        ann = Annotation(id=uuid4(), asset_id=aid, annotation_data={'boxes':[]},
            version=1, is_latest=True, review_status='pending', annotation_source='auto')
        s.db.add(ann)
        s.db.add(ProjectWorkItem(job_id=job.id, asset_id=aid, content_hash=str(aid),
            status='completed', result={'annotation_id':str(uuid4() if i==1 else ann.id)}))
    s.db.add(QueueExclusion(batch_id=uuid4(), asset_id=ids[2], reason='test', user_id=s.user.id))
    await s.db.commit()
    queue = Queue(project_id=s.project.id, work_job_id=job.id, preferred_id=ids[0], preview=True)
    claim = await acquire(queue, s.db, s.user)
    assert claim['verified_job_id']==job.id and claim['asset_id']==ids[0]
    assert claim['preview_id']==ids[3]
    assert claim['history'][0].asset_id==ids[0]
