"""Short, renewable reservations for the existing project review queue."""
from datetime import datetime, timedelta
from uuid import UUID, uuid4
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import tuple_, and_, delete, func, select, update, true
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from api.asset_routes import asset_conditions, scoped_asset, scoped_project
from api.deps import get_current_user
from services.project_access import visible_annotation
from database import get_db_session
from models import Annotation, Asset, User
from models.annotation import ReviewClaim
from schemas.object_attributes import AttributeFilters
from schemas.annotation import Queue, AnnotationResponse
from services.project_work import prioritize_review
from services.annotation_scope import in_manual_queue, eligible_assets, crops_only
from services.project_workflow import dataset_scope

router = APIRouter(prefix='/review-claims')
TTL = timedelta(minutes=5)


class Reservation(BaseModel):
    asset_id: UUID
    token: UUID


@router.post('/acquire')
async def acquire(data: Queue, db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user)):
    return await reserve(db, user, data, with_history=data.preview)


async def reserve(db, user, data: Queue, *, with_history=False):
    project = await scoped_project(db, data.project_id, user.tenant_id)
    prioritize_review()
    kind = 'detection' if project.task_type == 'detection' else 'image'
    attrs = AttributeFilters(attribute_key=data.attribute_key, attribute_state=data.attribute_state, attribute_value=data.attribute_value)
    async def filters(seek):
        conditions = await asset_conditions(db, project, 'annotation', data.image_kind, label=data.label, q=data.q,
            review_status='pending', annotation_kind=kind, work_job_id=data.work_job_id, ai_pending=data.ai_pending,
            collection_id=data.collection_id, include_source_collections=True, attributes=attrs,
            scene=data.scene, platform_name=data.platform_name, device_name=data.device_name,
            annotation_source=data.annotation_source, annotation_filter=data.annotation_filter,
            crop_label=data.crop_label, keypoint_status=data.keypoint_status, seek=seek)
        # For detection the pending filter already requires a latest detection version.
        if kind != 'detection':
            current = select(1).where(Annotation.asset_id == Asset.id, Annotation.is_latest == true(),
                                      Annotation.has_project_format(project.task_type))
            conditions.append(current.exists())
        return conditions

    conditions = await filters(True)
    now = datetime.utcnow()
    busy = select(1).where(ReviewClaim.asset_id == Asset.id, ReviewClaim.expires_at > now)
    available = select(Asset.id).where(*conditions, ~busy.exists()).limit(1)
    candidates = available.with_for_update(skip_locked=True)
    insert = pg_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
    for attempt in range(3):
        asset_id = None
        if data.preferred_id and not attempt:
            asset_id = await db.scalar(candidates.where(Asset.id == data.preferred_id))
        if asset_id is None and not data.exact:
            # With no usable hint, allow the planner to start from sparse pending rows.
            fallback = select(Asset.id).where(*await filters(False), ~busy.exists()).limit(1)
            asset_id = await db.scalar(fallback.order_by(Asset.created_at.desc(), Asset.id.desc())
                                       .with_for_update(skip_locked=True))
        if asset_id is None:
            return {'asset_id': None}
        # A competing tab can have committed a lease after the candidate query began.
        if not await db.scalar(select(Asset.id).where(Asset.id == asset_id, *conditions)):
            continue
        values = dict(user_id=user.id, token=uuid4(), expires_at=now + TTL)
        take = insert(ReviewClaim).values(asset_id=asset_id, **values).on_conflict_do_update(
            index_elements=[ReviewClaim.asset_id], set_=values, where=ReviewClaim.expires_at <= now)
        if await db.scalar(take.returning(ReviewClaim.asset_id)):
            result = {'asset_id': asset_id, 'token': values['token']}
            if data.preview:
                # A hint for image prefetch only. Never reserve or lock a second image.
                created = select(Asset.created_at).where(Asset.id == asset_id).correlate(None).scalar_subquery()
                # Bound speculative work even if the rest of a large project is already reviewed.
                nearby = select(Asset.id).where(Asset.project_id == project.id,
                    tuple_(Asset.created_at, Asset.id) < tuple_(created, asset_id)
                ).order_by(Asset.created_at.desc(), Asset.id.desc()).limit(64).correlate(None).subquery()
                result['preview_id'] = await db.scalar(available.join(nearby, nearby.c.id == Asset.id)
                    .order_by(Asset.created_at.desc(), Asset.id.desc()))
            if with_history:
                # Read after acquiring the asset lock. Never serve annotations from an unclaimed preview.
                query = select(Annotation).where(Annotation.asset_id == asset_id, Annotation.project_id == project.id, visible_annotation(db))
                if data.latest_only:
                    query = query.where(Annotation.is_latest == true()).limit(1)
                else:
                    query = query.order_by(Annotation.created_at.desc(), Annotation.version.desc(), Annotation.id).limit(100)
                rows = await db.scalars(query)
                if data.work_job_id:
                    result['verified_job_id'] = data.work_job_id
                result['history'] = [AnnotationResponse.model_validate(row) for row in rows]
            await db.commit()
            return result
    return {'asset_id': None}


def owned(data, user):
    return and_(ReviewClaim.asset_id == data.asset_id, ReviewClaim.user_id == user.id, ReviewClaim.token == data.token)


@router.post('/renew')
async def renew(data: Reservation, db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user)):
    await scoped_asset(db, data.asset_id, user.tenant_id)
    now = datetime.utcnow()
    changed = await db.execute(update(ReviewClaim).where(owned(data, user), ReviewClaim.expires_at > now)
                               .values(expires_at=now + TTL))
    if not changed.rowcount:
        raise HTTPException(409, '审核占用已失效，请重新领取')
    await db.commit()
    return {'renewed': True}


@router.post('/release')
async def release(data: Reservation, db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user)):
    await db.execute(delete(ReviewClaim).where(owned(data, user)))
    await db.commit()
    return {'released': True}


@router.get('/progress')
async def progress(project_id: UUID, db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user),
                   work_job_id: UUID | None = None, image_kind: Literal['all','originals','crops'] = 'all'):
    project = await scoped_project(db, project_id, user.tenant_id)
    kind = 'detection' if project.task_type == 'detection' else 'image'
    scope = await dataset_scope(db, project, work_job_id, image_kind)
    state = Annotation.status_for_query(kind)
    if work_job_id:
        # Already reviewed versions still count, pending versions must belong to this batch.
        pending = await dataset_scope(db, project, work_job_id, 'all', pending_review=True)
        scope.append((state != 'pending') | and_(*pending))
    query = select(state, User.username, func.count(), func.count(ReviewClaim.asset_id)).select_from(Annotation)
    if scope or crops_only(project):
        query=query.join(Asset, Asset.id == Annotation.asset_id).where(eligible_assets(project), *scope)
    if user.role != "admin":
        query = query.where(visible_annotation(db))
    rows = (await db.execute(query
        .outerjoin(User, and_(User.id == Annotation.reviewer_id, User.tenant_id == user.tenant_id))
        .outerjoin(ReviewClaim, and_(ReviewClaim.asset_id == Annotation.asset_id, ReviewClaim.expires_at > datetime.utcnow()))
        .where(Annotation.project_id == project.id, Annotation.is_latest == true(),
               Annotation.has_project_format(project.task_type), in_manual_queue(Annotation.asset_id))
        .group_by(state, User.username))).all()
    counts = {}
    remaining = claimed = 0
    for status, username, total, occupied in rows:
        if status == 'pending':
            remaining += total
            claimed += occupied
        elif username and status in ('approved', 'rejected'):
            counts[username] = counts.get(username, 0) + total
    return {'remaining': remaining, 'claimed': claimed,
            'reviewers': [{'username': name, 'count': counts[name]} for name in sorted(counts)]}
