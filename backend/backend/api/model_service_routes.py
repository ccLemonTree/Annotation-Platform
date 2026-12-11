"""Tenant-scoped inference configuration and one-image previews."""
from uuid import UUID
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from api.deps import get_current_user, get_current_superuser
from api.asset_routes import scoped_asset, scoped_project
from database import get_db_session
from models import ModelService, LibraryImage, Tenant, User
from schemas.model_service import (ModelServiceConfig, ModelServiceResponse, ModelServiceRuntimeConfig,
                                   ModelServiceWrite, PredictionRequest, KeypointPredictionRequest)
from services.model_credentials import encrypt_api_key
from services.model_inference import headers, infer, infer_text, supports_captcha, supports_workflow_llm, test_connection
from services.storage import get_storage
from config.settings import settings
from schemas.prompts import ChatPrompts, SCENE_PROMPT, ATTRIBUTES_PROMPT, DETECTION_PREANNOTATION_PROMPT

router = APIRouter()


class CaptchaModelSelection(BaseModel):
    model_id: UUID | None


@router.get('/captcha-model', response_model=CaptchaModelSelection)
async def captcha_model(db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_superuser)):
    value = await db.scalar(select(Tenant.captcha_model_service_id).where(Tenant.id == user.tenant_id))
    return CaptchaModelSelection(model_id=value)


@router.put('/captcha-model', response_model=CaptchaModelSelection)
async def set_captcha_model(request: CaptchaModelSelection, db: AsyncSession = Depends(get_db_session),
                            user: User = Depends(get_current_superuser)):
    if request.model_id:
        row = await scoped(db, request.model_id, user.tenant_id)
        if not supports_captcha(row):
            raise HTTPException(400, '请选择已启用的 OpenAI 图像对话模型')
        headers(row)
    await db.execute(update(Tenant).where(Tenant.id == user.tenant_id)
                     .values(captcha_model_service_id=request.model_id))
    await db.commit()
    return request


@router.get('/workflow-model', response_model=CaptchaModelSelection)
async def workflow_model(db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user)):
    value = await db.scalar(select(Tenant.workflow_model_service_id).where(Tenant.id == user.tenant_id))
    return CaptchaModelSelection(model_id=value)


@router.put('/workflow-model', response_model=CaptchaModelSelection)
async def set_workflow_model(request: CaptchaModelSelection, db: AsyncSession = Depends(get_db_session),
                             user: User = Depends(get_current_superuser)):
    if request.model_id:
        row = await scoped(db, request.model_id, user.tenant_id)
        if not supports_workflow_llm(row):
            raise HTTPException(400, '请选择已启用的 OpenAI 文本或对话模型')
        headers(row)
    await db.execute(update(Tenant).where(Tenant.id == user.tenant_id)
                     .values(workflow_model_service_id=request.model_id))
    await db.commit()
    return request


@router.get('/prompt-defaults')
async def prompt_defaults(user: User = Depends(get_current_user)):
    from services.image_quality import QUALITY_PROMPT
    return {**ChatPrompts().model_dump(), 'scene': SCENE_PROMPT,
        'attributes':ATTRIBUTES_PROMPT,'quality':QUALITY_PROMPT,'detection_preannotation':DETECTION_PREANNOTATION_PROMPT}


async def scoped(db, service_id, tenant_id, lock=False):
    query = select(ModelService).where(ModelService.id == service_id, ModelService.tenant_id == tenant_id)
    if lock:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        raise HTTPException(404, '模型配置不存在')
    return row


async def commit_config(db):
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, '模型KEY已存在，请使用其他KEY')


@router.get('', response_model=list[ModelServiceResponse])
async def list_models(kind: str | None = None, enabled: bool | None = None,
                      db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user)):
    query = select(ModelService).where(ModelService.tenant_id == user.tenant_id)
    if kind is not None:
        query = query.where(ModelService.kind == kind)
    if enabled is not None:
        query = query.where(ModelService.enabled == enabled)
    return (await db.scalars(query.order_by(ModelService.key))).all()


def save_api_key(row, request):
    if request.clear_api_key:
        row.api_key_encrypted = None
    elif request.api_key:
        row.api_key_encrypted = encrypt_api_key(request.api_key.get_secret_value())


@router.post('', response_model=ModelServiceResponse, status_code=201)
async def create_model(request: ModelServiceWrite, db: AsyncSession = Depends(get_db_session),
                       user: User = Depends(get_current_superuser)):
    row = ModelService(tenant_id=user.tenant_id, **request.model_dump())
    save_api_key(row, request)
    db.add(row); await commit_config(db); await db.refresh(row)
    return row


@router.post('/defaults', response_model=list[ModelServiceResponse])
async def add_defaults(db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_superuser)):
    known = [('yolov26_fire', 'YOLOv26 Fire', 'detection', '/detect/yolov26_fire'),
             ('yolov11_smoking', 'YOLOv11 Smoking', 'detection', '/detect/yolov11_smoking'),
             ('yolov5_dwcar', 'YOLOv5 DWCar', 'detection', '/detect/yolov5_dwcar'),
             ('rfdetr_fire', 'RF-DETR Fire', 'detection', '/detect/rfdetr_fire'),
             ('rfdetr_fire_sahi', 'RF-DETR Fire SAHI', 'detection', '/detect/rfdetr_fire_sahi'),
             ('sam3', 'SAM3', 'detection', '/detect/sam3'),
             ('fastvlm', 'FastVLM LPR', 'caption', '/caption/fastvlm')]
    configs = [ModelServiceConfig(key=key, name=name, kind=kind, protocol='model_service',
        base_url='http://36.212.5.102:8003', endpoint=endpoint, enabled=key != 'rfdetr_fire_sahi',
        labels=['sam3_person'] if key == 'sam3' else [],
        label_mapping={'sam3_person': 'person'} if key == 'sam3' else
            {'26_fire': 'fire', '26_smoke': 'smoke', '26_hotwork': 'hotwork'} if key == 'yolov26_fire' else {}) for key, name, kind, endpoint in known]
    configs += [ModelServiceConfig(key='qwen', name='Qwen3.8-27B', kind='caption', protocol='openai_chat',
        base_url='http://10.11.12.123:31030/v1', endpoint='/chat/completions', model_name='Qwen3.8-27B',
        api_key_env='QWEN_API_KEY' if settings.QWEN_API_KEY else ''),
        ModelServiceConfig(key='embedding', name='WEMM Embedding 2B', kind='embedding', protocol='openai_embedding',
        base_url='http://36.212.5.102:8002/v1', endpoint='/embeddings', model_name='/models/wemm_embedding_2b',
        api_key_env='EMBEDDING_API_KEY' if settings.EMBEDDING_API_KEY else '')]
    existing = set((await db.scalars(select(ModelService.key).where(ModelService.tenant_id == user.tenant_id))).all())
    for config in configs:
        if config.key not in existing:
            db.add(ModelService(tenant_id=user.tenant_id, **config.model_dump()))
    await commit_config(db)
    return (await db.scalars(select(ModelService).where(ModelService.tenant_id == user.tenant_id).order_by(ModelService.key))).all()


@router.put('/{service_id}', response_model=ModelServiceResponse)
async def update_model(service_id: UUID, request: ModelServiceWrite, db: AsyncSession = Depends(get_db_session),
                       user: User = Depends(get_current_superuser)):
    row = await scoped(db, service_id, user.tenant_id, lock=True)
    for key, value in request.model_dump().items():
        setattr(row, key, value)
    save_api_key(row, request)
    row.revision += 1
    row.connection_check = None
    await commit_config(db); await db.refresh(row)
    return row


@router.delete('/{service_id}', status_code=204)
async def delete_model(service_id: UUID, db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_superuser)):
    await db.delete(await scoped(db, service_id, user.tenant_id, lock=True))
    await db.commit()


@router.post('/{service_id}/test')
async def check_model(service_id: UUID, db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_superuser)):
    row = await scoped(db, service_id, user.tenant_id)
    config = ModelServiceRuntimeConfig.model_validate(row)
    revision, tenant_id = row.revision, user.tenant_id
    await db.rollback()
    error = None
    try:
        result = await test_connection(config)
    except HTTPException as exc:
        error = exc
        result = {'ok': False, 'detail': exc.detail}
    check = {'status': 'online' if result['ok'] else 'offline', 'detail': result['detail'],
             'checked_at': datetime.now(timezone.utc).isoformat(), 'checked_revision': revision}
    saved = await db.execute(update(ModelService).where(ModelService.id == service_id,
        ModelService.tenant_id == tenant_id, ModelService.revision == revision).values(connection_check=check))
    if saved.rowcount != 1:
        await db.rollback()
        raise HTTPException(409, '检测期间模型配置已变化，请重新检测')
    await db.commit()
    if error:
        raise error
    return result


@router.post('/{service_id}/predict')
async def predict(service_id: UUID, request: PredictionRequest, db: AsyncSession = Depends(get_db_session),
                  user: User = Depends(get_current_user)):
    tenant_id = user.tenant_id
    row = await scoped(db, service_id, tenant_id)
    if not row.enabled:
        raise HTTPException(400, '此模型已停用')
    config = ModelServiceRuntimeConfig.model_validate(row)
    revision = row.revision
    if config.kind == 'llm' and not request.asset_id and not request.image_id:
        await db.rollback()
        result = await infer_text(config, request.prompt)
        current = await scoped(db, service_id, tenant_id)
        if not current.enabled or current.revision != revision:
            raise HTTPException(409, '推理期间模型配置已变化，请使用新配置重试')
        return {**result, 'model_service_id': str(service_id), 'config_revision': revision}
    if not request.asset_id and not request.image_id:
        raise HTTPException(422, '请选择一张项目图片或图片库图片')
    if request.asset_id:
        image = await scoped_asset(db, request.asset_id, user.tenant_id)
    else:
        image = await db.scalar(select(LibraryImage).where(LibraryImage.id == request.image_id, LibraryImage.tenant_id == user.tenant_id))
        if image is None:
            raise HTTPException(404, '图片不存在')
    path, width, height = image.blob_path, image.width, image.height
    await db.rollback()
    if not width or not height:
        raise HTTPException(400, '图片缺少尺寸，无法推理')
    content = await read_prediction_content(path)
    result = await infer(config, content, width, height, request.prompt)
    current = await scoped(db, service_id, tenant_id)
    if not current.enabled or current.revision != revision:
        raise HTTPException(409, '推理期间模型配置已变化，请使用新配置重试')
    return {**result, 'model_service_id': str(service_id), 'config_revision': revision}


async def read_prediction_content(path):
    try:
        with await get_storage().get_file(path) as source:
            content = source.read(settings.MAX_UPLOAD_SIZE + 1)
    except (FileNotFoundError, ValueError):
        raise HTTPException(404, '图片文件不存在')
    if len(content) > settings.MAX_UPLOAD_SIZE:
        raise HTTPException(413, '图片超过模型试运行大小限制')
    return content


@router.post('/{service_id}/predict-keypoints')
async def predict_asset_keypoints(service_id: UUID, request: KeypointPredictionRequest,
                                  db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user)):
    from services.annotation_scope import require_annotation_asset
    from services.annotations import detection_boxes
    from services.keypoint_preannotation import predict_keypoints, workflow_keypoint_names

    tenant_id = user.tenant_id
    row = await scoped(db, service_id, tenant_id)
    if not row.enabled or row.kind not in ('caption', 'llm'):
        raise HTTPException(400, '请选择已启用的视觉对话模型')
    config = ModelServiceRuntimeConfig.model_validate(row)
    revision = row.revision
    asset = await scoped_asset(db, request.asset_id, tenant_id)
    project_id = asset.project_id
    project = await scoped_project(db, project_id, tenant_id)
    require_annotation_asset(project, asset)
    names = workflow_keypoint_names(project, [], config.protocol)
    path, width, height, content_hash = asset.blob_path, asset.width, asset.height, asset.content_hash
    detection_boxes({'boxes': request.boxes}, width, height, allow_unassigned=True)
    await db.rollback()
    result = await predict_keypoints(config, await read_prediction_content(path), width, height, request.boxes, names,
                                    mode=request.mode, expansion=request.expansion, prompt=request.prompt, overwrite=True)
    current = await scoped(db, service_id, tenant_id)
    asset = await scoped_asset(db, request.asset_id, tenant_id)
    project = await scoped_project(db, project_id, tenant_id)
    require_annotation_asset(project, asset)
    if not current.enabled or current.revision != revision or asset.content_hash != content_hash or (
        project.label_schema or {}
    ).get('keypoints') != names:
        raise HTTPException(409, '模型、图片或关键点配置已变化，请重试')
    return {'boxes': result, 'width': width, 'height': height,
            'model_service_id': str(service_id), 'config_revision': revision}
