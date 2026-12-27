"""Pickup and delivery codes (app/handover.py): one row per order with both codes, the wrong tries used on each, and
the reason when an admin completed a step without the code. Kept apart from orders so that no order query can return a
code by accident. Row security is on.

Revision ID: 0035
Revises: 0034
"""
import sqlalchemy as sa
from alembic import op

revision = '0035'
down_revision = '0034'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'order_handovers',
        sa.Column('order_id', sa.Text, sa.ForeignKey('orders.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('pickup_code', sa.Text, nullable=False),
        sa.Column('delivery_code', sa.Text, nullable=False),
        sa.Column('pickup_tries', sa.Integer, nullable=False, server_default='0'),
        sa.Column('delivery_tries', sa.Integer, nullable=False, server_default='0'),
        sa.Column('pickup_override_reason', sa.Text),
        sa.Column('delivery_override_reason', sa.Text),
    )
    op.execute('ALTER TABLE public.order_handovers ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_table('order_handovers')
