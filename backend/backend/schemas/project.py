"""
项目相关的数据模型
"""
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator, StrictInt, StringConstraints
from typing import Annotated, Optional, Literal
from datetime import datetime
from uuid import UUID
from models.project import TaskType, ProjectStatus


def validate_label_schema(value):
    if value and 'object_attributes' in value:
        from schemas.object_attributes import AttributeSchema
        value={**value,'object_attributes':AttributeSchema.model_validate(value['object_attributes']).model_dump()}
    if value and value.get('annotation_scope','all') not in ('all','crops'):
        raise ValueError('标注范围必须为all或crops')
    if value and value.get('classification_mode', 'single') not in ('single', 'multi'):
        raise ValueError('分类方式必须为single或multi')
    if value is not None and 'keypoints' in value:
        names = value['keypoints']
        if not isinstance(names, list) or len(names) > 50 or any(
            not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 for name in names
        ):
            raise ValueError('关键点最多50个，每个名称须为1至100字符')
        names = [name.strip() for name in names]
        if len(names) != len(set(names)):
            raise ValueError('关键点名称不能重复')
        value = {**value, 'keypoints': names}
    if value is None or 'labels' not in value:
        return value
    labels = value['labels']
    if not isinstance(labels, list) or any(not isinstance(label, str) or not label.strip() for label in labels):
        raise ValueError('类别必须是非空名称列表')
    labels = [label.strip() for label in labels]
    if len(labels) != len(set(labels)):
        raise ValueError('类别名称不能重复')
    return {**value, 'labels': labels}


ProjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ProjectBase(BaseModel):
    """项目基础模型"""
    project_name: ProjectName = Field(description="项目名称")
    task_type: TaskType = Field(TaskType.DETECTION, description="旧项目的默认标注工作台")
    description: Optional[str] = Field(None, description="项目描述")
    label_schema: Optional[dict] = None
    _labels = field_validator('label_schema')(validate_label_schema)


class ProjectCreate(ProjectBase):
    """创建项目请求"""
    pass


class ProjectAssignments(BaseModel):
    model_config=ConfigDict(extra='forbid')
    user_ids:list[StrictInt]=Field(max_length=10000)


class ProjectLabelsAdd(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    labels:list[str]=Field(min_length=1,max_length=100)

    @field_validator('labels')
    @classmethod
    def label_names(cls, values):
        if any(not value.strip() or len(value.strip())>100 for value in values):
            raise ValueError('类别名称须为1至100字符')
        return list(dict.fromkeys(value.strip() for value in values))


class YoloClassMapping(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    batch_id: UUID | None
    labels:list[Annotated[str, Field(min_length=1,max_length=100)]]|None=Field(default=None,min_length=1,max_length=100)
    class_labels:dict[Annotated[int, Field(ge=0)], Annotated[str, Field(min_length=1,max_length=100)]]|None=Field(
        default=None,min_length=1,max_length=100)

    @model_validator(mode='after')
    def require_one_mapping(self):
        if (self.labels is None)==(self.class_labels is None):
            raise ValueError('请提供一种 YOLO 类别映射')
        return self


class ProjectUpdate(BaseModel):
    """更新项目请求"""
    convert_plate_ocr: bool = False
    project_name: ProjectName | None = None
    task_type: Optional[TaskType] = None
    description: Optional[str] = None
    status: Optional[ProjectStatus] = None
    label_schema: Optional[dict] = None
    _labels = field_validator('label_schema')(validate_label_schema)
    label_renames: dict[str, str] = Field(default_factory=dict)
    base_label_schema: Optional[dict] = None


class ProjectResponse(BaseModel):
    """项目响应"""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: int
    project_name: str
    task_type: TaskType
    status: ProjectStatus
    description: Optional[str]
    label_schema: Optional[dict]
    total_assets: int
    annotated_count: int
    reviewed_count: int
    created_at: datetime
    updated_at: datetime


class QueueCounts(BaseModel):
    total_assets: int = 0
    annotated_count: int = 0
    reviewed_count: int = 0
    excluded_count: int = 0


class ProjectListItem(ProjectResponse):
    queue_counts: QueueCounts | None = None


class ProjectStats(BaseModel):
    """项目统计信息"""
    project_id: UUID
    total_assets: int
    annotated_count: int
    reviewed_count: int
    pending_count: int = 0
    rejected_count: int = 0
    excluded_count: int = 0
    unmapped_count: int = 0
    unmapped_asset_id: UUID | None = None
    work_job_id: UUID | None = None
    image_kind: Literal['all','originals','crops'] = 'all'
    annotation_progress: float = Field(..., description="标注进度百分比")
    review_progress: float = Field(..., description="复核进度百分比")


class ProjectLabelRemovalPreview(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    label:str=Field(min_length=1,max_length=100)


class ProjectLabelRemoval(ProjectLabelRemovalPreview):
    preview_token:str=Field(pattern=r'^[a-f0-9]{64}$')
