"""Customers' favourite restaurants.

One row per customer and restaurant (the pair is the key, so adding twice keeps one). Both sides go when the customer
or the restaurant is deleted. Row security is on, like every other table (see 0021).

Revision ID: 0028
Revises: 0027
"""
import sqlalchemy as sa
from alembic import op

revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'favourite_restaurants',
        sa.Column('customer_id', sa.Text, sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('restaurant_id', sa.Text, sa.ForeignKey('restaurants.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
    )
    op.create_index('ix_favourite_restaurants_restaurant', 'favourite_restaurants', ['restaurant_id'])
    op.execute('ALTER TABLE public.favourite_restaurants ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_index('ix_favourite_restaurants_restaurant', table_name='favourite_restaurants')
    op.drop_table('favourite_restaurants')
