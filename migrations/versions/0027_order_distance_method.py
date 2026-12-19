"""How each order's distance was measured: 'road' (the road router answered) or 'straight' (the straight line plus
delivery.json safety_margin_bps, used when no router is set up or it did not answer).

Every order placed before this was priced by the straight line, so existing rows get 'straight'.

Revision ID: 0027
Revises: 0026
"""
import sqlalchemy as sa
from alembic import op

revision = '0027'
down_revision = '0026'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('orders', sa.Column('distance_method', sa.Text, nullable=False, server_default='straight'))
    op.create_check_constraint('ck_orders_distance_method', 'orders', "distance_method IN ('road', 'straight')")


def downgrade():
    op.drop_constraint('ck_orders_distance_method', 'orders', type_='check')
    op.drop_column('orders', 'distance_method')
