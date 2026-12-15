"""Locations for delivery distance: where each restaurant is, and where each order goes.

restaurants.lat/lng: the pickup point. Null until a restaurant has set it; a
restaurant without a location is not listed and cannot be ordered from.
orders.dropoff_lat/dropoff_lng: the customer's pin, kept with the order. Null
for orders placed before this migration.

Latitude and longitude are both set or both empty, and within range.

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None

TABLES = (('restaurants', 'lat', 'lng'), ('orders', 'dropoff_lat', 'dropoff_lng'))


def upgrade():
    for table, lat, lng in TABLES:
        op.add_column(table, sa.Column(lat, sa.Float(53), nullable=True))
        op.add_column(table, sa.Column(lng, sa.Float(53), nullable=True))
        op.create_check_constraint(f'ck_{table}_{lat}_range', table, f'{lat} BETWEEN -90 AND 90')
        op.create_check_constraint(f'ck_{table}_{lng}_range', table, f'{lng} BETWEEN -180 AND 180')
        op.create_check_constraint(f'ck_{table}_location_pair', table, f'({lat} IS NULL) = ({lng} IS NULL)')


def downgrade():
    for table, lat, lng in TABLES:
        op.drop_constraint(f'ck_{table}_location_pair', table)
        op.drop_constraint(f'ck_{table}_{lng}_range', table)
        op.drop_constraint(f'ck_{table}_{lat}_range', table)
        op.drop_column(table, lng)
        op.drop_column(table, lat)
