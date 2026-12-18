"""Payouts: money sent to a restaurant or a courier for what they earned.

An admin presses Pay; the payout is written as pending for the whole amount owed, sent through the payment provider,
and later marked paid or failed when the provider answers. What is owed is earned (delivered orders) minus payouts
that are pending or paid, so a failed payout is owed again and can be retried.

A payee has at most one pending payout at a time (the partial unique index), so pressing Pay twice, or two admins at
once, cannot send the same money twice.

Row security is on, like every other table (see 0021).

Revision ID: 0026
Revises: 0025
"""
import sqlalchemy as sa
from alembic import op

revision = '0026'
down_revision = '0025'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'payouts',
        sa.Column('id', sa.Uuid, primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('payee_kind', sa.Text, nullable=False),
        sa.Column('restaurant_id', sa.Text, sa.ForeignKey('restaurants.id')),
        sa.Column('courier_id', sa.Text, sa.ForeignKey('couriers.user_id')),
        sa.Column('payee_phone', sa.Text, nullable=False),
        sa.Column('amount_rwf', sa.Integer, nullable=False),
        sa.Column('status', sa.Text, nullable=False),
        sa.Column('provider', sa.Text, nullable=False),
        sa.Column('provider_ref', sa.Text),
        sa.Column('failure_reason', sa.Text),
        sa.Column('created_by', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('settled_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint("payee_kind IN ('restaurant','courier')", name='ck_payouts_payee_kind'),
        sa.CheckConstraint("(payee_kind = 'restaurant') = (restaurant_id IS NOT NULL) AND "
                           "(payee_kind = 'courier') = (courier_id IS NOT NULL)", name='ck_payouts_payee'),
        sa.CheckConstraint('amount_rwf > 0', name='ck_payouts_amount'),
        sa.CheckConstraint("status IN ('pending','paid','failed')", name='ck_payouts_status'),
        sa.CheckConstraint("(status = 'pending') = (settled_at IS NULL)", name='ck_payouts_settled'),
    )
    op.create_index('ix_payouts_restaurant', 'payouts', ['restaurant_id', 'created_at'])
    op.create_index('ix_payouts_courier', 'payouts', ['courier_id', 'created_at'])
    op.create_index('ux_payouts_one_pending', 'payouts', ['payee_kind', sa.text('COALESCE(restaurant_id, courier_id)')],
                    unique=True, postgresql_where=sa.text("status = 'pending'"))
    op.execute('ALTER TABLE public.payouts ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_index('ux_payouts_one_pending', table_name='payouts')
    op.drop_index('ix_payouts_courier', table_name='payouts')
    op.drop_index('ix_payouts_restaurant', table_name='payouts')
    op.drop_table('payouts')
