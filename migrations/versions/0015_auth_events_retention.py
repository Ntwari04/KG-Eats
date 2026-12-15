"""Retention of the sign-in trail: the one controlled way to delete from auth_events.

auth_events holds phone numbers, so it must not grow for ever. Its append-only trigger now allows a DELETE
when, and only when, the transaction has said it is a purge (set_config('ke.purge_auth_events', 'on', true), which
ends with the transaction). Updates and truncates are still refused, and so is every other event table: only
this table's trigger uses the new function. The purge (app/retention.py) deletes only rows older than the window
in config/retention.json. An index on created_at keeps that cheap.

Revision ID: 0015
Revises: 0014
"""
from alembic import op

revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION forbid_auth_event_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND current_setting('ke.purge_auth_events', true) = 'on' THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'Audit rows cannot be changed or deleted (% on %)', TG_OP, TG_TABLE_NAME;
        END;
        $$
    """)
    op.execute('DROP TRIGGER auth_events_append_only ON auth_events')
    op.execute('CREATE TRIGGER auth_events_append_only BEFORE UPDATE OR DELETE ON auth_events '
               'FOR EACH ROW EXECUTE FUNCTION forbid_auth_event_change()')
    op.create_index('ix_auth_events_created_at', 'auth_events', ['created_at'])


def downgrade():
    op.drop_index('ix_auth_events_created_at', table_name='auth_events')
    op.execute('DROP TRIGGER auth_events_append_only ON auth_events')
    op.execute('CREATE TRIGGER auth_events_append_only BEFORE UPDATE OR DELETE ON auth_events '
               'FOR EACH ROW EXECUTE FUNCTION forbid_audit_change()')
    op.execute('DROP FUNCTION forbid_auth_event_change()')
