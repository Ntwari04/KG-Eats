"""Notifications: the in-app inbox (app/notifications.py). One row per note for one person: what happened (kind), a
title, a sentence and a link to the page it is about. read_at is set when the inbox is opened. Notes go with the
person, and after the retention window (config/retention.json, notifications_days). Row security is on.

Revision ID: 0030
Revises: 0029
"""
import sqlalchemy as sa
from alembic import op

revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'notifications',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.Text, nullable=False),
        sa.Column('title', sa.Text, nullable=False),
        sa.Column('body', sa.Text, nullable=False),
        sa.Column('link', sa.Text),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('read_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint("link IS NULL OR link LIKE '/app/%'", name='ck_notifications_link'),
    )
    op.create_index('ix_notifications_user', 'notifications', ['user_id', 'id'])
    op.create_index('ix_notifications_unread', 'notifications', ['user_id'], postgresql_where=sa.text('read_at IS NULL'))
    op.create_index('ix_notifications_created', 'notifications', ['created_at'])
    op.execute('ALTER TABLE public.notifications ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_index('ix_notifications_created', table_name='notifications')
    op.drop_index('ix_notifications_unread', table_name='notifications')
    op.drop_index('ix_notifications_user', table_name='notifications')
    op.drop_table('notifications')
