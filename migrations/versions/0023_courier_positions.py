"""Live courier location: the latest position of each courier.

courier_positions has one row per courier, their most recent position, replaced each time the courier's phone
sends a new one. There is no history. A courier shares a position while they are online or hold a delivery, the
row is removed when they go offline with no delivery or finish their last one, a purge removes any that are left
after retention.courier_positions_hours, and it goes with its courier (ON DELETE CASCADE).

The database refuses a latitude or longitude outside the world and an absurd accuracy. Row security is on, like
every other table (see 0021), so Supabase's public API sees nothing.

Revision ID: 0023
Revises: 0022
"""
import sqlalchemy as sa
from alembic import op

revision = '0023'
down_revision = '0022'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'courier_positions',
        sa.Column('courier_id', sa.Text, sa.ForeignKey('couriers.user_id', ondelete='CASCADE'), primary_key=True),
        sa.Column('lat', sa.Float(53), nullable=False),
        sa.Column('lng', sa.Float(53), nullable=False),
        sa.Column('accuracy_m', sa.Integer),
        sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('lat BETWEEN -90 AND 90', name='ck_courier_positions_lat'),
        sa.CheckConstraint('lng BETWEEN -180 AND 180', name='ck_courier_positions_lng'),
        sa.CheckConstraint('accuracy_m IS NULL OR accuracy_m BETWEEN 0 AND 100000',
                           name='ck_courier_positions_accuracy'),
    )
    op.create_index('ix_courier_positions_recorded_at', 'courier_positions', ['recorded_at'])
    op.execute('ALTER TABLE public.courier_positions ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_index('ix_courier_positions_recorded_at', table_name='courier_positions')
    op.drop_table('courier_positions')
