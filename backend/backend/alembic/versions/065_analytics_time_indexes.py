"""Index cross-project date ranges and historical rejections without blocking reviewers."""
from alembic import op

revision = '065'
down_revision = '064'
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.execute("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ann_events_created ON annotation_events (created_at)")
        op.execute("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ann_events_reject ON annotation_events (project_id,asset_id) WHERE action='reject'")
        op.execute("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_annotations_latest_created ON annotations (created_at) WHERE is_latest=true")


def downgrade():
    with op.get_context().autocommit_block():
        for index in ('ix_annotations_latest_created', 'ix_ann_events_reject', 'ix_ann_events_created'):
            op.drop_index(index, postgresql_concurrently=True, if_exists=True)
