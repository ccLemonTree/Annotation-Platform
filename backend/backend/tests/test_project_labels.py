import pytest
from pydantic import ValidationError
from schemas.project import ProjectCreate, ProjectUpdate

def test_project_names_are_trimmed_and_unique_on_create_and_rename(client, auth_headers, test_project):
    path = '/api/projects'
    for model in (ProjectCreate, ProjectUpdate):
        with pytest.raises(ValidationError):
            model(project_name='   ')
    created = client.post(path, headers=auth_headers, json={'project_name': ' 新项目 '})
    assert created.status_code == 201 and created.json()['project_name'] == '新项目'
    project = f'{path}/{created.json()["id"]}'
    duplicate = {'project_name': f' {test_project.project_name} '}
    assert client.put(project, headers=auth_headers, json=duplicate).status_code == 400
    assert client.post(path, headers=auth_headers, json=duplicate).status_code == 400
    assert client.put(project, headers=auth_headers, json={'project_name': ' 新项目 '}).status_code == 200
    assert client.get(project, headers=auth_headers).json()['project_name'] == '新项目'


@pytest.mark.parametrize("labels", ["人", [1], [" "], ["人", "人"], ["人", " 人 "]])
def test_invalid_project_labels_rejected(labels):
    with pytest.raises(ValidationError):
        ProjectUpdate(label_schema={"labels": labels})

def test_project_labels_trim_keep_order_and_other_metadata():
    schema = {"labels": [" 车 ", "人"], "description": "测试"}
    project = ProjectCreate(project_name="类别测试", task_type="detection", label_schema=schema)
    assert project.label_schema == {"labels": ["车", "人"], "description": "测试"}
    assert schema["labels"] == [" 车 ", "人"]

def test_unconfigured_legacy_project_remains_supported():
    assert ProjectUpdate(label_schema=None).label_schema is None
    assert ProjectCreate(project_name="旧项目", task_type="detection").label_schema is None


@pytest.mark.asyncio
async def test_add_labels_from_annotation_preserves_project_settings_and_existing_labels(client,auth_headers,test_project,test_db):
    test_project.label_schema={'annotation_scope':'crops','labels':['person']}
    await test_db.commit()
    path=f'/api/projects/{test_project.id}/labels'
    response=client.post(path,headers=auth_headers,json={'labels':[' car ','person']})
    assert response.status_code==200,response.text
    assert response.json()['label_schema']=={'annotation_scope':'crops','labels':['person','car']}
    response=client.post(path,headers=auth_headers,json={'labels':['car','truck']})
    assert response.json()['label_schema']['labels']==['person','car','truck']
    assert client.post(path,headers=auth_headers,json={'labels':[' ']}).status_code==422
