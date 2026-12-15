"""Port of backend_lab/schema.sql to Postgres, unchanged in meaning.

Kept faithful on purpose: the role is still 'driver' and there is no tip or
courier_pay yet. Those changes are separate, tested migrations (see
docs/build-plan.md). Postgres differences from the SQLite lab:
available is a real boolean, created_at is timestamptz, and order_events.id
is an identity column.

Revision ID: 0001
Revises:
"""
from alembic import op
import sqlalchemy as sa

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'users',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('role', sa.Text, nullable=False),
        sa.CheckConstraint("role IN ('customer','restaurant','driver','admin')", name='ck_users_role'),
    )
    op.create_table(
        'restaurants',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('owner_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('name', sa.Text, nullable=False),
        sa.Column('commission_bps', sa.Integer, nullable=False),
        sa.CheckConstraint('commission_bps BETWEEN 0 AND 10000', name='ck_restaurants_commission_bps'),
    )
    op.create_table(
        'menu_items',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('restaurant_id', sa.Text, sa.ForeignKey('restaurants.id'), nullable=False),
        sa.Column('name', sa.Text, nullable=False),
        sa.Column('price_rwf', sa.Integer, nullable=False),
        sa.Column('available', sa.Boolean, nullable=False, server_default=sa.true()),
        sa.CheckConstraint('price_rwf >= 0', name='ck_menu_items_price'),
    )
    op.create_table(
        'orders',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('customer_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('restaurant_id', sa.Text, sa.ForeignKey('restaurants.id'), nullable=False),
        sa.Column('driver_id', sa.Text, sa.ForeignKey('users.id')),
        sa.Column('address', sa.Text, nullable=False),
        sa.Column('subtotal_rwf', sa.Integer, nullable=False),
        sa.Column('delivery_rwf', sa.Integer, nullable=False),
        sa.Column('commission_rwf', sa.Integer, nullable=False),
        sa.Column('total_rwf', sa.Integer, nullable=False),
        sa.Column('status', sa.Text, nullable=False),
        sa.Column('payment_status', sa.Text, nullable=False, server_default='unpaid'),
        sa.Column('idempotency_key', sa.Text, nullable=False),
        sa.Column('request_hash', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint('customer_id', 'idempotency_key', name='uq_orders_customer_idempotency'),
        sa.CheckConstraint('subtotal_rwf >= 0', name='ck_orders_subtotal'),
        sa.CheckConstraint('delivery_rwf >= 0', name='ck_orders_delivery'),
        sa.CheckConstraint('commission_rwf >= 0', name='ck_orders_commission'),
        sa.CheckConstraint('total_rwf = subtotal_rwf + delivery_rwf', name='ck_orders_total'),
        sa.CheckConstraint(
            "status IN ('placed','accepted','preparing','ready','picked_up','delivered','cancelled')",
            name='ck_orders_status'),
        sa.CheckConstraint(
            "payment_status IN ('unpaid','pending','paid','failed','refund_pending','refunded')",
            name='ck_orders_payment_status'),
    )
    op.create_table(
        'order_items',
        sa.Column('order_id', sa.Text, sa.ForeignKey('orders.id'), nullable=False),
        sa.Column('item_id', sa.Text, sa.ForeignKey('menu_items.id'), nullable=False),
        sa.Column('name_snapshot', sa.Text, nullable=False),
        sa.Column('unit_price_rwf', sa.Integer, nullable=False),
        sa.Column('quantity', sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint('order_id', 'item_id'),
        sa.CheckConstraint('unit_price_rwf >= 0', name='ck_order_items_price'),
        sa.CheckConstraint('quantity BETWEEN 1 AND 20', name='ck_order_items_quantity'),
    )
    op.create_table(
        'order_events',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('order_id', sa.Text, sa.ForeignKey('orders.id'), nullable=False),
        sa.Column('actor_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('event', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )


def downgrade():
    for table in ('order_events', 'order_items', 'orders', 'menu_items', 'restaurants', 'users'):
        op.drop_table(table)
