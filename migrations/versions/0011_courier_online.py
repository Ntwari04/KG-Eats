"""Courier online/offline.

couriers.online says whether the courier wants orders now. Everyone starts offline, including couriers
approved before this change: they switch themselves on. online_changed_at is when it last really changed.
The database refuses an online courier who is not approved, so a suspension can never leave one online.

Revision ID: 0011
Revises: 0010
"""
import sqlalchemy as sa
from alembic import op

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('couriers', sa.Column('online', sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column('couriers', sa.Column('online_changed_at', sa.DateTime(timezone=True)))
    op.create_check_constraint('ck_couriers_online_only_if_approved', 'couriers', "NOT online OR status = 'approved'")


def downgrade():
    op.drop_constraint('ck_couriers_online_only_if_approved', 'couriers')
    op.drop_column('couriers', 'online_changed_at')
    op.drop_column('couriers', 'online')
