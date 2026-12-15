"""Row security on every table, so Supabase's public REST API sees nothing.

Supabase serves every table in the public schema through an API that anyone with the project's public (anon) key
can call. Switching row security on with no policy makes that API return no rows. The app connects as the table
owner (the postgres role), which row security does not apply to, so the app is unchanged.

This covers the tables that exist when it runs, alembic_version included. A later migration that adds a table must
lock it as well: backend_lab/test_migrations.py fails until it does.

Revision ID: 0021
Revises: 0020
"""
from alembic import op

revision = '0021'
down_revision = '0020'
branch_labels = None
depends_on = None


def _alter_all(action):
    op.execute(f"""
        DO $$ DECLARE t text;
        BEGIN
          FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
            EXECUTE format('ALTER TABLE public.%I {action} ROW LEVEL SECURITY', t);
          END LOOP;
        END $$;
    """)


def upgrade():
    _alter_all('ENABLE')


def downgrade():
    _alter_all('DISABLE')
