"""Payments: one row per payment attempt, plus an event trail.

An order can have several attempts (a failed or timed-out one can be retried),
but at most one *active* attempt: the partial unique index allows only one
payment per order whose status is pending or succeeded.

Statuses: pending, succeeded, failed, timed_out, and refund_due (money was
taken by an attempt that arrived late while another attempt was already
active, so it must be paid back by hand).

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None

PHONE_FORMAT = r"^\+2507[2389][0-9]{7}$"


def upgrade():
    op.create_table(
        'payments',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('seq', sa.BigInteger, sa.Identity(), nullable=False),
        sa.Column('order_id', sa.Text, sa.ForeignKey('orders.id'), nullable=False),
        sa.Column('provider', sa.Text, nullable=False),
        sa.Column('provider_ref', sa.Text, nullable=False),
        sa.Column('payer_phone', sa.Text, nullable=False),
        sa.Column('amount_rwf', sa.Integer, nullable=False),
        sa.Column('status', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('seq', name='uq_payments_seq'),
        sa.CheckConstraint('amount_rwf > 0', name='ck_payments_amount'),
        sa.CheckConstraint(f"payer_phone ~ '{PHONE_FORMAT}'", name='ck_payments_payer_phone'),
        sa.CheckConstraint("status IN ('pending','succeeded','failed','timed_out','refund_due')",
                           name='ck_payments_status'),
    )
    op.create_index('uq_payments_one_active_per_order', 'payments', ['order_id'], unique=True,
                    postgresql_where=sa.text("status IN ('pending','succeeded')"))
    op.create_index('ix_payments_status_created', 'payments', ['status', 'created_at'])
    op.create_table(
        'payment_events',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('payment_id', sa.Text, sa.ForeignKey('payments.id'), nullable=False),
        sa.Column('event', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table('payment_events')
    op.drop_index('ix_payments_status_created', table_name='payments')
    op.drop_index('uq_payments_one_active_per_order', table_name='payments')
    op.drop_table('payments')
