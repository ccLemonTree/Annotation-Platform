"""Reserve a pending asset for one reviewer at a time."""
from alembic import op
import sqlalchemy as sa

revision = '064'
down_revision = '063'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('review_claims',
        sa.Column('asset_id', sa.Uuid(), sa.ForeignKey('assets.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('user_id', sa.BigInteger(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('token', sa.Uuid(), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False))


def downgrade():
    op.drop_table('review_claims')
