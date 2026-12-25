from uuid import uuid4
import asyncio
import httpx
import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import inspect,text,insert,select
from sqlalchemy.ext.asyncio import create_async_engine
from models import Annotation,Asset,Base,Project,ProjectWorkItem
from tests.test_database_closeout_postgres import assert_historical_table, isolated_pg, pre_013
from tests.test_project_work import work_env


@pytest_asyncio.fixture
async def test_engine(isolated_pg):
    engine=create_async_engine(isolated_pg[0].url.set(drivername='postgresql+asyncpg'))
    tables=[Base.metadata.tables[name] for name in ('tenants','users','projects','project_members',
        'images','assets','annotations','annotation_events')]
    async with engine.begin() as connection:
        await connection.run_sync(lambda db:Base.metadata.create_all(db,tables=tables))
    yield engine
    await engine.dispose()


def test_021_adds_project_work_and_keeps_existing_data(isolated_pg):
    engine,config=isolated_pg
    project=pre_013(engine,config);command.upgrade(config,'020')
    with engine.connect() as db:
        before=db.execute(text('SELECT id,project_name,task_type FROM projects')).all()
    command.upgrade(config,'021')
    with engine.begin() as db:
        inspector=inspect(db)
        assert_historical_table(inspector, 'project_work_jobs',
            'id project_id user_id operation model options created_at', {'ix_project_work_jobs_project_id'}, 2)
        assert_historical_table(inspector, 'project_work_items',
            'id job_id asset_id content_hash base_version status attempt result error',
            {'ix_project_work_items_job_id', 'ix_project_work_claim'}, 2, {'uq_project_work_asset'})
        assert_historical_table(inspector, 'match_queries',
            'id project_id query space hits version created_at', {'ix_match_queries_project_id'}, 1)
        assert db.execute(text('SELECT id,project_name,task_type FROM projects')).all()==before
        for task in ['caption','vector']:
            db.execute(insert(Project).values(id=uuid4(),tenant_id=1,project_name=task,task_type=task))
        assert db.scalar(text('SELECT version_num FROM alembic_version'))=='021'


@pytest.mark.asyncio
@pytest.mark.parametrize('whole_workflow',[False,True])
async def test_cancel_while_crop_and_caption_commit(work_env,monkeypatch,whole_workflow):
    from schemas.project_work import WorkflowCreate
    from services import project_work,project_workflow
    env=work_env
    env.project.task_type='caption';await env.db.commit()
    upstream,downstream=await project_workflow.create(env.db,env.project,WorkflowCreate(steps=[
        dict(operation='crop',model_id=env.models[0].id),
        dict(operation='caption',model_id=env.models[1].id),
    ]),env.user.id)
    asset=Asset(project_id=env.project.id,source_type='model_crop',original_name='caption.png',
        blob_path='caption.png',content_hash='caption-input',file_size=1,width=8,height=8)
    env.db.add(asset);await env.db.flush()
    item=ProjectWorkItem(job_id=downstream.id,asset_id=asset.id,content_hash=asset.content_hash,status='running',attempt=1)
    env.db.add(item);await env.db.commit()

    forwarding=asyncio.Event();caption_saving=asyncio.Event();release=asyncio.Event()
    forward,save=project_workflow.forward,project_work.save_annotation
    async def hold_forward(*args):
        forwarding.set()
        await release.wait()
        return await forward(*args)
    async def track_save(*args,**kwargs):
        if kwargs.get('kind')=='image':caption_saving.set()
        return await save(*args,**kwargs)
    async def detect(*args,**kwargs):
        return {'boxes':[dict(label='person',x=0,y=0,width=8,height=8)]}
    monkeypatch.setattr(project_workflow,'forward',hold_forward)
    monkeypatch.setattr(project_work,'save_annotation',track_save)
    monkeypatch.setattr(project_work,'infer',detect)

    pid=asyncio.get_running_loop().create_future()
    async def cancel():
        async with env.sessions() as db:
            pid.set_result(await db.scalar(text('SELECT pg_backend_pid()')))
            if whole_workflow:
                return await project_workflow.cancel(db,env.project,upstream.id)
            return await project_work.action_job(db,env.project,downstream.id,'cancel')
    async def wait_for_cancel_lock():
        backend_pid=await pid
        while True:
            async with env.sessions() as db:
                if await db.scalar(text("SELECT wait_event_type='Lock' FROM pg_stat_activity WHERE pid=:pid"),{'pid':backend_pid}):
                    return
            await asyncio.sleep(.02)

    work=dict(item_id=item.id,job_id=downstream.id,asset_id=asset.id,attempt=1,project_id=env.project.id,
        content_hash=asset.content_hash,operation='caption',options=downstream.options,model=downstream.model,
        user_id=env.user.id,base_version=0,review_state=project_work.review_state(None))
    async with httpx.AsyncClient() as client:
        tasks=[asyncio.create_task(project_work.process_one(env.sessions,client))]
        try:
            await asyncio.wait_for(forwarding.wait(),5)
            tasks.append(asyncio.create_task(project_work.finish(env.sessions,work,{'description':'已完成'},None)))
            await asyncio.wait_for(caption_saving.wait(),5)
            tasks.append(asyncio.create_task(cancel()))
            await asyncio.wait_for(wait_for_cancel_lock(),5)
            release.set()
            _,_,cancelled=await asyncio.wait_for(asyncio.gather(*tasks),10)
        finally:
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    assert cancelled=={'changed_count':1}
    async with env.sessions() as db:
        items=(await db.scalars(select(ProjectWorkItem).where(ProjectWorkItem.job_id==downstream.id))).all()
        assert sorted(row.status for row in items)==['cancelled','completed']
        annotation=await db.scalar(select(Annotation).where(Annotation.asset_id==asset.id))
        assert annotation.annotation_data['description']=='已完成'
        states=(await db.scalars(select(ProjectWorkItem.status).where(ProjectWorkItem.job_id==upstream.id))).all()
        assert states==['completed']


@pytest.mark.asyncio
async def test_workflow_source_output_counts_postgres(work_env):
    from models import ProjectWorkJob
    from services.project_workflow import input_sources
    env=work_env
    workflow=uuid4()
    jobs=[]
    for i,op in enumerate(('crop','img_filter','preannotate','ai_review','script')):
        job=ProjectWorkJob(project_id=env.project.id,id=workflow if not i else uuid4(),user_id=env.user.id,
            operation=op,model={'config':{'labels':['person']}},
            options={'workflow_id':str(workflow),'workflow_step':i,'workflow_name':'安全帽优化','workflow_streaming':True})
        env.db.add(job)
        jobs.append(job)
    await env.db.flush()
    for job in jobs:
        data={'asset_ids':[str(env.asset.id),str(env.asset.id),str(uuid4())]} if job.operation in ('crop','script') else {'passed':True}
        env.db.add(ProjectWorkItem(job_id=job.id,asset_id=env.asset.id,content_hash='fixture',status='completed',result=data))
    await env.db.commit()
    result=await input_sources(env.db,env.project,1,'安全帽',jobs[1].id)
    assert [r['output_count'] for r in result['items']]==[1]*5
    assert result['selected']['operation']=='img_filter' and not result['selected']['disabled_reason']
