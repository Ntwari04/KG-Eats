"""Customers can delete their own account (app/account_deletion.py). The money records stay, so the phone number on a
payment or a wallet top-up must be able to be empty, and the sign-in trail gets an 'account_deleted' event.

Revision ID: 0036
Revises: 0035
"""
import sqlalchemy as sa
from alembic import op

revision = '0036'
down_revision = '0035'
branch_labels = None
depends_on = None

OLD_EVENTS = ('code_requested', 'code_request_blocked', 'code_request_limited', 'wrong_code', 'locked_out',
              'sign_in_blocked', 'code_rejected', 'signed_in', 'signed_out', 'signed_out_everywhere',
              'code_confirmed', 'profile_updated', 'phone_changed')


def _events(names):
    return 'event IN (' + ', '.join(f"'{e}'" for e in names) + ')'


def upgrade():
    op.alter_column('payments', 'payer_phone', existing_type=sa.Text, nullable=True)
    op.alter_column('wallet_top_ups', 'payer_phone', existing_type=sa.Text, nullable=True)
    op.drop_constraint('ck_auth_events_event', 'auth_events')
    op.create_check_constraint('ck_auth_events_event', 'auth_events', _events(OLD_EVENTS + ('account_deleted',)))


def downgrade():
    op.drop_constraint('ck_auth_events_event', 'auth_events')
    op.execute(f'ALTER TABLE auth_events ADD CONSTRAINT ck_auth_events_event CHECK ({_events(OLD_EVENTS)}) NOT VALID')
    for table in ('payments', 'wallet_top_ups'):  # the removed numbers cannot come back: a stand-in takes their place
        op.execute(f"UPDATE {table} SET payer_phone = '+250780000000' WHERE payer_phone IS NULL")
        op.alter_column(table, 'payer_phone', existing_type=sa.Text, nullable=False)
