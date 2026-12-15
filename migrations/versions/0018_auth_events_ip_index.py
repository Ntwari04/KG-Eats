"""An index on auth_events.ip, so filtering the sign-in trail by address stays fast as it grows.

Revision ID: 0018
Revises: 0017
"""
from alembic import op

revision = '0018'
down_revision = '0017'
branch_labels = None
depends_on = None


def upgrade():
    op.create_index('ix_auth_events_ip', 'auth_events', ['ip', 'id'])


def downgrade():
    op.drop_index('ix_auth_events_ip', table_name='auth_events')
