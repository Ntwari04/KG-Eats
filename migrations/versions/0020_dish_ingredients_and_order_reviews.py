"""Dish ingredients, and one star review per delivered order.

- menu_items.ingredients: the owner's comma-separated list, shown on the dish details screen.
- order_reviews: one row per order, 1 to 5 stars, by the order's customer. The restaurant's
  rating_tenths (added in 0019) is the average of these rows, so a rating is never made up.

Revision ID: 0020
Revises: 0019
"""
from alembic import op
import sqlalchemy as sa

revision = '0020'
down_revision = '0019'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('menu_items', sa.Column('ingredients', sa.Text, nullable=False, server_default=''))
    op.create_table(
        'order_reviews',
        sa.Column('order_id', sa.Text, sa.ForeignKey('orders.id'), primary_key=True),
        sa.Column('restaurant_id', sa.Text, sa.ForeignKey('restaurants.id'), nullable=False),
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('stars', sa.Integer, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('stars BETWEEN 1 AND 5', name='ck_order_reviews_stars'),
    )
    op.create_index('ix_order_reviews_restaurant', 'order_reviews', ['restaurant_id'])


def downgrade():
    op.drop_index('ix_order_reviews_restaurant', table_name='order_reviews')
    op.drop_table('order_reviews')
    op.drop_column('menu_items', 'ingredients')
