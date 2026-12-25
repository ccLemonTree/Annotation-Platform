"""Retain the history of reversible removals from manual queues."""
from alembic import op
import sqlalchemy as sa

revision = '066'
down_revision = '065'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('queue_exclusions',
        sa.Column('batch_id', sa.Uuid(), primary_key=True),
        sa.Column('asset_id', sa.Uuid(), sa.ForeignKey('assets.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('reason', sa.String(200), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('restored_by', sa.BigInteger()),
        sa.Column('restored_at', sa.DateTime()))
    op.create_index('ix_queue_exclusions_asset', 'queue_exclusions', ['asset_id'])
    op.create_index('uq_queue_exclusions_active', 'queue_exclusions', ['asset_id'], unique=True,
                    postgresql_where=sa.text('restored_at IS NULL'), sqlite_where=sa.text('restored_at IS NULL'))


def downgrade():
    op.drop_table('queue_exclusions')
