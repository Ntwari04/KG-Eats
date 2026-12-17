"""The More menu: profile fields, a wallet, review comments, a default address, new sign-in events.

Adds:
- users: email, date_of_birth, gender, whatsapp_phone, language ('en' or 'fr').
- order_reviews.comment: the customer's words about the service, up to 500 characters.
- customer_addresses.is_default: at most one default address per person.
- wallet_accounts: one row per person with the balance (never below zero) and the hashed wallet PIN.
- wallet_entries: the wallet ledger. Every change of a balance is one row here, in the same transaction, and rows
  can never be changed or deleted (the same trigger the audit tables use). One row per kind and reference, so a
  top-up or an order is never booked twice.
- wallet_top_ups: a request to add money from MTN MoMo or Airtel Money. Cards are not accepted until a card
  processor is chosen.
- auth_events: three new events, 'code_confirmed' (a code that proved it was really them, without signing in),
  'profile_updated' and 'phone_changed'.

Every new table has row security on, like all the others (see 0021).

Revision ID: 0022
Revises: 0021
"""
import sqlalchemy as sa
from alembic import op

revision = '0022'
down_revision = '0021'
branch_labels = None
depends_on = None

PHONE_FORMAT = r"^\+2507[2389][0-9]{7}$"
OLD_EVENTS = ('code_requested', 'code_request_blocked', 'code_request_limited', 'wrong_code', 'locked_out',
              'sign_in_blocked', 'code_rejected', 'signed_in', 'signed_out', 'signed_out_everywhere')
NEW_EVENTS = OLD_EVENTS + ('code_confirmed', 'profile_updated', 'phone_changed')


def _events(names):
    return 'event IN (' + ', '.join(f"'{e}'" for e in names) + ')'


def upgrade():
    op.add_column('users', sa.Column('email', sa.Text))
    op.add_column('users', sa.Column('date_of_birth', sa.Date))
    op.add_column('users', sa.Column('gender', sa.Text))
    op.add_column('users', sa.Column('whatsapp_phone', sa.Text))
    op.add_column('users', sa.Column('language', sa.Text, nullable=False, server_default='en'))
    op.create_check_constraint('ck_users_gender', 'users',
                               "gender IS NULL OR gender IN ('female','male','other','prefer_not_to_say')")
    op.create_check_constraint('ck_users_whatsapp_phone', 'users',
                               f"whatsapp_phone IS NULL OR whatsapp_phone ~ '{PHONE_FORMAT}'")
    op.create_check_constraint('ck_users_language', 'users', "language IN ('en','fr')")

    op.drop_constraint('ck_auth_events_event', 'auth_events')
    op.create_check_constraint('ck_auth_events_event', 'auth_events', _events(NEW_EVENTS))

    op.add_column('order_reviews', sa.Column('comment', sa.Text))
    op.create_check_constraint('ck_order_reviews_comment', 'order_reviews',
                               'comment IS NULL OR char_length(comment) <= 500')

    op.add_column('customer_addresses', sa.Column('is_default', sa.Boolean, nullable=False,
                                                  server_default=sa.false()))
    op.create_index('uq_customer_addresses_one_default', 'customer_addresses', ['user_id'], unique=True,
                    postgresql_where=sa.text('is_default'))

    op.create_table(
        'wallet_accounts',
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('balance_rwf', sa.Integer, nullable=False, server_default='0'),
        sa.Column('pin_hash', sa.Text),
        sa.Column('pin_failed', sa.Integer, nullable=False, server_default='0'),
        sa.Column('pin_locked_until', sa.DateTime(timezone=True)),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('balance_rwf >= 0', name='ck_wallet_accounts_balance'),
        sa.CheckConstraint('pin_failed >= 0', name='ck_wallet_accounts_pin_failed'),
    )
    op.create_table(
        'wallet_entries',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('user_id', sa.Text, sa.ForeignKey('wallet_accounts.user_id'), nullable=False),
        sa.Column('kind', sa.Text, nullable=False),
        sa.Column('amount_rwf', sa.Integer, nullable=False),
        sa.Column('balance_after_rwf', sa.Integer, nullable=False),
        sa.Column('ref', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('top_up','order_payment','order_refund')", name='ck_wallet_entries_kind'),
        sa.CheckConstraint('balance_after_rwf >= 0', name='ck_wallet_entries_balance'),
        sa.CheckConstraint("(kind = 'order_payment' AND amount_rwf < 0) OR (kind <> 'order_payment' AND amount_rwf > 0)",
                           name='ck_wallet_entries_sign'),
        sa.UniqueConstraint('user_id', 'kind', 'ref', name='uq_wallet_entries_once'),
    )
    op.create_index('ix_wallet_entries_user', 'wallet_entries', ['user_id', 'created_at'])
    op.execute('CREATE TRIGGER wallet_entries_append_only BEFORE UPDATE OR DELETE ON wallet_entries '
               'FOR EACH ROW EXECUTE FUNCTION forbid_audit_change()')
    op.execute('CREATE TRIGGER wallet_entries_no_truncate BEFORE TRUNCATE ON wallet_entries '
               'FOR EACH STATEMENT EXECUTE FUNCTION forbid_audit_change()')
    op.create_table(
        'wallet_top_ups',
        sa.Column('id', sa.Text, primary_key=True),
        sa.Column('user_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('amount_rwf', sa.Integer, nullable=False),
        sa.Column('method', sa.Text, nullable=False),
        sa.Column('payer_phone', sa.Text, nullable=False),
        sa.Column('status', sa.Text, nullable=False),
        sa.Column('provider_ref', sa.Text),
        sa.Column('idempotency_key', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('amount_rwf > 0', name='ck_wallet_top_ups_amount'),
        sa.CheckConstraint("method IN ('mtn_momo','airtel_money')", name='ck_wallet_top_ups_method'),
        sa.CheckConstraint("status IN ('pending','succeeded','failed','timed_out')", name='ck_wallet_top_ups_status'),
        sa.CheckConstraint(f"payer_phone ~ '{PHONE_FORMAT}'", name='ck_wallet_top_ups_phone'),
        sa.UniqueConstraint('user_id', 'idempotency_key', name='uq_wallet_top_ups_key'),
    )
    op.create_index('ix_wallet_top_ups_user', 'wallet_top_ups', ['user_id', 'created_at'])
    for table in ('wallet_accounts', 'wallet_entries', 'wallet_top_ups'):
        op.execute(f'ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY')


def downgrade():
    op.drop_index('ix_wallet_top_ups_user', table_name='wallet_top_ups')
    op.drop_table('wallet_top_ups')
    op.execute('DROP TRIGGER wallet_entries_no_truncate ON wallet_entries')
    op.execute('DROP TRIGGER wallet_entries_append_only ON wallet_entries')
    op.drop_index('ix_wallet_entries_user', table_name='wallet_entries')
    op.drop_table('wallet_entries')
    op.drop_table('wallet_accounts')
    op.drop_index('uq_customer_addresses_one_default', table_name='customer_addresses')
    op.drop_column('customer_addresses', 'is_default')
    op.drop_constraint('ck_order_reviews_comment', 'order_reviews')
    op.drop_column('order_reviews', 'comment')
    # The trail can never be edited, so rows already written with a new event stay: the old rule is not checked
    # against them (NOT VALID) but applies to every new row.
    op.drop_constraint('ck_auth_events_event', 'auth_events')
    op.execute(f'ALTER TABLE auth_events ADD CONSTRAINT ck_auth_events_event CHECK ({_events(OLD_EVENTS)}) NOT VALID')
    op.drop_constraint('ck_users_language', 'users')
    op.drop_constraint('ck_users_whatsapp_phone', 'users')
    op.drop_constraint('ck_users_gender', 'users')
    for column in ('language', 'whatsapp_phone', 'gender', 'date_of_birth', 'email'):
        op.drop_column('users', column)
