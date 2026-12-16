import httpx
from uuid import uuid4
import pytest
from sqlalchemy import select
from models import Annotation, Asset
from schemas.project_work import WorkflowCreate, WorkflowStep, WorkflowDryRunRequest
from services import project_work as work, project_workflow, workflow_dry_run
from tests.test_project_work import work_env
from tests.test_workflow_ai_assistant import assistant


@pytest.mark.asyncio
async def test_unresolved_yolo_crop(client, auth_headers, work_env, monkeypatch):
    s = work_env
    s.project.task_type = 'detection'
    s.project.label_schema = {'labels':['helmet','head'], 'annotation_scope':'crops'}
    parent_id = s.asset.id
    batch = str(uuid4())
    source = dict(label='待设置类别（YOLO 0）', yolo_class_id=0, x=3, y=2, width=2, height=2)
    assert work.map_crop_boxes([source], [], .8) == []
    s.db.add(Annotation(project_id=s.project.id, asset_id=s.asset.id, version=1, is_latest=True,
                        annotation_data={'boxes':[source], 'import_source':{'batch_id':batch}}))
    await s.db.commit()
    async def detect(*args, **kwargs):
        return {'boxes':[dict(label='person', x=2, y=1, width=5, height=7)]}
    monkeypatch.setattr(work, 'infer', detect)
    monkeypatch.setattr(workflow_dry_run, 'infer', detect)
    steps = [dict(operation='crop', model_id=s.models[0].id, expansion=0, inherit_boxes=True),
             dict(operation='ai_review', model_id=s.models[1].id)]
    pid, uid = s.project.id, s.user.id
    report = await workflow_dry_run.run_dry_run(s.db, s.project, WorkflowDryRunRequest(steps=steps))
    for node in report['nodes']:
        assert not node['error'] and 'YOLO 编号 0' in node['items'][0]['reason']
    await s.db.refresh(s.project)
    flow = await project_workflow.create(s.db, s.project, WorkflowCreate(steps=steps), uid)
    async with httpx.AsyncClient() as worker:
        for _ in steps:
            assert await work.process_one(s.sessions, worker)
    async with s.sessions() as db:
        job = await db.scalar(select(work.ProjectWorkItem).where(work.ProjectWorkItem.job_id==flow[1].id))
        assert job.status=='completed' and 'YOLO 编号 0' in job.result['reason']
        crop_id = job.asset_id
        child = await db.scalar(select(Annotation).where(Annotation.asset_id==crop_id))
        assert child.annotation_data['boxes']==[dict(source, x=1, y=1)]
        assert child.review_status=='pending'
    stats_url=f'/api/projects/{pid}/stats?scope=annotation&image_kind=crops'
    stats=client.get(stats_url,headers=auth_headers).json()
    assert stats['unmapped_count']==1 and stats['unmapped_asset_id']==str(crop_id)
    endpoint = f'/api/projects/{pid}/yolo-class-mapping'
    response = client.post(endpoint, headers=auth_headers, json={'batch_id':batch, 'labels':['head','helmet']})
    assert response.json()['updated_boxes']==1
    async with s.sessions() as db:
        child = await db.scalar(select(Annotation).where(Annotation.asset_id==crop_id, Annotation.is_latest.is_(True)))
        assert child.annotation_data['boxes']==[dict(label='head', x=1, y=1, width=2, height=2)]

    assert client.get(stats_url,headers=auth_headers).json()['unmapped_count']==0
    # With crops-only scope, the original still carries the numeric ID.
    async with s.sessions() as db:
        from services.project_labels import crop_source_boxes
        parent=await db.get(Asset,parent_id)
        project=await db.get(work.Project,pid)
        for other in (None,str(uuid4())):
            data={'boxes':[source],'import_source':{'batch_id':other}}
            assert await crop_source_boxes(db,project,data)==[source]
        later=Asset(project_id=pid,blob_path='crop.png',content_hash='late-crop',original_name='crop.png',
                    width=5,height=7,file_size=10,source_type='model_crop',device_info={'crop':{'region':[2,1,7,8]}})
        db.add(later)
        await db.flush()
        result=await work.inherit_crop_boxes(db,parent,[later],dict(options={'min_box_retention':.8},user_id=uid))
        assert 'YOLO 编号' not in result['reason']
        await db.flush()
        copied=await db.scalar(select(Annotation).where(Annotation.asset_id==later.id))
        assert copied.annotation_data['boxes']==[dict(label='head',x=1,y=1,width=2,height=2)]
        assert copied.review_status=='pending'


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
