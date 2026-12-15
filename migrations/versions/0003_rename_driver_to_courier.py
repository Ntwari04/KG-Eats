"""Rename the driver role to courier.

- users.role value 'driver' becomes 'courier' (check constraint rebuilt)
- orders.driver_id becomes orders.courier_id (foreign key renamed to match)
- order_events.event value 'driver_assigned' becomes 'courier_assigned'

Existing rows are converted, not dropped. Downgrade converts them back.

Revision ID: 0003
Revises: 0002
"""
from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade():
    # Lift the old check first so the data update is allowed, then add the new one.
    op.drop_constraint('ck_users_role', 'users', type_='check')
    op.execute("UPDATE users SET role = 'courier' WHERE role = 'driver'")
    op.create_check_constraint('ck_users_role', 'users',
                               "role IN ('customer','restaurant','courier','admin')")
    op.alter_column('orders', 'driver_id', new_column_name='courier_id')
    op.execute('ALTER TABLE orders RENAME CONSTRAINT orders_driver_id_fkey TO orders_courier_id_fkey')
    op.execute("UPDATE order_events SET event = 'courier_assigned' WHERE event = 'driver_assigned'")


def downgrade():
    op.execute("UPDATE order_events SET event = 'driver_assigned' WHERE event = 'courier_assigned'")
    op.execute('ALTER TABLE orders RENAME CONSTRAINT orders_courier_id_fkey TO orders_driver_id_fkey')
    op.alter_column('orders', 'courier_id', new_column_name='driver_id')
    op.drop_constraint('ck_users_role', 'users', type_='check')
    op.execute("UPDATE users SET role = 'driver' WHERE role = 'courier'")
    op.create_check_constraint('ck_users_role', 'users',
                               "role IN ('customer','restaurant','driver','admin')")
