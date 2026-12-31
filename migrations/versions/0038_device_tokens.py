"""Phones that run one of our apps, for notifications through Firebase.

Each row belongs to one signed-in session: the sender skips an expired one, and signing out removes it.

Revision ID: 0038
Revises: 0037
"""
import sqlalchemy as sa
from alembic import op

revision = '0038'
down_revision = '0037'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'device_tokens',
        sa.Column('id', sa.BigInteger, primary_key=True),
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('token', sa.Text, nullable=False, unique=True),
        sa.Column('platform', sa.Text, nullable=False),
        sa.Column('session_jti', sa.Text, nullable=False),
        sa.Column('session_expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("platform IN ('android', 'ios')", name='ck_device_tokens_platform'),
    )
    op.create_index('ix_device_tokens_user', 'device_tokens', ['user_id'])
    op.create_index('ix_device_tokens_session', 'device_tokens', ['session_jti'])
    op.execute('ALTER TABLE device_tokens ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_table('device_tokens')
