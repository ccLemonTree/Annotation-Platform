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
