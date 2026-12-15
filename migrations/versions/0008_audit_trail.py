"""Audit trail: catalog events, and event tables that can only grow.

catalog_events records who changed a dish's price or availability, or a restaurant's
location, with the old and new value as text. (Locations change what a customer is
charged for delivery, and prices change what they pay, so both are money changes.)

order_events, payment_events, courier_events and catalog_events can no longer be updated,
deleted or truncated: a trigger refuses, with a plain message. Without that the trail
could be edited to hide a mistake, which makes it worth very little.

Revision ID: 0008
Revises: 0007
"""
from alembic import op
import sqlalchemy as sa

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None

EVENT_TABLES = ('order_events', 'payment_events', 'courier_events', 'catalog_events')


def upgrade():
    op.create_table(
        'catalog_events',
        sa.Column('id', sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column('actor_id', sa.Text, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('subject_type', sa.Text, nullable=False),
        sa.Column('subject_id', sa.Text, nullable=False),
        sa.Column('event', sa.Text, nullable=False),
        sa.Column('old_value', sa.Text),
        sa.Column('new_value', sa.Text),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("subject_type IN ('menu_item','restaurant')", name='ck_catalog_events_subject_type'),
    )
    op.create_index('ix_catalog_events_subject', 'catalog_events', ['subject_type', 'subject_id', 'id'])
    op.execute("""
        CREATE FUNCTION forbid_audit_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Audit rows cannot be changed or deleted (% on %)', TG_OP, TG_TABLE_NAME;
        END;
        $$
    """)
    for table in EVENT_TABLES:
        op.execute(f'CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} '
                   'FOR EACH ROW EXECUTE FUNCTION forbid_audit_change()')
        op.execute(f'CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} '
                   'FOR EACH STATEMENT EXECUTE FUNCTION forbid_audit_change()')


def downgrade():
    for table in EVENT_TABLES:
        op.execute(f'DROP TRIGGER {table}_no_truncate ON {table}')
        op.execute(f'DROP TRIGGER {table}_append_only ON {table}')
    op.execute('DROP FUNCTION forbid_audit_change()')
    op.drop_index('ix_catalog_events_subject', table_name='catalog_events')
    op.drop_table('catalog_events')
