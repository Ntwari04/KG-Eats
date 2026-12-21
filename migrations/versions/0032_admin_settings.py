"""Admin settings (app/settings.py). settings holds the values admins changed on the Settings page, one row per
setting (for example 'pricing.delivery_base_rwf'); a setting with no row keeps its value from the config file.
setting_changes is the log: who changed what, from which value to which, when and why. It also records changes to
one restaurant's commission (key 'restaurant.commission_bps' with restaurant_id). Row security is on for both.

Revision ID: 0032
Revises: 0031
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0032'
down_revision = '0031'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'settings',
        sa.Column('key', sa.Text, primary_key=True),
        sa.Column('value', postgresql.JSONB, nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('updated_by', sa.Text, sa.ForeignKey('users.id', ondelete='SET NULL')),
    )
    op.create_table(
        'setting_changes',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('key', sa.Text, nullable=False),
        sa.Column('restaurant_id', sa.Text, sa.ForeignKey('restaurants.id', ondelete='SET NULL')),
        sa.Column('old_value', postgresql.JSONB),
        sa.Column('new_value', postgresql.JSONB, nullable=False),
        sa.Column('reason', sa.Text),
        sa.Column('changed_by', sa.Text, sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('changed_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.CheckConstraint('reason IS NULL OR length(reason) <= 300', name='ck_setting_changes_reason'),
    )
    op.create_index('ix_setting_changes_restaurant', 'setting_changes', ['restaurant_id'])
    op.execute('ALTER TABLE public.settings ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE public.setting_changes ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_index('ix_setting_changes_restaurant', table_name='setting_changes')
    op.drop_table('setting_changes')
    op.drop_table('settings')
