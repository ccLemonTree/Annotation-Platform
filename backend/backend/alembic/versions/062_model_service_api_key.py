"""Store encrypted API keys for model services."""
from alembic import op
import sqlalchemy as sa

revision = '062'
down_revision = '061'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('model_services', sa.Column('api_key_encrypted', sa.Text(), nullable=True))


def downgrade():
    op.drop_column('model_services', 'api_key_encrypted')
