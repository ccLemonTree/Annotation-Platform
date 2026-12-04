"""Index project membership probes from picture collections."""
from alembic import op

revision = '060'
down_revision = '059'
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == 'postgresql':
        with op.get_context().autocommit_block():
            op.execute("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_assets_project_image ON assets (project_id, image_id)")
    else:
        op.execute("CREATE INDEX IF NOT EXISTS ix_assets_project_image ON assets (project_id, image_id)")


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_assets_project_image")
