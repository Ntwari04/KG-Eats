"""Sign out everywhere: a session generation on each user.

Every session token now carries the generation its owner had when it was issued. Signing out everywhere
adds one to the user's generation, so every token issued before it stops working, on every device, with
no list of sessions to keep. Tokens issued before this change have no generation and are refused:
everyone signs in again once (the same thing happened when tokens got their own ids).

The sign-in trail also learns the event 'signed_out_everywhere'.

Revision ID: 0014
Revises: 0013
"""
import sqlalchemy as sa
from alembic import op

revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None

OLD_EVENTS = ('code_requested', 'code_request_blocked', 'code_request_limited', 'wrong_code', 'locked_out',
              'sign_in_blocked', 'code_rejected', 'signed_in', 'signed_out')
NEW_EVENTS = OLD_EVENTS + ('signed_out_everywhere',)


def _events(names):
    return 'event IN (' + ', '.join(f"'{e}'" for e in names) + ')'


def upgrade():
    op.add_column('users', sa.Column('session_generation', sa.Integer, nullable=False, server_default='0'))
    op.create_check_constraint('ck_users_session_generation', 'users', 'session_generation >= 0')
    op.drop_constraint('ck_auth_events_event', 'auth_events')
    op.create_check_constraint('ck_auth_events_event', 'auth_events', _events(NEW_EVENTS))


def downgrade():
    # The trail can never be edited, so rows already written with the new event stay: the old rule is not
    # checked against them (NOT VALID) but applies to every new row.
    op.drop_constraint('ck_auth_events_event', 'auth_events')
    op.execute(f'ALTER TABLE auth_events ADD CONSTRAINT ck_auth_events_event CHECK ({_events(OLD_EVENTS)}) NOT VALID')
    op.drop_constraint('ck_users_session_generation', 'users')
    op.drop_column('users', 'session_generation')
