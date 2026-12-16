import httpx
import pytest
from sqlalchemy import select
from models import Annotation, Asset
from schemas.project_work import WorkflowCreate, WorkflowStep, WorkflowDryRunRequest
from services import project_work as work, project_workflow, workflow_dry_run
from tests.test_project_work import work_env
from tests.test_workflow_ai_assistant import assistant


def test_mapping_geometry():
    box = dict(label='helmet', x=8, y=5, width=10, height=4,
               keypoints=[dict(name='tip', x=12, y=6, visibility=2)])
    region = (10, 3, 25, 20)
    (boxes, manual), = work.map_crop_boxes([box], [region], .8)
    assert manual and boxes == [dict(box, x=0, y=2, width=8,
                                    keypoints=[dict(name='tip', x=2, y=3, visibility=2)])]
    assert not work.map_crop_boxes([box], [region], .81)[0][0]
    assert not work.map_crop_boxes([box], [(14, 0, 30, 20)], .1)[0][0]
    assert all(flag for _, flag in work.map_crop_boxes([box], [(0,0,20,20),(1,1,25,25)], .8))
    assert box['keypoints'][0]['x'] == 12
    for options in [dict(operation='crop', min_box_retention=1.2), dict(operation='detect', inherit_boxes=True)]:
        with pytest.raises(ValueError):
            WorkflowStep.model_validate(options, context={'ai_draft':True})


@pytest.mark.asyncio
async def test_inherit_crop(work_env, monkeypatch):
    s = work_env
    s.project.task_type = 'detection'
    s.project.label_schema = {'labels':['helmet'], 'annotation_scope':'crops'}
    source = dict(label='helmet', x=3, y=2, width=2, height=2)
    s.db.add(Annotation(asset_id=s.asset.id, version=1, is_latest=True, annotation_data={'boxes':[source]}))
    await s.db.commit()
    async def detect(*args, **kwargs):
        return {'boxes':[dict(label='person', x=x, y=1, width=5, height=7) for x in (2, 10)]}
    monkeypatch.setattr(work, 'infer', detect)
    monkeypatch.setattr(workflow_dry_run, 'infer', detect)
    steps = [dict(operation='crop', model_id=s.models[0].id, expansion=0, inherit_boxes=True)]
    report = await workflow_dry_run.run_dry_run(s.db, s.project, WorkflowDryRunRequest(steps=steps))
    assert '映射 1 个框' in report['nodes'][0]['items'][0]['reason']
    assert len((await s.db.scalars(select(Asset))).all()) == 1
    await s.db.refresh(s.user)
    await s.db.refresh(s.asset)
    await s.db.refresh(s.project)
    for run in range(2):
        await project_workflow.create(s.db, s.project, WorkflowCreate(steps=steps), s.user.id)
        async with httpx.AsyncClient() as client:
            assert await work.process_one(s.sessions, client)
        async with s.sessions() as db:
            crops = (await db.scalars(select(Asset).where(Asset.source_type=='model_crop'))).all()
            assert len(crops) == 2, (await db.scalars(select(work.ProjectWorkItem.error))).all()
            rows = (await db.scalars(select(Annotation).where(Annotation.is_latest.is_(True)))).all()
            assert len(rows) == 2
            assert next(a for a in rows if a.asset_id==s.asset.id).annotation_data['boxes']==[source]
            mapped = next(a for a in rows if a.asset_id!=s.asset.id)
            assert mapped.annotation_data['boxes']==[dict(source,x=1+run,y=1)]
            assert mapped.review_status=='pending'
            if not run:
                child = next(a for a in crops if a.id==mapped.asset_id)
                await work.save_annotation(db, child, {'boxes':[dict(source,x=2,y=1)]}, mapped.version, s.user.id, kind='detection')
                await db.commit()
            else:
                assert mapped.annotation_source == 'manual' and mapped.version == 2


@pytest.mark.parametrize('template', [False, True])
def test_chat_maps_existing_helmet_boxes(client, assistant, template):
    pid, model, headers, replies, requests = assistant
    replies.append({'action':'apply_workflow', 'reply':'已生成切图流程', 'workflow':{
        'name':'人员切图', 'steps':[{'operation':'crop','node_key':'people', 'save_input_boxes':True},
                                  {'operation':'ai_review','node_key':'audit','model_id':model}]}})
    response = client.post('/api/workflow-templates/ai/chat' if template else f'/api/projects/{pid}/workflows/ai/chat', headers=headers, json={
        'model_id':model, 'mode':'generate', 'messages':[{'role':'user','content':
        '检测并裁剪人员，将原图已有安全帽头部框映射到切图，至少保留面积 90%，再由 AI 审核'}]})
    assert response.status_code==200, response.text
    plan = response.json()['workflow']
    assert plan['image_kind']=='originals'
    crop, audit = plan['steps']
    assert crop['inherit_boxes'] and not crop['save_input_boxes']
    assert crop['labels']==['person'] and crop['min_box_retention']==.9
    assert audit['operation']=='ai_review'
    assert 'inherit_boxes' in str(requests[0])


@pytest.mark.asyncio
async def test_overlapping_people_require_manual_review(work_env, monkeypatch):
    s = work_env
    s.project.task_type = 'detection'
    s.project.label_schema = {'labels':['head']}
    s.db.add(Annotation(asset_id=s.asset.id, version=1, is_latest=True,
                        annotation_data={'boxes':[dict(label='head',x=6,y=3,width=3,height=3)]}))
    await s.db.commit()
    async def detect(*args, **kwargs):
        return {'boxes':[dict(label='person', x=x, y=0, width=12, height=24) for x in (0, 4)]}
    monkeypatch.setattr(work, 'infer', detect)
    flow = await project_workflow.create(s.db, s.project, WorkflowCreate(steps=[
        dict(operation='crop', model_id=s.models[0].id, expansion=0, inherit_boxes=True),
        dict(operation='ai_review', model_id=s.models[1].id),
    ]), s.user.id)
    async with httpx.AsyncClient() as client:
        for _ in range(3):
            assert await work.process_one(s.sessions, client)
    async with s.sessions() as db:
        jobs = (await db.scalars(select(work.ProjectWorkItem).where(work.ProjectWorkItem.job_id==flow[1].id))).all()
        assert len(jobs)==2 and all(j.status=='completed' and '人工复核' in j.result['reason'] for j in jobs)
        assert (await db.get(type(s.project), s.project.id)).label_schema['labels']==['head']
