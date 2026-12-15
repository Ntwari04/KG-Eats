"""Throwaway, fully migrated Postgres database for tests.

Needs KE_TEST_DATABASE_URL (a server URL, e.g.
postgresql+psycopg://postgres:PASSWORD@127.0.0.1:54330/postgres). Creates a new
database with a random name, builds it from the Alembic migrations, and drops
it afterwards, so existing data is never touched.
"""
import os
import uuid
from pathlib import Path

try:
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config
except ImportError:
    sa = None

ROOT = Path(__file__).resolve().parent.parent
SERVER_URL = os.environ.get('KE_TEST_DATABASE_URL')
AVAILABLE = sa is not None and bool(SERVER_URL)
SKIP_REASON = 'needs sqlalchemy/alembic installed and KE_TEST_DATABASE_URL set'


def create_migrated_database(revision='head'):
    """Return (database_url, drop_function), migrated up to `revision`."""
    server = sa.engine.make_url(SERVER_URL)
    name = 'ke_test_' + uuid.uuid4().hex[:12]
    admin = sa.create_engine(server, isolation_level='AUTOCOMMIT', poolclass=sa.pool.NullPool)
    with admin.connect() as c:
        c.execute(sa.text(f'CREATE DATABASE {name}'))
    url = server.set(database=name).render_as_string(hide_password=False)
    cfg = Config(str(ROOT / 'alembic.ini'))
    cfg.set_main_option('script_location', str(ROOT / 'migrations'))
    cfg.set_main_option('sqlalchemy.url', url.replace('%', '%%'))
    command.upgrade(cfg, revision)

    def drop():
        with admin.connect() as c:
            c.execute(sa.text(f'DROP DATABASE IF EXISTS {name} WITH (FORCE)'))
        admin.dispose()

    return url, drop


def alembic_config(url):
    cfg = Config(str(ROOT / 'alembic.ini'))
    cfg.set_main_option('script_location', str(ROOT / 'migrations'))
    cfg.set_main_option('sqlalchemy.url', url.replace('%', '%%'))
    return cfg
