"""Standalone upload-to-overlay previews; no catalog or annotation writes."""
from uuid import UUID
import asyncio
from pathlib import Path
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Response,Request
from fastapi.responses import FileResponse,StreamingResponse
from starlette.background import BackgroundTask
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from api.deps import get_current_user
from api.pagination import page_result
from database import get_db_session
from models import User
from models.validation import ValidationRun,ValidationItem,ValidationSet
from schemas.common import PaginationParams
from services import validation,model_preview
from api.asset_routes import scoped_project
from services import model_preview_video
from services.storage import LocalStorage,get_storage
from config.settings import settings

router=APIRouter()


@router.post('',status_code=201)
async def create(request:Request,
    db:AsyncSession=Depends(get_db_session),user:User=Depends(get_current_user)):
    # Release the authentication read transaction before streaming a potentially slow upload.
    await db.close()
    received=0
    async def receive():
        nonlocal received
        message=await request.receive()
        if message['type']=='http.disconnect':raise MultiPartException('上传请求已断开')
        received+=len(message.get('body',b''))
        if received>settings.MAX_ARCHIVE_UPLOAD_SIZE+16*1024**2:raise MultiPartException('上传请求超过大小限制')
        return message
    bounded=Request(request.scope,receive=receive)
    try:
        async with bounded.form(max_files=model_preview.MAX_IMAGES,max_fields=1,max_part_size=256000) as form:
            raw=form.get('request');files=form.getlist('files')
            if not isinstance(raw,str) or any(not isinstance(file,UploadFile) for file in files):
                raise HTTPException(422,'请选择图片、压缩包或文件夹，并填写模型参数')
            try:config=model_preview.PreviewInput.model_validate_json(raw)
            except ValidationError:raise HTTPException(422,'预览参数无效，请检查模型用途、来源、提示词、检索查询或权重配置')
            return validation.run_dict(await model_preview.create(db,user,config,files))
    except StarletteHTTPException as error:
        if error.detail=='上传请求超过大小限制':raise HTTPException(413,error.detail)
        raise


@router.get('/config')
async def config(user:User=Depends(get_current_user)):
    return dict(max_images=model_preview.MAX_IMAGES,max_upload_size=settings.MAX_ARCHIVE_UPLOAD_SIZE,
        max_expanded_size=settings.MAX_ARCHIVE_EXPANDED_SIZE,max_image_size=settings.MAX_UPLOAD_SIZE,
        max_video_size=model_preview_video.MAX_VIDEO_SIZE, max_video_seconds=model_preview_video.MAX_VIDEO_SECONDS,
        max_video_long_edge=model_preview_video.MAX_VIDEO_LONG_EDGE, max_video_short_edge=model_preview_video.MAX_VIDEO_SHORT_EDGE)


@router.get('')
async def listing(project_id:UUID|None=None,task_type:Literal['detection','caption','embedding']='detection',pagination:PaginationParams=Depends(),db:AsyncSession=Depends(get_db_session),user:User=Depends(get_current_user)):
    query=select(ValidationRun).where(ValidationRun.tenant_id==user.tenant_id,ValidationRun.user_id==user.id,
        ValidationRun.model_snapshot['preview'].as_boolean().is_(True))
    if project_id:
        await scoped_project(db,project_id,user.tenant_id)
        query=query.join(ValidationSet,ValidationSet.id==ValidationRun.set_id).where(ValidationSet.project_id==project_id)
    query=query.where(validation.multimodal.kind_filter(ValidationRun.model_snapshot,task_type))
    return await page_result(db,query,ValidationRun,pagination,validation.run_dict)


@router.get('/{id}')
async def detail(id:UUID,pagination:PaginationParams=Depends(),db:AsyncSession=Depends(get_db_session),user:User=Depends(get_current_user)):
    run=await model_preview.scoped(db,id,user)
    order=ValidationItem.original_name if run.model_snapshot.get('video') else ValidationItem.created_at
    items=(await db.scalars(select(ValidationItem).where(ValidationItem.run_id==id).order_by(order,ValidationItem.id)
        .offset(pagination.skip).limit(pagination.limit))).all()
    return {**validation.run_dict(run),'items':[validation.item_dict(item) for item in items],
        'page':pagination.page,'page_size':pagination.page_size}


@router.post('/{id}/{action}')
async def change(id:UUID,action:str,db:AsyncSession=Depends(get_db_session),user:User=Depends(get_current_user)):
    run=await model_preview.scoped(db,id,user,lock=True)
    if action not in ('cancel','retry'):raise HTTPException(404,'不支持的预览操作')
    operation=validation.cancel_run if action=='cancel' else validation.retry_run
    return validation.run_dict(await operation(db,run))


@router.delete('/{id}',status_code=204)
async def remove(id:UUID,db:AsyncSession=Depends(get_db_session),user:User=Depends(get_current_user)):
    run=await model_preview.scoped(db,id,user,lock=True)
    if any(model_preview_video.progress_for(model_preview_video.cache_path(user.tenant_id,id,flag)) for flag in (False, True)):
        raise HTTPException(409,'画框视频正在生成，请完成后再删除')
    await model_preview.remove(db,run)
    await get_storage().delete_file(model_preview_video.cache_path(user.tenant_id,id))
    await get_storage().delete_file(model_preview_video.cache_path(user.tenant_id,id,show_confidence=True))


@router.get('/{id}/items/{item_id}/image')
async def image(id:UUID,item_id:UUID,db:AsyncSession=Depends(get_db_session),user:User=Depends(get_current_user)):
    run=await model_preview.scoped(db,id,user)
    item=await db.scalar(select(ValidationItem).where(ValidationItem.id==item_id,ValidationItem.run_id==id))
    if item is None:raise HTTPException(404,'预览图片不存在')
    dataset=await db.get(ValidationSet,run.set_id)
    sample=dict(next(sample for sample in dataset.samples if sample['asset_id']==str(item.asset_id)))
    await db.rollback()
    content,media_type=await validation.read_sample(sample)
    return Response(content,media_type=media_type,headers={'Cache-Control':'private, no-store'})


@router.get('/{id}/video/progress')
async def video_progress(id:UUID,db:AsyncSession=Depends(get_db_session),user:User=Depends(get_current_user),show_confidence:bool=False):
    run=await model_preview.scoped(db,id,user)
    if not run.model_snapshot.get('video'):raise HTTPException(404,'此预览没有视频')
    key=model_preview_video.cache_path(user.tenant_id,id,show_confidence)
    await db.rollback()
    progress=model_preview_video.progress_for(key)
    if progress:return progress
    return dict(stage='ready' if await get_storage().file_exists(key) else 'idle')


@router.post('/{id}/video/prepare')
@router.get('/{id}/video')
async def video(request:Request,id:UUID,db:AsyncSession=Depends(get_db_session),user:User=Depends(get_current_user),show_confidence:bool=False):
    run=await model_preview.scoped(db,id,user,lock=True)
    video_info=run.model_snapshot.get('video')
    if not video_info:raise HTTPException(404,'此预览没有视频')
    if run.status!='completed':raise HTTPException(409,'请等待所有采样画面分析完成')
    download_filename=Path(run.name).stem+('-检测结果-含置信度.mp4' if show_confidence else '-检测结果.mp4')
    storage=get_storage()
    cached_key=model_preview_video.cache_path(run.tenant_id,id,show_confidence)
    if not await storage.file_exists(cached_key):
        if request.method=='POST' and (progress:=model_preview_video.progress_for(cached_key)):
            return progress
        source=await db.scalar(select(ValidationSet.source).where(ValidationSet.id==run.set_id))
        items=(await db.execute(select(ValidationItem.width,ValidationItem.height,ValidationItem.predictions)
            .where(ValidationItem.run_id==id).order_by(ValidationItem.original_name,ValidationItem.id))).all()
        task=model_preview_video.start_render(storage,id,cached_key,source['video_path'],items,video_info,show_confidence)
        if request.method=='POST':
            return model_preview_video.progress_for(cached_key)
        await db.rollback()
        await asyncio.shield(task)
    else:
        await db.rollback()
        if request.method=='POST':return dict(stage='ready')

    if isinstance(storage,LocalStorage):
        return FileResponse(storage.resolve_path(cached_key),media_type='video/mp4',filename=download_filename,
            headers={'Cache-Control':'private, no-store'})
    stream=await storage.get_file(cached_key)
    def iter_video():
        try:
            while chunk:=stream.read(1024*1024):yield chunk
        finally:stream.close()
    return StreamingResponse(iter_video(),media_type='video/mp4',
        headers={'Cache-Control':'private, no-store','Content-Disposition':f'attachment; filename="{download_filename}"'})
