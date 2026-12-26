"""Single-process durable semantics; full vectors stay server-side."""
import asyncio
import json
import logging
import math
from uuid import UUID
import httpx
from fastapi import HTTPException
from sqlalchemy import select, update, func
from models.image import LibraryImage
from models.image_collection import ImageCollection, ImageCollectionMember
from models.model_service import ModelService
from models.image_semantic import ImageSemanticJob, ImageSemanticItem, ImageSemanticVector
from schemas.model_service import DEFAULT_DETECTION_CONFIDENCE, ModelServiceConfig, ModelServiceRuntimeConfig
from services.model_inference import embedding_norm, headers, response_json, image_content, reject_offline_model
from services.storage import get_storage

PREPROCESSING = 'rgb-jpeg90-thumbnail1024-image-prompt-v1'
IMAGE_PROMPT = '表示这张图片的可见内容。'
MAX_INDEX_RECORDS = 5000
_worker = None
logger = logging.getLogger(__name__)


async def image_scope(db, tenant_id, collection_id=None):
    conditions = [LibraryImage.tenant_id == tenant_id,LibraryImage.source_type!='model_crop']
    if collection_id:
        if not await db.scalar(select(ImageCollection.id).where(ImageCollection.id == collection_id, ImageCollection.tenant_id == tenant_id)):
            raise HTTPException(404, '图片集不存在')
        conditions.append(LibraryImage.id.in_(select(ImageCollectionMember.image_id).where(ImageCollectionMember.collection_id == collection_id)))
    return conditions


async def model_snapshot(db, tenant_id, model_id, kind):
    row = await db.scalar(select(ModelService).where(ModelService.id == model_id, ModelService.tenant_id == tenant_id))
    if row is None:
        raise HTTPException(404, '模型配置不存在')
    if not row.enabled or row.kind not in (kind if isinstance(kind, tuple) else (kind,)):
        raise HTTPException(400, '请选择已启用且用途匹配的模型')
    reject_offline_model(row)
    return dict(id=str(row.id), revision=row.revision, config=ModelServiceConfig.model_validate(row).model_dump())


async def validate_snapshots(db, tenant_id, snapshots, lock=True):
    # Concurrent inference results can share the lock while blocking configuration edits.
    configs = {}
    for snapshot in sorted((value for value in snapshots if value and value.get('id')), key=lambda value: value['id']):
        statement=select(ModelService).where(ModelService.id == UUID(snapshot['id']), ModelService.tenant_id == tenant_id)
        if lock:statement=statement.with_for_update(read=True)
        row = await db.scalar(statement.execution_options(populate_existing=True))
        if row is None or row.revision != snapshot['revision']:
            raise HTTPException(409, '模型配置已变更，请按当前配置新建批次')
        # The default-only migration keeps queued detection jobs on their frozen thresholds.
        exclude={'confidence'} if row.kind=='detection' and row.confidence==DEFAULT_DETECTION_CONFIDENCE else None
        if ModelServiceConfig.model_validate(row).model_dump(exclude=exclude) != ModelServiceConfig.model_validate(snapshot['config']).model_dump(exclude=exclude):
            raise HTTPException(409, '模型配置已变更，请按当前配置新建批次')
        configs[snapshot['id']] = ModelServiceRuntimeConfig.from_snapshot(snapshot, row)
    return configs


async def create_job(db, tenant_id, request):
    conditions = await image_scope(db, tenant_id, request.collection_id)
    if request.image_ids:
        conditions.append(LibraryImage.id.in_(set(request.image_ids)))
    images = (await db.scalars(select(LibraryImage).where(*conditions).order_by(LibraryImage.id).limit(MAX_INDEX_RECORDS + 1).with_for_update())).all()
    if len(images) > MAX_INDEX_RECORDS:
        raise HTTPException(409, '单批最多5000张图片，请缩小选择范围')
    if not images or (request.image_ids and len(images) != len(set(request.image_ids))):
        raise HTTPException(404, '部分图片不存在或不属于所选图片集')
    caption = await model_snapshot(db, tenant_id, request.caption_model_id, 'caption') if request.caption_model_id else None
    if caption and caption['config']['protocol']=='jev_decide':raise HTTPException(400,'JEV choice模型仅用于目标属性分析')
    embedding = await model_snapshot(db, tenant_id, request.embedding_model_id, 'embedding') if request.embedding_model_id else None
    job = ImageSemanticJob(tenant_id=tenant_id, collection_id=request.collection_id, caption_model=caption,
                           embedding_model=embedding, dimensions=request.dimensions, preprocessing=PREPROCESSING, prompt=request.prompt)
    db.add(job); await db.flush()
    db.add_all([ImageSemanticItem(job_id=job.id, image_id=image.id, original_name=image.original_name, content_hash=image.content_hash) for image in images])
    await db.commit()
    return job


async def scoped_job(db, tenant_id, job_id, lock=False):
    query = select(ImageSemanticJob).where(ImageSemanticJob.id == job_id, ImageSemanticJob.tenant_id == tenant_id)
    if lock: query = query.with_for_update()
    job = await db.scalar(query)
    if job is None: raise HTTPException(404, '语义批次不存在')
    return job


async def job_summary(db, job, include_items=False, page=1, page_size=50):
    counts = dict((await db.execute(select(ImageSemanticItem.status, func.count()).where(ImageSemanticItem.job_id == job.id)
                                   .group_by(ImageSemanticItem.status))).all())
    result = dict(id=str(job.id), collection_id=str(job.collection_id) if job.collection_id else None,
                  caption_model_id=job.caption_model['id'] if job.caption_model else None,
                  embedding_model_id=job.embedding_model['id'] if job.embedding_model else None,
                  dimensions=job.dimensions, preprocessing=job.preprocessing, created_at=job.created_at,
                  counts=counts, total=sum(counts.values()))
    if include_items:
        items = (await db.scalars(select(ImageSemanticItem).where(ImageSemanticItem.job_id == job.id).order_by(ImageSemanticItem.id)
                                  .offset((page-1)*page_size).limit(page_size))).all()
        result.update(page=page, page_size=page_size, items=[dict(id=str(item.id), image_id=str(item.image_id) if item.image_id else None,
            original_name=item.original_name, status=item.status, attempt=item.attempt, caption=item.caption, error=item.error) for item in items])
    return result


async def action_job(db, tenant_id, job_id, action, item_ids=None):
    job = await scoped_job(db, tenant_id, job_id, lock=True)
    conditions = [ImageSemanticItem.job_id == job.id]
    if item_ids: conditions.append(ImageSemanticItem.id.in_(set(item_ids)))
    items = (await db.scalars(select(ImageSemanticItem).where(*conditions).order_by(ImageSemanticItem.id).with_for_update())).all()
    if item_ids and len(items) != len(set(item_ids)): raise HTTPException(404, '批次项目不存在')
    if action == 'retry':
        await validate_snapshots(db, tenant_id, [job.caption_model, job.embedding_model], lock=False)
    changed = 0
    for item in items:
        if action == 'cancel' and item.status in ('pending', 'running'):
            item.status='cancelled'; item.attempt+=1; item.error='已取消'; changed+=1
        elif action == 'retry' and item.status in ('failed', 'cancelled') and item.image_id:
            conditions = await image_scope(db, tenant_id, job.collection_id)
            if not await db.scalar(select(LibraryImage.id).where(*conditions, LibraryImage.id == item.image_id, LibraryImage.content_hash == item.content_hash)):
                raise HTTPException(409, '图片已删除、变更或移出图片集，请新建批次')
            item.status='pending'; item.attempt+=1; item.error=None; changed+=1
    await db.commit()
    return dict(changed_count=changed)


def _vector_norm(value, dimensions):
    if not isinstance(value, list) or len(value) != dimensions:
        raise HTTPException(502, f'Embedding必须返回完整{dimensions}维有限数值向量')
    try:
        return embedding_norm(value, dimensions)
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from None


def full_vector(value, dimensions=2048):
    _vector_norm(value, dimensions)
    return value


async def embedding(config, *, content=None, text=None, client):
    multimodal = image_content(content, IMAGE_PROMPT) if content is not None else [{'type':'text','text':text}]
    data = await response_json(client, 'POST', config.base_url + config.endpoint, headers=headers(config),
                               timeout=config.timeout_seconds, json=dict(model=config.model_name,
                               messages=[dict(role='user',content=multimodal)], encoding_format='float'))
    try: return full_vector(data['data'][0]['embedding'])
    except (KeyError, IndexError, TypeError): raise HTTPException(502, 'Embedding响应格式无效')


async def caption(config, content, prompt, client):
    if config.protocol=='jev_decide':raise HTTPException(400,'JEV choice模型仅用于目标属性分析')
    kwargs = dict(headers=headers(config), timeout=config.timeout_seconds)
    if config.protocol == 'model_service':
        kwargs['files'] = {'image':('image.bin',content,'application/octet-stream')}
    else:
        kwargs['json'] = dict(model=config.model_name,messages=[dict(role='user',content=image_content(content,prompt or config.chat_prompts.caption))],
                              temperature=0,max_tokens=512,chat_template_kwargs={'enable_thinking':False})
    data = await response_json(client,'POST',config.base_url+config.endpoint,**kwargs)
    try: value=data['caption'] if config.protocol == 'model_service' else data['choices'][0]['message']['content']
    except (KeyError,IndexError,TypeError): raise HTTPException(502,'描述响应格式无效')
    if not isinstance(value,str) or not value.strip() or len(value)>20000: raise HTTPException(502,'描述文本无效')
    return value.strip()


async def classify_image(config, content, prompt, labels, mode, client):
    cardinality = '恰好一个类别' if mode == 'single' else '一个或多个不重复的类别'
    request = f'{prompt}\n请从 {json.dumps(labels, ensure_ascii=False)} 中选择{cardinality}。仅返回 JSON 对象 {{"labels":["类别"]}}。'
    answer = await caption(config, content, request, client)
    if answer.startswith('```') and answer.endswith('```'):
        answer = answer.partition('\n')[2][:-3].strip()
    try:
        payload = json.loads(answer)
    except (ValueError, RecursionError):
        raise HTTPException(502, '分类模型未返回有效的 JSON') from None
    values = payload.get('labels') if isinstance(payload, dict) else None
    if (not isinstance(values, list) or not values or
            any(not isinstance(value, str) or value not in labels for value in values) or
            len(set(values)) != len(values) or mode == 'single' and len(values) != 1):
        raise HTTPException(502, '分类模型返回了未配置的类别、重复类别或错误的类别数量')
    return values


async def finish_item(sessions, work, description, vector, error):
    async with sessions() as db:
        image = await db.scalar(select(LibraryImage).where(LibraryImage.id == work['image_id'], LibraryImage.tenant_id == work['tenant_id']).with_for_update())
        try:
            if image is None: raise HTTPException(409,'图片已删除')
            if image.content_hash!=work['content_hash']: raise HTTPException(409,'图片内容已变更，请新建批次')
            conditions = await image_scope(db,work['tenant_id'],work['collection_id'])
            if not await db.scalar(select(LibraryImage.id).where(*conditions,LibraryImage.id==image.id)): raise HTTPException(409,'图片已移出图片集')
            if work['collection_id']:
                member=await db.scalar(select(ImageCollectionMember).where(ImageCollectionMember.collection_id==work['collection_id'],
                    ImageCollectionMember.image_id==image.id).with_for_update())
                if member is None: raise HTTPException(409,'图片已移出图片集')
            await validate_snapshots(db,work['tenant_id'],[work['caption_model'],work['embedding_model']])
        except HTTPException as exc: error=exc.detail
        await db.scalar(select(ImageSemanticJob).where(ImageSemanticJob.id==work['job_id']).with_for_update())
        item = await db.scalar(select(ImageSemanticItem).where(ImageSemanticItem.id==work['item_id']).with_for_update())
        if item is None or item.status!='running' or item.attempt!=work['attempt']:
            return
        if error:
            item.status='failed';item.error=error
        else:
            item.caption=description;item.status='completed';item.error=None
            if vector is not None:
                snapshot=work['embedding_model']
                row=await db.scalar(select(ImageSemanticVector).where(ImageSemanticVector.image_id==image.id,
                    ImageSemanticVector.model_id==UUID(snapshot['id']),ImageSemanticVector.revision==snapshot['revision'],
                    ImageSemanticVector.dimensions==work['dimensions'],ImageSemanticVector.preprocessing==work['preprocessing']))
                if row is None:
                    row=ImageSemanticVector(tenant_id=work['tenant_id'],image_id=image.id,model_id=UUID(snapshot['id']),
                        revision=snapshot['revision'],dimensions=work['dimensions'],preprocessing=work['preprocessing'])
                    db.add(row)
                row.vector=vector;row.caption=description;row.content_hash=work['content_hash']
        await db.commit()


async def process_one(sessions, client):
    async with sessions() as db:
        item=await db.scalar(select(ImageSemanticItem).join(ImageSemanticJob).where(ImageSemanticItem.status=='pending')
            .order_by(ImageSemanticJob.created_at,ImageSemanticItem.id).with_for_update(of=ImageSemanticItem,skip_locked=True).limit(1))
        if item is None:return False
        job=await db.get(ImageSemanticJob,item.job_id)
        item.status='running';item.attempt+=1
        image=await db.get(LibraryImage,item.image_id) if item.image_id else None
        work=dict(item_id=item.id,job_id=job.id,image_id=item.image_id,tenant_id=job.tenant_id,collection_id=job.collection_id,
            attempt=item.attempt,caption_model=job.caption_model,embedding_model=job.embedding_model,
            dimensions=job.dimensions,preprocessing=job.preprocessing,prompt=job.prompt,content_hash=item.content_hash,
            path=image.blob_path if image and image.content_hash==item.content_hash else None)
        await db.commit()
    description=vector=error=None
    try:
        if not work['path']:raise HTTPException(409,'图片已删除或内容已变更，请新建批次')
        async with sessions() as db:
            configs=await validate_snapshots(db,work['tenant_id'],[work['caption_model'],work['embedding_model']])
        with await get_storage().get_file(work['path']) as file:content=file.read()
        if work['caption_model']:description=await caption(configs[work['caption_model']['id']],content,work['prompt'],client)
        if work['embedding_model']:vector=await embedding(configs[work['embedding_model']['id']],content=content,client=client)
    except asyncio.CancelledError:
        raise
    except HTTPException as exc:error=str(exc.detail)[:500]
    except (OSError, ValueError):error='图片无法读取或模型结果无效，原图已保留，可重试'
    except Exception as exc:
        logger.warning('Semantic item %s failed: %s', work['item_id'], type(exc).__name__)
        error=f'语义推理异常（{type(exc).__name__}），原图已保留，可重试'
    await finish_item(sessions,work,description,vector,error)
    return True


async def search(db,tenant_id,request,client):
    snapshot=await model_snapshot(db,tenant_id,request.embedding_model_id,'embedding')
    conditions=await image_scope(db,tenant_id,request.collection_id)
    # Freeze membership before inference without loading thousands of JSON vectors.
    candidates = (
        select(ImageSemanticVector.image_id, ImageSemanticVector.content_hash)
        .join(LibraryImage, LibraryImage.id == ImageSemanticVector.image_id)
        .where(*conditions, ImageSemanticVector.content_hash == LibraryImage.content_hash,
               ImageSemanticVector.tenant_id == tenant_id, ImageSemanticVector.model_id == request.embedding_model_id,
               ImageSemanticVector.revision == snapshot['revision'], ImageSemanticVector.dimensions == request.dimensions,
               ImageSemanticVector.preprocessing == PREPROCESSING)
    )
    indexed = dict((await db.execute(candidates.limit(MAX_INDEX_RECORDS + 1))).all())
    if len(indexed)>MAX_INDEX_RECORDS:raise HTTPException(409,'当前索引超过5000条，无法执行精确检索，请选择更小的图片集；未截断结果')
    content=None
    if request.image_id:
        image = (await db.execute(select(LibraryImage.blob_path, LibraryImage.content_hash)
                                  .where(*conditions, LibraryImage.id == request.image_id))).one_or_none()
        if image is None:raise HTTPException(404,'查询图片不存在或不属于所选图片集')
        with await get_storage().get_file(image.blob_path) as file:content=file.read()
    configs=await validate_snapshots(db,tenant_id,[snapshot],lock=False)
    # Release the read transaction during remote inference; recheck config before responding.
    await db.rollback()
    query=await embedding(configs[snapshot['id']],content=content,text=request.text,client=client)
    await validate_snapshots(db,tenant_id,[snapshot])
    current_scope = await image_scope(db, tenant_id, request.collection_id)
    if request.image_id:
        current_hash = await db.scalar(select(LibraryImage.content_hash).where(*current_scope, LibraryImage.id == request.image_id))
        if current_hash != image.content_hash:
            raise HTTPException(409, '查询期间图片已变更、删除或移出图片集，请重新检索')
    norm = math.hypot(*query)
    unit_query = [v / norm for v in query]
    hits = []
    # Rerun the scoped query after inference. Retain only the best captions from each batch.
    vectors = candidates.add_columns(LibraryImage.original_name, ImageSemanticVector.caption, ImageSemanticVector.vector)
    stream = await db.stream(vectors.where(ImageSemanticVector.image_id.in_(list(indexed))).execution_options(yield_per=64))
    try:
        async for batch in stream.partitions():
            for image_id, content_hash, name, caption, vector in batch:
                if indexed.get(image_id) != content_hash:
                    continue
                vector_norm = _vector_norm(vector, request.dimensions)
                score = math.fsum(a * (b / vector_norm) for a, b in zip(unit_query, vector))
                hits.append(dict(image_id=str(image_id), original_name=name, caption=caption, score=max(-1, min(1, score))))
            hits.sort(key=lambda hit: (-hit['score'], hit['image_id']))
            del hits[request.top_k:]
    finally:
        await stream.close()
    return dict(items=hits, indexed_count=len(indexed), limit=MAX_INDEX_RECORDS,
        space=dict(model_id=snapshot['id'],revision=snapshot['revision'],dimensions=request.dimensions,preprocessing=PREPROCESSING),
        warning='相似度仅用于检索，不代表标注正确性')


async def recover_running(sessions):
    async with sessions() as db:
        await db.execute(update(ImageSemanticItem).where(ImageSemanticItem.status=='running').values(status='failed',
            attempt=ImageSemanticItem.attempt+1,error='服务重启导致推理中断，原图已保留，请重试'))
        await db.commit()


async def run_worker(sessions):
    async with httpx.AsyncClient(follow_redirects=False) as client:
        while True:
            try:
                if not await process_one(sessions,client):await asyncio.sleep(1)
            except asyncio.CancelledError:raise
            except Exception as exc:
                logger.error('Semantic worker failed: %s',type(exc).__name__)
                await asyncio.sleep(1)


async def start_worker():
    global _worker
    if _worker and not _worker.done():return
    from database import AsyncSessionLocal
    # shortcut: single backend process only; use leases before deploying multiple instances.
    await recover_running(AsyncSessionLocal)
    _worker=asyncio.create_task(run_worker(AsyncSessionLocal))


async def stop_worker():
    global _worker
    if _worker:
        _worker.cancel()
        try:await _worker
        except asyncio.CancelledError:pass
        _worker=None
