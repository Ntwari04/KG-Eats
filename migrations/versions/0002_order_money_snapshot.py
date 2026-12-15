"""Order money snapshot: tip, courier pay, platform take and distance.

The order row now carries every figure calculated when it was placed, so later
changes to config, commission or menu prices never alter it. The total now
includes the tip. The platform take must equal commission + delivery fee -
courier pay; the tip is never part of it.

Rows that already exist get tip 0, courier pay 0, distance 0 and
platform_take = commission + delivery (courier pay was not recorded then).

Downgrade restores the old total check; it fails if any order carries a tip,
because the old schema cannot represent one.

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade():
    for name in ('tip_rwf', 'courier_pay_rwf', 'platform_take_rwf', 'distance_m'):
        op.add_column('orders', sa.Column(name, sa.Integer, nullable=False, server_default='0'))
    op.execute('UPDATE orders SET platform_take_rwf = commission_rwf + delivery_rwf')
    for name in ('tip_rwf', 'courier_pay_rwf', 'platform_take_rwf', 'distance_m'):
        # New orders must state every figure explicitly.
        op.alter_column('orders', name, server_default=None)

    op.drop_constraint('ck_orders_total', 'orders', type_='check')
    op.create_check_constraint('ck_orders_total', 'orders',
                               'total_rwf = subtotal_rwf + delivery_rwf + tip_rwf')
    op.create_check_constraint('ck_orders_tip', 'orders', 'tip_rwf >= 0')
    op.create_check_constraint('ck_orders_courier_pay', 'orders', 'courier_pay_rwf >= 0')
    op.create_check_constraint('ck_orders_distance', 'orders', 'distance_m >= 0')
    op.create_check_constraint(
        'ck_orders_platform_take', 'orders',
        'platform_take_rwf = commission_rwf + delivery_rwf - courier_pay_rwf')


def downgrade():
    for name in ('ck_orders_platform_take', 'ck_orders_distance',
                 'ck_orders_courier_pay', 'ck_orders_tip', 'ck_orders_total'):
        op.drop_constraint(name, 'orders', type_='check')
    op.create_check_constraint('ck_orders_total', 'orders', 'total_rwf = subtotal_rwf + delivery_rwf')
    for name in ('distance_m', 'platform_take_rwf', 'courier_pay_rwf', 'tip_rwf'):
        op.drop_column('orders', name)
