"""Food discovery metadata, customer favorites, saved addresses, and order item notes.

Adds:
- restaurants: cuisine, prep_time_minutes, rating_tenths, image_url
- menu_items: category, description, image_url, rating_tenths, popular, recommended, options_json
- users: full_name, preferred_payer_phone
- orders: customer_name, delivery_instructions
- order_items: option_label, note
- customer_favorites(user_id, item_id, created_at)
- customer_addresses(id, user_id, label, landmark, lat, lng, created_at)

Revision ID: 0019
Revises: 0018
"""
from alembic import op
import sqlalchemy as sa

revision = '0019'
down_revision = '0018'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('full_name', sa.Text))
    op.add_column('users', sa.Column('preferred_payer_phone', sa.Text))

    op.add_column('restaurants', sa.Column('cuisine', sa.Text, nullable=False, server_default='Rwandan Kitchen'))
    op.add_column('restaurants', sa.Column('prep_time_minutes', sa.Integer, nullable=False, server_default='25'))
    op.add_column('restaurants', sa.Column('rating_tenths', sa.Integer))
    op.add_column('restaurants', sa.Column('image_url', sa.Text))
    op.create_check_constraint(
        'ck_restaurants_prep_time', 'restaurants', 'prep_time_minutes BETWEEN 5 AND 180')
    op.create_check_constraint(
        'ck_restaurants_rating', 'restaurants', 'rating_tenths IS NULL OR (rating_tenths BETWEEN 10 AND 50)')

    op.add_column('menu_items', sa.Column('category', sa.Text, nullable=False, server_default='African Food'))
    op.add_column('menu_items', sa.Column('description', sa.Text, nullable=False, server_default=''))
    op.add_column('menu_items', sa.Column('image_url', sa.Text))
    op.add_column('menu_items', sa.Column('rating_tenths', sa.Integer))
    op.add_column('menu_items', sa.Column('popular', sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column('menu_items', sa.Column('recommended', sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column('menu_items', sa.Column('options_json', sa.Text, nullable=False, server_default='[]'))
    op.create_check_constraint(
        'ck_menu_items_rating', 'menu_items', 'rating_tenths IS NULL OR (rating_tenths BETWEEN 10 AND 50)')
    op.create_index('ix_menu_items_category', 'menu_items', ['category', 'restaurant_id'])

    op.add_column('orders', sa.Column('customer_name', sa.Text, nullable=False, server_default=''))
    op.add_column('orders', sa.Column('delivery_instructions', sa.Text, nullable=False, server_default=''))

    op.add_column('order_items', sa.Column('option_label', sa.Text, nullable=False, server_default=''))
    op.add_column('order_items', sa.Column('note', sa.Text, nullable=False, server_default=''))

    op.create_table(
        'customer_favorites',
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('item_id', sa.Text, sa.ForeignKey('menu_items.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint('user_id', 'item_id'),
    )
    op.create_index('ix_customer_favorites_user', 'customer_favorites', ['user_id', 'created_at'])

    op.create_table(
        'customer_addresses',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('label', sa.Text, nullable=False),
        sa.Column('landmark', sa.Text, nullable=False, server_default=''),
        sa.Column('lat', sa.Float, nullable=False),
        sa.Column('lng', sa.Float, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('lat BETWEEN -90 AND 90', name='ck_customer_addresses_lat'),
        sa.CheckConstraint('lng BETWEEN -180 AND 180', name='ck_customer_addresses_lng'),
    )
    op.create_index('ix_customer_addresses_user', 'customer_addresses', ['user_id', 'created_at'])


def downgrade():
    op.drop_index('ix_customer_addresses_user', table_name='customer_addresses')
    op.drop_table('customer_addresses')
    op.drop_index('ix_customer_favorites_user', table_name='customer_favorites')
    op.drop_table('customer_favorites')

    op.drop_column('order_items', 'note')
    op.drop_column('order_items', 'option_label')

    op.drop_column('orders', 'delivery_instructions')
    op.drop_column('orders', 'customer_name')

    op.drop_index('ix_menu_items_category', table_name='menu_items')
    op.drop_constraint('ck_menu_items_rating', 'menu_items', type_='check')
    op.drop_column('menu_items', 'options_json')
    op.drop_column('menu_items', 'recommended')
    op.drop_column('menu_items', 'popular')
    op.drop_column('menu_items', 'rating_tenths')
    op.drop_column('menu_items', 'image_url')
    op.drop_column('menu_items', 'description')
    op.drop_column('menu_items', 'category')

    op.drop_constraint('ck_restaurants_rating', 'restaurants', type_='check')
    op.drop_constraint('ck_restaurants_prep_time', 'restaurants', type_='check')
    op.drop_column('restaurants', 'image_url')
    op.drop_column('restaurants', 'rating_tenths')
    op.drop_column('restaurants', 'prep_time_minutes')
    op.drop_column('restaurants', 'cuisine')

    op.drop_column('users', 'preferred_payer_phone')
    op.drop_column('users', 'full_name')
