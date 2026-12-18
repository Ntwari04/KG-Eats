"""Restaurants apply to join, and every restaurant has a payout number.

restaurant_applications holds one application per person (user_id is the key; applying again after a rejection
replaces it). It names the restaurant, its owner, where it is and the mobile-money number its money goes to. An
admin approves it, which creates the restaurant with the commission the admin chose and makes the person a
restaurant owner, or rejects it with a reason.

restaurants.payout_phone is where the restaurant's payouts are sent. Restaurants that existed before this migration
get their owner's sign-in number, the only number we have for them.

Row security is on, like every other table (see 0021).

Revision ID: 0025
Revises: 0024
"""
import sqlalchemy as sa
from alembic import op

revision = '0025'
down_revision = '0024'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'restaurant_applications',
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('restaurant_name', sa.Text, nullable=False),
        sa.Column('owner_name', sa.Text, nullable=False),
        sa.Column('lat', sa.Float(53), nullable=False),
        sa.Column('lng', sa.Float(53), nullable=False),
        sa.Column('payout_phone', sa.Text, nullable=False),
        sa.Column('status', sa.Text, nullable=False),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True)),
        sa.Column('decided_by', sa.Text, sa.ForeignKey('users.id')),
        sa.Column('decision_reason', sa.Text),
        sa.Column('restaurant_id', sa.Text, sa.ForeignKey('restaurants.id')),
        sa.CheckConstraint("status IN ('pending','approved','rejected')", name='ck_restaurant_applications_status'),
        sa.CheckConstraint('lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180',
                           name='ck_restaurant_applications_point'),
        sa.CheckConstraint("(status = 'approved') = (restaurant_id IS NOT NULL)",
                           name='ck_restaurant_applications_restaurant'),
    )
    op.create_index('ix_restaurant_applications_status', 'restaurant_applications', ['status', 'submitted_at'])
    op.execute('ALTER TABLE public.restaurant_applications ENABLE ROW LEVEL SECURITY')
    op.add_column('restaurants', sa.Column('payout_phone', sa.Text))
    op.execute('UPDATE restaurants r SET payout_phone = u.phone FROM users u WHERE u.id = r.owner_id')


def downgrade():
    op.drop_column('restaurants', 'payout_phone')
    op.drop_index('ix_restaurant_applications_status', table_name='restaurant_applications')
    op.drop_table('restaurant_applications')
