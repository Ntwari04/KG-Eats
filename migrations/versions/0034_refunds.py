"""Refunds an admin has sent and recorded (app/refunds.py): one row per payment, the full amount, why, and the mobile
money transaction reference. Money records are never changed or removed. Row security is on.

Revision ID: 0034
Revises: 0033
"""
import sqlalchemy as sa
from alembic import op

revision = '0034'
down_revision = '0033'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'refunds',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('payment_id', sa.Text, sa.ForeignKey('payments.id'), nullable=False),
        sa.Column('order_id', sa.Text, sa.ForeignKey('orders.id'), nullable=False),
        sa.Column('amount_rwf', sa.Integer, nullable=False),
        sa.Column('reason', sa.Text, nullable=False),
        sa.Column('reference', sa.Text, nullable=False),
        sa.Column('recorded_by', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('payment_id', name='uq_refunds_payment'),
        sa.CheckConstraint('amount_rwf > 0', name='ck_refunds_amount'),
        sa.CheckConstraint('length(reason) BETWEEN 5 AND 300 AND length(reference) BETWEEN 3 AND 100',
                           name='ck_refunds_text'),
    )
    op.execute('CREATE TRIGGER refunds_append_only BEFORE UPDATE OR DELETE ON refunds '
               'FOR EACH ROW EXECUTE FUNCTION forbid_audit_change()')
    op.execute('CREATE TRIGGER refunds_no_truncate BEFORE TRUNCATE ON refunds '
               'FOR EACH STATEMENT EXECUTE FUNCTION forbid_audit_change()')
    op.execute('ALTER TABLE public.refunds ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_table('refunds')
