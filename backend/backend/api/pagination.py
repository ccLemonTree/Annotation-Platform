"""Pagination for task lists ordered by creation time, one result per model ID."""
from sqlalchemy import func, select


async def page_result(db, query, model, pagination, serialize):
    rows = (await db.execute(query.order_by(model.created_at.desc(), model.id)
        .offset(pagination.skip).limit(pagination.limit))).all()
    if len(rows) < pagination.limit and (rows or not pagination.skip):
        total = pagination.skip + len(rows)
    else:
        ids = query.with_only_columns(model.id).order_by(None).subquery()
        total = await db.scalar(select(func.count()).select_from(ids))
    return dict(items=[serialize(*row) for row in rows], total=total,
                page=pagination.page, page_size=pagination.page_size)
