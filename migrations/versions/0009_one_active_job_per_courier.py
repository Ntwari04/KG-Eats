"""One active job per courier: the database refuses a second one.

Version 1 has no batching, so a courier holds one order at a time, from the moment
they claim it (status ready) until it is delivered or cancelled. A partial unique
index makes that true even when two claims arrive at the same instant.

If a database already has a courier holding two active orders, the upgrade stops
with a unique-violation error: finish or release one of them first.

Revision ID: 0009
Revises: 0008
"""
from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE UNIQUE INDEX ux_orders_one_active_job_per_courier ON orders (courier_id) "
               "WHERE courier_id IS NOT NULL AND status IN ('ready', 'picked_up')")


def downgrade():
    op.execute('DROP INDEX ux_orders_one_active_job_per_courier')
