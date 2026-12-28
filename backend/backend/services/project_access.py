"""Project membership shared by annotation reads and writes."""
from sqlalchemy import func, select, true
from fastapi import HTTPException
from models import Annotation, Project, Asset, ProjectMember, LibraryImage


async def project_name_exists(db, tenant_id, name):
    # Project creation, renaming and vector test datasets share the same namespace.
    if db.get_bind().dialect.name == 'postgresql':
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f'project-name:{tenant_id}:{name}'))))
    existing = select(Project.id).where(Project.tenant_id == tenant_id, func.trim(Project.project_name) == name)
    return await db.scalar(existing.limit(1)) is not None


def project_condition(db):
    user=db.info.get('current_user')
    if user is None or user['role']=='admin':return true()
    return (Project.tenant_id==user['tenant_id']) & Project.id.in_(
        select(ProjectMember.project_id).where(ProjectMember.user_id==user['id']))


def reviewer_scope(db, reviewer_id=None):
    user = db.info.get('current_user')
    if user and user['role'] != 'admin':
        if reviewer_id is not None and reviewer_id != user['id']:
            raise HTTPException(403, '只能查看本人审核的结果')
        return user['id']
    return reviewer_id


def visible_annotation(db, row=Annotation):
    reviewer = reviewer_scope(db)
    if reviewer is None:
        return true()
    # Pending work remains shared. A mixed version can already have one reviewed kind.
    unreviewed = func.coalesce(row.review_status, 'pending') == 'pending'
    for kind in ('image', 'detection'):
        unreviewed &= func.coalesce(row.review_by_kind[kind].as_string(), 'pending') == 'pending'
    return unreviewed | row.reviewer_id.is_not_distinct_from(reviewer)


def visible_asset(db, asset_id=Asset.id):
    if reviewer_scope(db) is None:
        return true()
    from sqlalchemy.orm import aliased
    latest = aliased(Annotation)
    return ~select(1).where(latest.asset_id == asset_id, latest.is_latest,
                            ~visible_annotation(db, latest)).correlate_except(latest).exists()


def image_condition(db):
    user=db.info.get('current_user')
    if user is None or user['role']=='admin':return true()
    return select(Asset.id).join(Project).where(Asset.image_id==LibraryImage.id,project_condition(db),visible_asset(db)).exists()
