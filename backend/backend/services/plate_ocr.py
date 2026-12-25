"""Vehicle crops to reviewable plate annotations through the local SSH forward."""
import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from typing import Literal

from config.settings import settings
from models import Annotation
from services.annotations import active_claim, save_annotation


class Plate(BaseModel):
    box: tuple[float, float, float, float]
    corners: list[tuple[float, float]] = Field(min_length=4, max_length=4)
    status: Literal['accepted', 'review']
    plate: str = Field(max_length=32)
    confidence: float = Field(ge=0, le=1)
    det_conf: float = Field(ge=0, le=1)
    candidate_texts: list[str] = Field(max_length=8)
    review_reason: str | None = None
    plate_type: Literal['single', 'double']


class Prediction(BaseModel):
    width: int
    height: int
    plates: list[Plate] = Field(max_length=100)


def plate_options(project, labels):
    if project.tenant_id != settings.DEFAULT_TENANT_ID:
        raise HTTPException(403, '该租户未配置车牌识别服务')
    schema = project.label_schema or {}
    if project.task_type in ('caption', 'vector'):
        return {'plate_kind': 'image'}
    if project.task_type != 'detection':
        raise HTTPException(400, '车牌识别仅支持检测、描述或向量项目')
    names = schema.get('keypoints') or []
    label = labels[0].strip() if labels else ('plate' if schema.get('labels') == ['plate'] else '车牌')
    if len(names) != 4 or label not in (schema.get('labels') or []):
        raise HTTPException(400, '请设置车牌类别和四个项目关键点，顺序为左上、右上、右下、左下')
    return {'plate_kind': 'detection', 'plate_label': label, 'plate_points': names}


EDGE_TOLERANCE_PX = 5


def _clip(value, limit):
    if not -EDGE_TOLERANCE_PX <= value <= limit + EDGE_TOLERANCE_PX:
        raise ValueError('Plate outside image')
    return min(max(value, 0), limit)


def prepare(data, width, height, options):
    result = Prediction.model_validate(data)
    if (result.width, result.height) != (width, height):
        raise ValueError('Image size mismatch')
    boxes, lines = [], []
    for p in result.plates:
        # Pre-fill the best available text without changing the model's review decision.
        p.plate = p.plate.strip() or next((s.strip() for s in p.candidate_texts if s.strip()), '')
        if p.status == 'accepted' and not p.plate:
            raise ValueError('Missing accepted text')
        x, y, right, bottom = box = tuple(_clip(v, limit) for v, limit in zip(p.box, (width, height, width, height)))
        corners = [(_clip(u, width), _clip(v, height)) for u, v in p.corners]
        if x >= right or y >= bottom:
            raise ValueError('Empty plate box')
        if box != p.box or corners != p.corners:
            p.box, p.corners = box, corners
            if p.status == 'accepted':
                p.candidate_texts = list(dict.fromkeys([p.plate, *p.candidate_texts]))[:8]
            p.status = 'review'
            p.review_reason = 'boundary_clipped'
        # Keep the original detector output in the workflow, fit the annotation to the plate.
        xs, ys = zip(*corners)
        if min(xs) < max(xs) and min(ys) < max(ys):
            x, y, right, bottom = min(xs), min(ys), max(xs), max(ys)
        lines.append(p.plate or '待复核候选：无法辨认')
        boxes.append(dict(label=options.get('plate_label', '车牌'), x=x, y=y, width=right-x, height=bottom-y,
                              description=p.plate, keypoints=[
                                  dict(name=name, x=u, y=v, visibility=2)
                                  for name, (u, v) in zip(options.get('plate_points', ['左上', '右上', '右下', '左下']), p.corners, strict=True)]))
        if p.status == 'review':
            boxes[-1]['plate_review'] = dict(reason=p.review_reason or 'uncertain', candidates=p.candidate_texts[:3])
    annotation = {}
    if lines:
        annotation = dict(boxes=boxes, negative=False) if options['plate_kind'] == 'detection' else dict(description='\n'.join(lines))
    return dict(boxes=boxes, plates=result.model_dump(mode='json')['plates'], annotation=annotation,
                reason='；'.join(lines) if lines else '未检测到车牌，保留图片，不写负样本')


async def recognize(content, width, height, options):
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            response = await client.post('http://127.0.0.1:18086/recognize', content=content)
            response.raise_for_status()
            return prepare(response.json(), width, height, options)
    except httpx.HTTPError as exc:
        raise HTTPException(503, '车牌识别请求失败，请检查嘉善移动 133 跳板和 167 推理服务') from exc
    except ValueError as exc:
        raise HTTPException(502, '车牌识别返回格式或坐标异常，未写入标注') from exc


async def save_plates(db, project, asset, work, result):
    # An in-flight request may have started before the project was converted.
    if project.task_type == 'detection' and work['options'].get('plate_kind') == 'image':
        from models import ProjectWorkJob
        options = await db.scalar(select(ProjectWorkJob.options).where(
            ProjectWorkJob.id == work['job_id'], ProjectWorkJob.project_id == project.id))
        if options and options.get('plate_kind') == 'detection':
            work['options'] = options
            result.update(prepare(dict(width=asset.width, height=asset.height, plates=result['plates']),
                                  asset.width, asset.height, options))
    data = result.pop('annotation')
    result.pop('boxes')
    if not data:
        return
    if await db.scalar(select(Annotation.id).where(Annotation.asset_id == asset.id, Annotation.is_latest)) or await active_claim(db, asset.id):
        result.update(kept_existing=True, reason='保留已有标注或审核领取；' + result['reason'])
        return
    options = work['options']
    current = plate_options(project, options.get('labels'))
    if any(options.get(k) != v for k, v in current.items()):
        raise HTTPException(409, '车牌标注配置已变更，请新建工作流')
    annotation = await save_annotation(db, asset, data, 0, work['user_id'], source='auto', kind=options['plate_kind'])
    result['annotation_id'] = str(annotation.id)
    result['reason'] = '已写入待审核标注；' + result['reason']
