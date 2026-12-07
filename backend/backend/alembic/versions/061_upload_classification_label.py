"""Persist the category of a resumable folder image upload."""
from alembic import op
import sqlalchemy as sa

revision = '061'
down_revision = '060'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('image_uploads', sa.Column('classification_label', sa.String(255), nullable=True))


def downgrade():
    op.drop_column('image_uploads', 'classification_label')
