"""Sign-in attempts in the audit trail: auth_events.

One row per thing that happened to a phone number's sign-in: a code requested or refused, a wrong code,
the lock-out, a refused attempt while locked, a code that was expired or already used, a sign-in, a
sign-out. The phone number is kept here (the table is for admins and investigations) and never in the log
lines. Like the other event tables it can only grow: a trigger refuses updates, deletes and truncates.

Revision ID: 0013
Revises: 0012
"""
import sqlalchemy as sa
from alembic import op

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None

EVENTS = ('code_requested', 'code_request_blocked', 'code_request_limited', 'wrong_code', 'locked_out',
          'sign_in_blocked', 'code_rejected', 'signed_in', 'signed_out')
PHONE_FORMAT = r"^\+2507[2389][0-9]{7}$"


def upgrade():
    op.create_table(
        'auth_events',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('phone', sa.Text, nullable=False),
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id')),
        sa.Column('event', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(f"phone ~ '{PHONE_FORMAT}'", name='ck_auth_events_phone'),
        sa.CheckConstraint('event IN (' + ', '.join(f"'{e}'" for e in EVENTS) + ')', name='ck_auth_events_event'),
    )
    op.create_index('ix_auth_events_phone', 'auth_events', ['phone', 'id'])
    op.execute('CREATE TRIGGER auth_events_append_only BEFORE UPDATE OR DELETE ON auth_events '
               'FOR EACH ROW EXECUTE FUNCTION forbid_audit_change()')
    op.execute('CREATE TRIGGER auth_events_no_truncate BEFORE TRUNCATE ON auth_events '
               'FOR EACH STATEMENT EXECUTE FUNCTION forbid_audit_change()')


def downgrade():
    op.execute('DROP TRIGGER auth_events_no_truncate ON auth_events')
    op.execute('DROP TRIGGER auth_events_append_only ON auth_events')
    op.drop_index('ix_auth_events_phone', table_name='auth_events')
    op.drop_table('auth_events')
