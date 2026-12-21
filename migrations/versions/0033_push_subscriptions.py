"""Web push (app/push.py). push_subscriptions holds the browsers a person allowed to show notifications on a locked
phone: the push service's address (endpoint) and the browser's two public keys. A browser the push service says is
gone is removed. notifications.pushed_at marks a note that was handed to the push sender, so each note is pushed at
most once, whichever site's sender picks it up first. Row security is on.

Revision ID: 0033
Revises: 0032
"""
import sqlalchemy as sa
from alembic import op

revision = '0033'
down_revision = '0032'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'push_subscriptions',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('endpoint', sa.Text, nullable=False, unique=True),
        sa.Column('p256dh', sa.Text, nullable=False),
        sa.Column('auth', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('last_sent_at', sa.DateTime(timezone=True)),
        sa.Column('failures', sa.Integer, nullable=False, server_default='0'),
        sa.CheckConstraint("endpoint LIKE 'https://%' AND length(endpoint) <= 1000", name='ck_push_endpoint'),
        sa.CheckConstraint('length(p256dh) BETWEEN 80 AND 100 AND length(auth) BETWEEN 16 AND 30',
                           name='ck_push_keys'),
    )
    op.create_index('ix_push_subscriptions_user', 'push_subscriptions', ['user_id'])
    op.execute('ALTER TABLE public.push_subscriptions ENABLE ROW LEVEL SECURITY')
    op.add_column('notifications', sa.Column('pushed_at', sa.DateTime(timezone=True)))
    op.create_index('ix_notifications_unpushed', 'notifications', ['created_at'],
                    postgresql_where=sa.text('pushed_at IS NULL'))


def downgrade():
    op.drop_index('ix_notifications_unpushed', table_name='notifications')
    op.drop_column('notifications', 'pushed_at')
    op.drop_table('push_subscriptions')
