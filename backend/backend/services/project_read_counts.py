"""Short-lived display counts after project access and scope checks."""
import asyncio
from collections import OrderedDict
from time import monotonic
from weakref import WeakValueDictionary

from sqlalchemy import event
from sqlalchemy.orm import Session

from models import Annotation, Asset, Project

_locks = WeakValueDictionary()
_counts = OrderedDict()


@event.listens_for(Session, 'after_flush')
def _track_annotations(session, context):
    # Rejection and label mapping can change stats without changing project counters.
    for group in (session.new, session.dirty, session.deleted):
        for row in group:
            if isinstance(row, (Annotation, Asset, Project)):
                project_id = row.id if isinstance(row, Project) else row.project_id
                session.info.setdefault('annotation_count_changes', set()).add(project_id)


@event.listens_for(Session, 'after_commit')
def _expire_counts(session):
    if session.in_nested_transaction():
        return
    changed = session.info.pop('annotation_count_changes', None)
    if changed:
        for key in tuple(_counts):
            if key[2] in changed:
                _counts.pop(key, None)


def count_lock(key):
    return _locks.setdefault((asyncio.get_running_loop(), key), asyncio.Lock())


async def project_counts(db, project, scope, statement):
    async def read():
        return tuple((await db.execute(statement)).one())
    return await cached_project_summary(db, project, scope, read)


async def cached_project_summary(db, project, scope, read):
    key = (db.get_bind(), project.tenant_id, project.id, scope)
    version = (project.updated_at, project.total_assets, project.annotated_count, project.reviewed_count,
               project.task_type, (project.label_schema or {}).get('annotation_scope'))
    async with count_lock(key):
        cached = _counts.get(key)
        if cached and cached[0] == version and monotonic() < cached[1]:
            _counts.move_to_end(key)
            return cached[2]
        # Invalidation during a slow read must also discard the late result.
        _counts[key] = None
        if len(_counts) > 256:
            _counts.popitem(last=False)
        counts = await read()
        # Workflow membership can change without changing project counters. Only cache display data.
        if key in _counts:
            _counts[key] = (version, monotonic() + 5, counts)
            _counts.move_to_end(key)
        return counts
