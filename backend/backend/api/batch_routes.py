"""
批量操作API路由
提供资产和标注的批量操作功能
"""
from collections import Counter, defaultdict
from itertools import batched
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import any_, delete, literal, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from typing import List
from uuid import UUID

from database import get_db_session as get_db
from models.user import User
from models.project import Project
from models.asset import Asset
from models.annotation import Annotation
from api.deps import get_current_user, get_tenant_id
from pydantic import BaseModel
from services.annotations import locked_annotation, review, remove
from services.image_library import iter_id_conditions
from services.project_access import project_condition
from services.annotation_inputs import annotation_conditions


router = APIRouter()


async def scoped_annotation_ids(db, annotation_ids, tenant_id):
    unique_ids = sorted(set(annotation_ids))
    ids = []
    for cond in iter_id_conditions(db, Annotation.id, unique_ids):
        result = await db.execute(select(Annotation.id).join(Asset).join(Project).where(
            cond, Project.tenant_id == tenant_id, project_condition(db)))
        ids.extend(result.scalars().all())
    if len(ids) != len(unique_ids):
        raise HTTPException(status_code=404, detail="未找到可操作的标注")
    # Acquire every asset before counter updates, matching single-write lock order.
    for cond in iter_id_conditions(db, Annotation.id, sorted(ids)):
        await db.execute(select(Asset).join(Project).join(Annotation, Annotation.asset_id == Asset.id).where(
            cond, Project.tenant_id == tenant_id)
            .order_by(Asset.project_id, Asset.id).with_for_update(of=Asset))
    return ids


class BatchOperationResponse(BaseModel):
    """批量操作响应"""
    success: bool
    affected_count: int
    message: str


@router.post("/assets/update-status", response_model=BatchOperationResponse)
async def batch_update_asset_status(
    asset_ids: List[UUID],
    new_status: str = Query(..., description="新状态: pending/annotating/completed/reviewed"),
    tenant_id: int = Depends(get_tenant_id),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    批量更新资产状态

    - **asset_ids**: 资产ID列表
    - **new_status**: 新的标注状态
    """
    if not asset_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="资产ID列表不能为空"
        )

    # 验证状态值
    valid_statuses = ["pending", "annotating", "completed", "reviewed"]
    if new_status not in valid_statuses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效的状态值，支持: {', '.join(valid_statuses)}"
        )

    # 验证资产属于当前租户
    valid_asset_ids = []
    for cond in iter_id_conditions(db, Asset.id, sorted(set(asset_ids))):
        result = await db.execute(select(Asset.id).join(Project).where(cond, Project.tenant_id == tenant_id))
        valid_asset_ids.extend(row[0] for row in result.all())

    if not valid_asset_ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到属于当前租户的资产"
        )

    assets = []
    for cond in iter_id_conditions(db, Asset.id, sorted(valid_asset_ids)):
        assets.extend((await db.execute(select(Asset).where(cond)
            .order_by(Asset.project_id, Asset.id).with_for_update(of=Asset))).scalars().all())
    latest_by_asset = {}
    for cond in iter_id_conditions(db, Annotation.asset_id, [a.id for a in assets]):
        for ann in (await db.scalars(select(Annotation).where(cond, Annotation.is_latest.is_(True)))).all():
            latest_by_asset[ann.asset_id] = ann
    for asset in assets:
        latest = latest_by_asset.get(asset.id)
        expected = ('reviewed' if latest.review_status == 'approved' else 'completed') if latest else None
        if (latest and new_status != expected) or (not latest and new_status in ('completed','reviewed')):
            raise HTTPException(409, '资产状态由最新标注和审核决定，请从标注工作台操作')

    # 批量更新状态
    for cond in iter_id_conditions(db, Asset.id, valid_asset_ids):
        await db.execute(update(Asset).where(cond).values(annotation_status=new_status))
    await db.commit()

    return BatchOperationResponse(
        success=True,
        affected_count=len(valid_asset_ids),
        message=f"成功更新 {len(valid_asset_ids)} 个资产的状态为 {new_status}"
    )


@router.post("/assets/delete", response_model=BatchOperationResponse)
async def batch_delete_assets(
    asset_ids: List[UUID],
    negative_project_id: UUID | None = None,
    tenant_id: int = Depends(get_tenant_id),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    批量删除资产

    - 会级联删除相关的标注数据
    - 不删除物理文件（零拷贝架构）
    """
    return await delete_asset_ids(db,tenant_id,asset_ids,negative_project_id)


async def delete_asset_ids(db,tenant_id,asset_ids,negative_project_id,*,strict=False):
    if not asset_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="资产ID列表不能为空"
        )

    ids = sorted(set(asset_ids))
    if db.get_bind().dialect.name == 'postgresql':
        conditions = (Asset.id == any_(literal(ids, type_=ARRAY(Asset.id.type))),)
    else:
        conditions = (Asset.id.in_(batch) for batch in batched(ids, 500))

    negative_scope = []
    if negative_project_id is not None:
        project = await db.scalar(select(Project).where(
            Project.id == negative_project_id, Project.tenant_id == tenant_id, project_condition(db)))
        if project is None:
            raise HTTPException(404, '项目不存在')
        negative_scope = [Asset.project_id == project.id, *annotation_conditions(db, project, 'negative')]

    counts = defaultdict(Counter)
    for condition in conditions:
        targets = (select(Asset.id).join(Project)
            .where(condition, Project.tenant_id == tenant_id, project_condition(db))
            .order_by(Asset.project_id, Asset.id).with_for_update(of=Asset))
        if negative_scope:
            # Take a fresh annotation snapshot after any concurrent editor releases the asset.
            await db.execute(targets.where(Asset.project_id == negative_project_id))
        targets = targets.where(*negative_scope).cte('locked_assets')
        # Database foreign keys preserve the same cascades as deleting each asset.
        result = await db.execute(delete(Asset).where(Asset.id.in_(select(targets.c.id)))
            .returning(Asset.project_id, Asset.annotation_status).execution_options(synchronize_session=False))
        for project_id, annotation_status in result:
            counts[project_id][annotation_status] += 1

    if (negative_scope or strict) and sum(group.total() for group in counts.values()) != len(ids):
        await db.rollback()
        if strict:
            raise HTTPException(409,'筛选范围已变化，本次未删除任何图片，请重新预览')
        raise HTTPException(409, '部分图片已移除或不再是负样本，本次未删除任何图片，请刷新后重新筛选')
    if not counts:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到属于当前租户的资产"
        )

    deleted_count = 0
    for project_id, statuses in sorted(counts.items()):
        total = statuses.total()
        await db.execute(update(Project).where(Project.id == project_id).values(
            total_assets=Project.total_assets - total,
            annotated_count=Project.annotated_count - statuses['completed'] - statuses['reviewed'],
            reviewed_count=Project.reviewed_count - statuses['reviewed']))
        deleted_count += total

    await db.commit()

    return BatchOperationResponse(
        success=True,
        affected_count=deleted_count,
        message=f"成功删除 {deleted_count} 个资产"
    )


@router.post("/annotations/approve", response_model=BatchOperationResponse)
async def batch_approve_annotations(
    annotation_ids: List[UUID],
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_tenant_id),
    current_user: User = Depends(get_current_user)
):
    """
    批量审核通过标注

    - **annotation_ids**: 标注ID列表
    """
    if not annotation_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="标注ID列表不能为空"
        )

    annotation_ids = await scoped_annotation_ids(db, annotation_ids, tenant_id)
    for annotation_id in sorted(annotation_ids):
        annotation, asset = await locked_annotation(db, annotation_id, tenant_id)
        await review(db, annotation, asset, True, None, current_user.id)
    await db.commit()
    affected_count = len(annotation_ids)

    return BatchOperationResponse(
        success=True,
        affected_count=affected_count,
        message=f"成功审核通过 {affected_count} 个标注"
    )


@router.post("/annotations/reject", response_model=BatchOperationResponse)
async def batch_reject_annotations(
    annotation_ids: List[UUID],
    reason: str = Query(None, description="拒绝原因"),
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_tenant_id),
    current_user: User = Depends(get_current_user)
):
    """
    批量拒绝标注

    - **annotation_ids**: 标注ID列表
    - **reason**: 拒绝原因
    """
    if not annotation_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="标注ID列表不能为空"
        )

    annotation_ids = await scoped_annotation_ids(db, annotation_ids, tenant_id)
    for annotation_id in sorted(annotation_ids):
        annotation, asset = await locked_annotation(db, annotation_id, tenant_id)
        await review(db, annotation, asset, False, reason, current_user.id)
    await db.commit()
    affected_count = len(annotation_ids)

    return BatchOperationResponse(
        success=True,
        affected_count=affected_count,
        message=f"成功拒绝 {affected_count} 个标注"
    )


@router.post("/annotations/delete", response_model=BatchOperationResponse)
async def batch_delete_annotations(
    annotation_ids: List[UUID],
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(get_tenant_id),
    current_user: User = Depends(get_current_user)
):
    """
    批量删除标注

    - **annotation_ids**: 标注ID列表
    """
    if not annotation_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="标注ID列表不能为空"
        )

    annotation_ids = await scoped_annotation_ids(db, annotation_ids, tenant_id)

    for annotation_id in sorted(annotation_ids):
        annotation, asset = await locked_annotation(db, annotation_id, tenant_id)
        await remove(db, annotation, asset, current_user.id)
    await db.commit()
    deleted_count = len(annotation_ids)

    return BatchOperationResponse(
        success=True,
        affected_count=deleted_count,
        message=f"成功删除 {deleted_count} 个标注"
    )
