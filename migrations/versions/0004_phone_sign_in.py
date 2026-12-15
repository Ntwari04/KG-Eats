"""Phone sign-in: users.phone and the one-time code table.

users.phone is optional (seeded users have none), unique, and always in the
normalised Rwandan mobile form +2507[2389]xxxxxxx.

auth_codes holds one row per code sent. Only a keyed hash of the code is kept.
A code is single use (consumed_at), expires (expires_at), counts wrong tries
(attempts) and records when it was blocked by too many of them (blocked_at).

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None

PHONE_FORMAT = r"^\+2507[2389][0-9]{7}$"


def upgrade():
    op.add_column('users', sa.Column('phone', sa.Text, nullable=True))
    op.create_unique_constraint('uq_users_phone', 'users', ['phone'])
    op.create_check_constraint('ck_users_phone', 'users', f"phone ~ '{PHONE_FORMAT}'")
    op.create_table(
        'auth_codes',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('phone', sa.Text, nullable=False),
        sa.Column('code_hash', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('attempts', sa.Integer, nullable=False, server_default='0'),
        sa.Column('consumed_at', sa.DateTime(timezone=True)),
        sa.Column('blocked_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint(f"phone ~ '{PHONE_FORMAT}'", name='ck_auth_codes_phone'),
        sa.CheckConstraint('attempts >= 0', name='ck_auth_codes_attempts'),
        sa.CheckConstraint('expires_at > created_at', name='ck_auth_codes_expiry'),
    )
    op.create_index('ix_auth_codes_phone_id', 'auth_codes', ['phone', 'id'])


def downgrade():
    op.drop_index('ix_auth_codes_phone_id', table_name='auth_codes')
    op.drop_table('auth_codes')
    op.drop_constraint('ck_users_phone', 'users', type_='check')
    op.drop_constraint('uq_users_phone', 'users', type_='unique')
    op.drop_column('users', 'phone')
