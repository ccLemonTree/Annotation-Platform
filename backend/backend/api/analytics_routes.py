"""Tenant-scoped quality and human activity endpoints. Parent mounts /api/analytics."""
from datetime import datetime
from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user
from database import get_db_session
from models.user import User
from schemas.analytics import ActivityHeartbeat, ActivityReceipt, AnalyticsRange
from services.annotation_analytics import annotation_analytics, record_activity
from api.asset_routes import scoped_project

router = APIRouter()


@router.get('')
async def analytics(project_id: UUID | None = None, start: datetime | None = None, end: datetime | None = None,
                    section: Literal['all', 'workload', 'quality'] = 'all',
                    utc_offset_minutes: int = 480,
                    db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user)):
    try:
        window = AnalyticsRange(start=start, end=end, utc_offset_minutes=utc_offset_minutes)
    except ValueError:
        raise HTTPException(422, '请检查时区偏移和日期范围，开始时间必须早于结束时间')
    return await annotation_analytics(db, user, project_id, window, section)


@router.post('/activity', response_model=ActivityReceipt)
async def activity(data: ActivityHeartbeat, db: AsyncSession = Depends(get_db_session), user: User = Depends(get_current_user)):
    await scoped_project(db,data.project_id,user.tenant_id)
    result = await record_activity(db, user, data)
    await db.commit()
    return result
