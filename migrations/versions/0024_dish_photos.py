"""Dish photos uploaded by restaurant owners.

dish_photos has at most one photo per dish (item_id is the key). A new upload replaces the row and gets a new id, so
the public address /app/dish-photos/<id> never changes what it shows and browsers may cache it for good. The photo
goes with its dish (ON DELETE CASCADE).

These live apart from uploaded_files on purpose: those are couriers' identity photos, which only an admin may read
and which retention deletes, while a dish photo is public and stays as long as the dish.

Row security is on, like every other table (see 0021), so Supabase's public API sees nothing.

Revision ID: 0024
Revises: 0023
"""
import sqlalchemy as sa
from alembic import op

revision = '0024'
down_revision = '0023'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'dish_photos',
        sa.Column('item_id', sa.Text, sa.ForeignKey('menu_items.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('id', sa.Uuid, nullable=False, unique=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('content_type', sa.Text, nullable=False),
        sa.Column('size_bytes', sa.Integer, nullable=False),
        sa.Column('sha256', sa.Text, nullable=False),
        sa.Column('data', sa.LargeBinary, nullable=False),
        sa.Column('uploaded_by', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('uploaded_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("content_type IN ('image/jpeg','image/png','image/webp')", name='ck_dish_photos_type'),
        sa.CheckConstraint('size_bytes > 0 AND size_bytes = octet_length(data)', name='ck_dish_photos_size'),
    )
    op.execute('ALTER TABLE public.dish_photos ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_table('dish_photos')
