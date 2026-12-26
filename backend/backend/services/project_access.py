"""Project membership shared by annotation reads and writes."""
from sqlalchemy import func, select, true
from models import Project, Asset, ProjectMember, LibraryImage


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


def image_condition(db):
    user=db.info.get('current_user')
    if user is None or user['role']=='admin':return true()
    return select(Asset.id).join(Project).where(Asset.image_id==LibraryImage.id,project_condition(db)).exists()
