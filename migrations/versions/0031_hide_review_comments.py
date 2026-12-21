"""Hiding a review's comment.

order_reviews.hidden_at / hidden_by: an admin hid the comment from the public restaurant page (app/reviews.py). The
stars still count and the restaurant still reads the comment.

Revision ID: 0031
Revises: 0030
"""
import sqlalchemy as sa
from alembic import op

revision = '0031'
down_revision = '0030'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('order_reviews', sa.Column('hidden_at', sa.DateTime(timezone=True)))
    op.add_column('order_reviews', sa.Column('hidden_by', sa.Text, sa.ForeignKey('users.id', ondelete='SET NULL')))


def downgrade():
    op.drop_column('order_reviews', 'hidden_by')
    op.drop_column('order_reviews', 'hidden_at')
