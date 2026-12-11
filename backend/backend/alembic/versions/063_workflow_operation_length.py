"""Allow workflow operation names up to 32 characters."""
from alembic import op
import sqlalchemy as sa

revision = '063'
down_revision = '062'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('project_work_jobs', 'operation', type_=sa.String(32), existing_type=sa.String(20))


def downgrade():
    op.alter_column('project_work_jobs', 'operation', type_=sa.String(20), existing_type=sa.String(32))
