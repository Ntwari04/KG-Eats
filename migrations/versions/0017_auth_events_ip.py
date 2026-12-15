"""The network address of each sign-in attempt.

auth_events gains `ip` (type inet, so the database refuses anything that is not an address). It is empty when the
address could not be read, and for events written outside a request. It sits beside the phone number, so the
retention purge removes it with its row; the append-only triggers are unchanged.

Revision ID: 0017
Revises: 0016
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import INET

revision = '0017'
down_revision = '0016'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('auth_events', sa.Column('ip', INET))


def downgrade():
    op.drop_column('auth_events', 'ip')
