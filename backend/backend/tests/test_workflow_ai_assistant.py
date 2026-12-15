"""Exercise the assistant routes and OpenAI message payload without live services."""
import json
from uuid import uuid4

import pytest
import pytest_asyncio

from models import ModelService, ObjectAttributeTemplate
from schemas.project_work import WorkflowTemplateCreate
from services import model_inference


@pytest_asyncio.fixture
async def assistant(client, auth_headers, test_db, test_project, monkeypatch):
    test_project.label_schema = {
        'labels': ['person'],
        'keypoints': ['nose'],
        'object_attributes': {'target_label': ['person'], 'fields': [{'key': 'color', 'name': '颜色'}]},
    }
    model = ModelService(tenant_id=test_project.tenant_id, key='assistant', name='Fixture vision',
        kind='caption', protocol='openai_chat', base_url='http://model.invalid/v1',
        endpoint='/chat/completions', model_name='fixture-model', enabled=True)
    test_db.add_all([model, ObjectAttributeTemplate(tenant_id=test_project.tenant_id, name='人员模板',
        config=test_project.label_schema['object_attributes'])])
    await test_db.commit()

    replies, requests = [], []

    async def respond(client, method, url, **kwargs):
        assert method == 'POST' and url == 'http://model.invalid/v1/chat/completions'
        requests.append(kwargs['json']['messages'])
        reply = replies.pop(0)
        return {'choices': [{'message': {'content': reply if isinstance(reply, str) else json.dumps(reply)}}]}

    monkeypatch.setattr(model_inference, 'response_json', respond)
    return str(test_project.id), str(model.id), auth_headers, replies, requests


def test_multiturn_consultation_then_plain_text(client, assistant):
    project_id, model_id, headers, replies, requests = assistant
    path = f'/api/projects/{project_id}/workflows/ai/chat'
    history = [
        {'role': 'user', 'content': '怎么清理模糊图片？'},
        {'role': 'assistant', 'content': '可以用图像基础规则过滤。'},
        {'role': 'user', 'content': '清晰度阈值怎么填？'},
    ]
    canvas = {'name': '原画布', 'steps': [{'operation': 'img_filter'}]}
    replies.extend([
        {'action': 'chat', 'reply': '可以从 60 开始。', 'workflow': None},
        '<think>内部推理</think>第一行\n第二行',
        {'action': 'apply_workflow', 'reply': '仅供参考', 'workflow': canvas},
    ])
    for mode, expected in [('auto', '可以从 60 开始。'), ('auto', '第一行\n第二行'), ('chat', '仅供参考')]:
        res = client.post(path, headers=headers, json={'messages': history, 'model_id': model_id,
            'mode': mode, 'current_workflow': canvas})
        assert res.status_code == 200, res.text
        assert res.json() == {'action': 'chat', 'reply': expected, 'workflow': None}
    assert requests[0][1:] == history
    system = requests[0][0]
    assert system['role'] == 'system'
    assert all(token in system['content'] for token in [
        'person', 'nose', 'object_attributes', '人员模板', '原画布', model_id, 'classify', 'preannotate_keypoints',
    ])


@pytest.mark.parametrize('mode,bad_reply,error', [
    ('auto', '{"action":"apply_workflow",', 'JSON'),
    ('generate', None, 'model_id'),
    ('refine', None, '循环连线'),
    ('auto', 'script', '沙箱不允许导入模块'),
])
def test_workflow_application_validates_and_retries(client, assistant, mode, bad_reply, error):
    project_id, model_id, headers, replies, requests = assistant
    first = {'node_key': 'clean', 'operation': 'img_filter', 'img_filter_config': {'min_width': 256}}
    points = {'node_key': 'points', 'operation': 'preannotate_keypoints', 'model_id': model_id,
        'keypoint_mode': 'full_image', 'keypoint_names': ['nose'], 'overwrite_keypoints': True}
    edge = {'source': 'clean', 'target': 'points', 'source_handle': 'default'}
    workflow = {'name': '清洗并标关键点', 'summary': '先过滤再预标注', 'warnings': [], 'steps': [first, points], 'edges': [edge]}
    if bad_reply == 'script':
        bad_reply = {'action': 'apply_workflow', 'reply': '方案', 'workflow': {
            'name': '脚本', 'steps': [
                {'operation': 'script', 'script_config': {'code': 'import os\ndef process(ctx): return True'}},
            ],
        }}
    elif mode == 'generate':
        bad_reply = {'action': 'apply_workflow', 'reply': '方案', 'workflow': {
            **workflow, 'steps': [first, {**points, 'model_id': str(uuid4())}],
        }}
    elif mode == 'refine':
        bad_reply = {'action': 'apply_workflow', 'reply': '方案', 'workflow': {
            **workflow, 'edges': [edge, {'source': 'points', 'target': 'clean'}],
        }}
    replies.extend([bad_reply, {'action': 'apply_workflow', 'reply': '已补充关键点预标注', 'workflow': workflow}])
    res = client.post(f'/api/projects/{project_id}/workflows/ai/chat', headers=headers, json={
        'mode': mode, 'messages': [{'role': 'user', 'content': '请加一个关键点节点'}],
        'current_workflow': {'name': '清洗', 'steps': [first], 'edges': []},
    })
    assert res.status_code == 200, res.text
    result = res.json()
    assert result['action'] == 'apply_workflow'
    draft = result['workflow']
    validated = WorkflowTemplateCreate.model_validate({key: draft[key] for key in ('name', 'steps', 'edges')})
    assert validated.steps[0].img_filter_config.min_width == 256
    assert validated.steps[1].keypoint_mode == 'full_image'
    assert validated.steps[1].keypoint_names == ['nose'] and validated.steps[1].overwrite_keypoints
    assert len(requests) == 2 and error in requests[1][-1]['content']
    assert '清洗' in requests[0][0]['content']


def test_template_chat_and_legacy_generation(client, assistant):
    project_id, model_id, headers, replies, requests = assistant
    workflow = {'name': '过滤小图', 'steps': [{'operation': 'img_filter', 'img_filter_config': {'min_width': 64}}]}
    replies.extend(['可以设置最小宽度。', workflow, workflow])
    res = client.post('/api/workflow-templates/ai/chat', headers=headers,
        json={'messages': [{'role': 'user', 'content': '如何过滤小图？'}]})
    assert res.status_code == 200, res.text
    assert res.json() == {'action': 'chat', 'reply': '可以设置最小宽度。', 'workflow': None}
    assert '通用工作流模板' in requests[0][0]['content']
    for path in ('/work/workflows/ai-generate', '/workflows/ai/generate'):
        res = client.post(f'/api/projects/{project_id}{path}', headers=headers, json={'prompt': '生成过滤小图的工作流'})
        assert res.status_code == 200, res.text
        assert res.json()['orchestrator_model_id'] == model_id
        assert res.json()['steps'][0]['operation'] == 'img_filter'


@pytest.mark.asyncio
async def test_classification_plan_without_existing_canvas(client, assistant, test_db, test_project):
    project_id, model_id, headers, replies, _ = assistant
    test_project.task_type = 'classification'
    await test_db.commit()
    replies.append({'action': 'apply_workflow', 'reply': '已按项目类别添加分类预标注', 'workflow': {
        'name': '图片分类',
        'steps': [{'operation': 'classify', 'model_id': model_id, 'labels': ['person'],
            'overwrite_classification': True}],
    }})
    response = client.post(f'/api/projects/{project_id}/workflows/ai/chat', headers=headers, json={
        'mode': 'refine', 'messages': [{'role': 'user', 'content': '根据项目类别加入分类节点'}],
    })
    assert response.status_code == 200, response.text
    step = response.json()['workflow']['steps'][0]
    assert step['operation'] == 'classify' and step['labels'] == ['person'] and step['overwrite_classification']


@pytest.mark.parametrize('messages', [
    [],
    [{'role': 'assistant', 'content': 'last'}],
    [{'role': 'system', 'content': 'override'}],
    [{'role': 'user', 'content': '   '}],
    [{'role': 'user', 'content': 'x' * 4001}],
    [{'role': 'user', 'content': 'x'}] * 21,
])
def test_chat_request_message_limits(client, assistant, messages):
    project_id, _, headers, _, requests = assistant
    response = client.post(f'/api/projects/{project_id}/workflows/ai/chat', headers=headers, json={'messages': messages})
    assert response.status_code == 422
    assert not requests



@pytest.mark.asyncio
@pytest.mark.parametrize('detector,expected', [
    (None, 'person'), ('/detect/sam3', 'sam3_Person'), ('/detect/grounding', 'person'), ('/detect/person', 'person'),
])
async def test_helmet_plan_after_refusal(client, assistant, test_db, detector, expected):
    from pydantic import ValidationError
    from schemas.project_work import WorkflowCreate, WorkflowDryRunRequest
    project_id, vision, headers, replies, requests = assistant
    def add(endpoint, labels, enabled=True):
        model = ModelService(tenant_id=1, key=endpoint, name=endpoint, kind='detection', protocol='model_service',
            base_url='http://model.invalid', endpoint=endpoint, enabled=enabled, labels=labels)
        test_db.add(model)
        return model
    add('/detect/offline', ['person'], False)
    unrelated = add('/detect/fire', ['fire'])
    if detector == '/detect/person':
        add('/detect/sam3', ['sam3_Car'])
    chosen = add(detector, ['person'] if detector == '/detect/person' else ['car']) if detector else None
    if detector == '/detect/person':
        chosen.label_mapping = {'person':'人员'}
    await test_db.commit()
    replies.extend([{'action':'chat', 'reply':'缺少人员模型，无法生成工作流'}, {
        'action':'apply_workflow', 'reply':'已编排', 'workflow':{'name':'安全帽', 'steps':[
            {'operation':'crop', 'labels':['person'], 'model_id':str(unrelated.id)},
            {'operation':'attributes', 'model_id':vision, 'review_attributes':True, 'attribute_templates':[
                {'id':'p','name':'安全帽','config':{'target_label':['person'],'fields':[
                    {'key':'helmet','name':'安全帽','options':['已佩戴','未佩戴']}]}}]},
        ]}}])
    res = client.post(f'/api/projects/{project_id}/workflows/ai/chat', headers=headers, json={
        'messages':[{'role':'user','content':'生成流程：先检测人，把人裁剪出来，判断是否佩戴安全帽，再复核佩戴属性'}]})
    assert res.status_code == 200, res.text
    assert res.json()['action'] == 'apply_workflow'
    plan = res.json()['workflow']
    crop, attrs = plan['steps']
    assert len(requests) == 2 and 'model_id' in requests[-1][-1]['content']
    assert crop['labels'] == [expected] and attrs['review_attributes']
    assert crop['prompt'] == ('person' if detector == '/detect/grounding' else '')
    if detector == '/detect/person':
        assert attrs['attribute_templates'][0]['config']['target_label'] == ['人员']
    graph = {key:plan[key] for key in ('steps','edges')}
    if chosen:
        assert crop['model_id'] == str(chosen.id)
        WorkflowCreate.model_validate(graph)
    else:
        assert not crop.get('model_id') and '待配置' in str(plan['warnings'])
        for schema in (WorkflowCreate, WorkflowDryRunRequest, WorkflowTemplateCreate):
            with pytest.raises(ValidationError, match='需要选择模型'):
                schema.model_validate({'name':'草稿', **graph} if schema != WorkflowDryRunRequest else graph)
        crop['model_id'] = str(uuid4())
        WorkflowCreate.model_validate(graph)


def test_template_recovers_from_repeated_refusal_without_changing_chat(client, assistant):
    _, vision, headers, replies, _ = assistant
    url = '/api/workflow-templates/ai/chat'
    text = '生成流程：先检测人，并把人裁剪出来，再检测有没有戴安全帽，再交由AI审核'
    replies.extend(['没有专用安全帽模型'] * 3)
    for mode in ('chat', 'auto'):
        res = client.post(url,headers=headers,json={'mode':mode,'messages':[{'role':'user','content':text}]})
        assert res.status_code == 200, res.text
        plan = res.json()['workflow']
        if mode=='chat':
            assert plan is None
        else:
            crop, boxes, review = plan['steps']
            assert crop['model_id'] is None and crop['operation']=='crop'
            assert boxes['operation']=='preannotate' and boxes['labels']==['yolov5head','yolov5nohead']
            assert review['labels']==boxes['labels']
            assert review['operation']=='ai_review' and review['model_id']==vision
            assert review['auto_approve_confidence']==.8
            assert '待配置' in str(plan['warnings'])


@pytest.mark.parametrize('with_review', [False, True])
def test_helmet_box_review_never_becomes_attribute_check(client, assistant, with_review):
    project_id, vision, headers, replies, requests = assistant
    steps = [{'operation':'crop', 'labels':['person']},
             {'operation':'attributes', 'model_id':vision, 'review_attributes':True}]
    if with_review:
        steps.append({'operation':'ai_review', 'model_id':vision})
    replies.extend([{'action':'apply_workflow', 'reply':'已合并为属性复核',
                     'workflow':{'steps':steps, 'summary':'属性复核'}}] * 2)
    res = client.post(f'/api/projects/{project_id}/workflows/ai/chat', headers=headers, json={
        'messages':[{'role':'user','content':'生成流程：先检测人，并把人裁剪出来，再检测有没有戴安全帽，再交由 AI 审核'}]})
    assert res.status_code==200, res.text
    plan = res.json()['workflow']
    assert [s['operation'] for s in plan['steps']]==['crop','preannotate','ai_review']
    assert plan['steps'][-1]['model_id']==vision
    assert not any(s['review_attributes'] for s in plan['steps'])
    assert '属性复核' not in res.text
    assert len(requests)==2 and 'ai_review' in requests[-1][-1]['content']


@pytest.mark.parametrize('legacy', [False, True])
def test_both_operations_retry_miswired_review_without_losing_settings(client, assistant, legacy):
    project_id, vision, headers, replies, requests = assistant
    steps = [
        {'node_key':'people','operation':'crop','labels':['person']},
        {'node_key':'boxes','operation':'preannotate','labels':['helmet']},
        {'node_key':'attrs','operation':'attributes','model_id':vision},
        {'node_key':'check','operation':'ai_review','model_id':vision,'auto_approve_confidence':0.95},
    ]
    prompt = '检测并裁剪人员，做颜色属性分析，预标注安全帽并执行 AI 审核'
    for graph in [{'steps':steps}, {'steps':steps, 'edges':[
            {'source':'people','target':'attrs'}, {'source':'people','target':'boxes'},
            {'source':'boxes','target':'check'}]}]:
        replies.append(graph if legacy else {'action':'apply_workflow','reply':'两个分支','workflow':graph})
    if legacy:
        res = client.post(f'/api/projects/{project_id}/workflows/ai/generate',headers=headers,json={'prompt':prompt})
    else:
        res = client.post(f'/api/projects/{project_id}/workflows/ai/chat',headers=headers,json={
            'mode':'generate','messages':[{'role':'user','content':prompt}]})
    assert res.status_code==200, res.text
    assert len(requests)==2 and 'preannotate' in requests[-1][-1]['content']
    plan = res.json() if legacy else res.json()['workflow']
    nodes = {s['node_key']:s for s in plan['steps']}
    assert not nodes['attrs']['review_attributes'] and not nodes['attrs'].get('attribute_templates')
    assert nodes['check']['operation']=='ai_review' and nodes['check']['auto_approve_confidence']==0.95
    assert [e['source'] for e in plan['edges'] if e['target']=='check']==['boxes']


def test_box_review_after_preannotation_is_preserved(client, assistant):
    _, vision, headers, replies, _ = assistant
    replies.append({'steps':[{'operation':'preannotate'}, {'operation':'ai_review','model_id':vision}]})
    res = client.post('/api/workflow-templates/ai/generate',headers=headers,json={'prompt':'审核检测框'})
    assert res.status_code==200, res.text
    assert [s['operation'] for s in res.json()['steps']]==['preannotate','ai_review']


def test_helmet_review_without_template_uses_helmet_instead_of_project_color(client, assistant):
    project_id, vision, headers, replies, _ = assistant
    replies.append({'action':'apply_workflow','reply':'已生成','workflow':{'steps':[
        {'operation':'crop','labels':['person']},
        {'operation':'attributes','model_id':vision},
    ]}})
    res = client.post(f'/api/projects/{project_id}/workflows/ai/chat', headers=headers, json={
        'messages':[{'role':'user','content':'生成流程：检测并裁剪人员，判断是否佩戴安全帽，再由 AI 复核佩戴结果。'}]})
    assert res.status_code==200, res.text
    crop, attrs = res.json()['workflow']['steps']
    assert crop['operation']=='crop' and attrs['review_attributes']
    assert attrs['attribute_templates'][0]['config']['fields'][0]['key']=='helmet'


def test_ambiguous_review_inputs_are_not_silently_merged():
    from services.workflow_ai import _sanitize_generated_workflow
    with pytest.raises(ValueError, match='分别处理'):
        _sanitize_generated_workflow({
            'steps':[{'node_key':'attrs','operation':'attributes'},
                     {'node_key':'boxes','operation':'preannotate'},
                     {'node_key':'review','operation':'ai_review'}],
            'edges':[{'source':'attrs','target':'review'},{'source':'boxes','target':'review'}],
        }, set())


@pytest.mark.parametrize('instruction', ['只分析车辆颜色属性', '不需要 AI 审核，只保留属性分析'])
def test_attribute_only_does_not_enable_review(client, assistant, instruction):
    project_id, vision, headers, replies, _ = assistant
    replies.append({'action':'apply_workflow','reply':'分析属性','workflow':{'steps':[
        {'operation':'attributes','model_id':vision},
    ]}})
    res = client.post(f'/api/projects/{project_id}/workflows/ai/chat', headers=headers, json={
        'mode':'refine','messages':[{'role':'user','content':instruction}]})
    assert res.status_code == 200, res.text
    attrs, = res.json()['workflow']['steps']
    assert attrs['operation']=='attributes' and not attrs['review_attributes']


def test_refine_retries_missing_review_preserving_attributes(client, assistant):
    project_id, vision, headers, replies, requests = assistant
    attrs = {'node_key':'color','operation':'attributes','model_id':vision,'attribute_prompt':'只看衣服'}
    boxes = {'node_key':'boxes','operation':'preannotate','labels':['person']}
    review = {'node_key':'check','operation':'ai_review','model_id':vision}
    canvas = {'steps':[attrs, boxes], 'edges':[{'source':'__input__','target':k} for k in ('color','boxes')]}
    replies.extend([{'action':'apply_workflow','reply':'改为二次复核','workflow':{
        **canvas, 'steps':[{**attrs,'review_attributes':True}, boxes]}},
        {'action':'apply_workflow','reply':'已单独审核','workflow':{'steps':[attrs,boxes,review],
         'edges':[*canvas['edges'], {'source':'boxes','target':'check'}]}}])
    res = client.post(f'/api/projects/{project_id}/workflows/ai/chat',headers=headers,json={
        'mode':'refine','current_workflow':canvas,
        'messages':[{'role':'user','content':'保留属性分析，给已有人员预标注加 AI 审核'}]})
    assert res.status_code == 200, res.text
    assert len(requests)==2
    plan = res.json()['workflow']
    assert [s['operation'] for s in plan['steps']]==['attributes','preannotate','ai_review']
    assert plan['steps'][0]['attribute_prompt']=='只看衣服' and not plan['steps'][0]['review_attributes']


@pytest.mark.asyncio
async def test_helmet_review_fallback_selects_separate_models(client, assistant, test_db):
    project_id, vision, headers, replies, _ = assistant
    def detector(key, label):
        model = ModelService(tenant_id=1, key=key, name=key, kind='detection', protocol='model_service',
            base_url='http://model.invalid', endpoint='/detect/'+key, enabled=True, labels=[label])
        test_db.add(model)
        return model
    people = detector('sam3', 'sam3_Person')
    helmets = detector('helmets', '安全帽')
    await test_db.commit()
    replies.extend(['缺少模型'] * 2)
    res = client.post(f'/api/projects/{project_id}/workflows/ai/chat',headers=headers,json={
        'messages':[{'role':'user','content':'生成流程：检测并裁剪人员，预标注安全帽检测框，再由 AI 审核检测框。'}]})
    assert res.status_code == 200, res.text
    plan = res.json()['workflow']
    assert [s['model_id'] for s in plan['steps']]==[str(people.id),str(helmets.id),vision]
    assert plan['steps'][1]['labels']==['安全帽']
    assert [(e['source'],e['target']) for e in plan['edges']]==[('people','boxes'),('boxes','review')]
    WorkflowTemplateCreate.model_validate({key:plan[key] for key in ('name','steps','edges')})


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', [True, False])
@pytest.mark.parametrize('mapped', [True, False])
async def test_helmet_wearing_constrains_both_steps_even_with_empty_model_labels(client, assistant, test_db, legacy, mapped):
    project_id, vision, headers, replies, _ = assistant
    model = ModelService(tenant_id=1,key='helmet',name='安全帽检测',kind='detection',protocol='model_service',
        base_url='http://model.invalid',endpoint='/detect/yolov5_helmet',enabled=True,labels=[])
    if mapped:
        model.label_mapping={'yolov5head':'已戴安全帽','yolov5nohead':'未戴安全帽'}
    test_db.add(model)
    await test_db.commit()
    graph = {'name':'安全帽检测','steps':[
        {'operation':'crop','labels':['person']},
        {'operation':'preannotate','model_id':str(model.id),'labels':[]},
        {'operation':'ai_review','model_id':vision,'labels':[],'prompt':'仅检查安全帽位置','auto_approve_confidence':.94},
    ]}
    replies.append(graph if legacy else {'action':'apply_workflow','reply':'仅检查安全帽位置','workflow':graph})
    text='生成流程：检测并裁剪人员，头部框分已戴安全帽和未戴安全帽两类，AI 独立审核类别和框'
    path=f'/api/projects/{project_id}/workflows/ai/'
    res=client.post(path+('generate' if legacy else 'chat'),headers=headers,json=(
        {'prompt':text} if legacy else {'messages':[{'role':'user','content':text}]}))
    assert res.status_code==200, res.text
    plan=res.json() if legacy else res.json()['workflow']
    _, boxes, review=plan['steps']
    assert boxes['model_id']==str(model.id)
    assert boxes['labels']==['yolov5head','yolov5nohead']
    assert review['labels']==(['已戴安全帽','未戴安全帽'] if mapped else boxes['labels'])
    assert review['auto_approve_confidence']==.94
    assert '未戴安全帽' in review['prompt'] and '头部' in review['prompt']
    assert '仅检查安全帽位置' not in res.text


@pytest.mark.asyncio
async def test_wearing_cannot_fall_back_to_hat_only_or_sam3(client,assistant,test_db):
    project_id, _, headers, replies, _ = assistant
    for key,labels in [('hat',['helmet']),('sam3',['sam3_Person'])]:
        test_db.add(ModelService(tenant_id=1,key=key,name=key,kind='detection',protocol='model_service',
            base_url='http://model.invalid',endpoint='/detect/'+key,enabled=True,labels=labels))
    await test_db.commit()
    replies.extend(['没有双类检测模型']*2)
    res=client.post(f'/api/projects/{project_id}/workflows/ai/chat',headers=headers,json={
        'messages':[{'role':'user','content':'生成流程：检测并裁剪人员，按已戴安全帽、未戴安全帽标注头部框，再由 AI 独立审核类别和框。'}]})
    assert res.status_code==200, res.text
    plan=res.json()['workflow']
    crop,boxes,review=plan['steps']
    assert crop['model_id'] and not boxes['model_id'] and review['model_id']
    assert boxes['labels']==review['labels']==['yolov5head','yolov5nohead']
    assert '待配置' in str(plan['warnings'])
