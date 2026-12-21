"""Promo codes, and the discount on each order.

promo_codes: a code an admin creates. kind 'amount' takes amount_rwf off the food; kind 'percent' takes percent_bps
of the food, at most max_discount_rwf. It is valid from starts_at until (not including) ends_at, for orders with at
least min_food_rwf of food, at most max_uses times in all, and only on a customer's first order when
first_order_only. An admin can switch it off (active).

orders.discount_rwf and orders.promo_code_id: what the code took off this order. The platform pays for it, so the
order's total and the platform's take both go down by the discount, and the restaurant's share (food minus
commission) and the courier's pay do not change. Every order before this has no discount.

The total and platform take rules (ck_orders_total, ck_orders_platform_take, from 0002) are rewritten to include the
discount; a discount is never more than the food.

Row security is on, like every other table (see 0021).

Revision ID: 0029
Revises: 0028
"""
import sqlalchemy as sa
from alembic import op

revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'promo_codes',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('code', sa.Text, nullable=False, unique=True),
        sa.Column('kind', sa.Text, nullable=False),
        sa.Column('amount_rwf', sa.Integer),
        sa.Column('percent_bps', sa.Integer),
        sa.Column('max_discount_rwf', sa.Integer),
        sa.Column('min_food_rwf', sa.Integer, nullable=False, server_default='0'),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('max_uses', sa.Integer, nullable=False),
        sa.Column('first_order_only', sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column('active', sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column('created_by', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.CheckConstraint("code ~ '^[A-Z0-9]{4,20}$'", name='ck_promo_codes_code'),
        sa.CheckConstraint(
            "(kind = 'amount' AND amount_rwf > 0 AND percent_bps IS NULL AND max_discount_rwf IS NULL) OR "
            "(kind = 'percent' AND amount_rwf IS NULL AND percent_bps BETWEEN 1 AND 10000 AND max_discount_rwf > 0)",
            name='ck_promo_codes_kind'),
        sa.CheckConstraint('min_food_rwf >= 0', name='ck_promo_codes_min_food'),
        sa.CheckConstraint('ends_at > starts_at', name='ck_promo_codes_dates'),
        sa.CheckConstraint('max_uses > 0', name='ck_promo_codes_uses'),
    )
    op.execute('ALTER TABLE public.promo_codes ENABLE ROW LEVEL SECURITY')

    op.add_column('orders', sa.Column('discount_rwf', sa.Integer, nullable=False, server_default='0'))
    op.add_column('orders', sa.Column('promo_code_id', sa.Text, sa.ForeignKey('promo_codes.id')))
    op.create_index('ix_orders_promo_code', 'orders', ['promo_code_id'],
                    postgresql_where=sa.text('promo_code_id IS NOT NULL'))
    op.create_check_constraint('ck_orders_discount', 'orders',
                               'discount_rwf >= 0 AND discount_rwf <= subtotal_rwf '
                               'AND (discount_rwf = 0 OR promo_code_id IS NOT NULL)')
    op.drop_constraint('ck_orders_total', 'orders', type_='check')
    op.create_check_constraint('ck_orders_total', 'orders',
                               'total_rwf = subtotal_rwf + delivery_rwf + tip_rwf - discount_rwf')
    op.drop_constraint('ck_orders_platform_take', 'orders', type_='check')
    op.create_check_constraint('ck_orders_platform_take', 'orders',
                               'platform_take_rwf = commission_rwf + delivery_rwf - courier_pay_rwf - discount_rwf')


def downgrade():
    # Orders that had a discount break the old total rule, so the last two steps refuse while any exist.
    for name in ('ck_orders_platform_take', 'ck_orders_total', 'ck_orders_discount'):
        op.drop_constraint(name, 'orders', type_='check')
    op.drop_index('ix_orders_promo_code', table_name='orders')
    op.drop_column('orders', 'promo_code_id')
    op.drop_column('orders', 'discount_rwf')
    op.drop_table('promo_codes')
    op.create_check_constraint('ck_orders_total', 'orders', 'total_rwf = subtotal_rwf + delivery_rwf + tip_rwf')
    op.create_check_constraint('ck_orders_platform_take', 'orders',
                               'platform_take_rwf = commission_rwf + delivery_rwf - courier_pay_rwf')
