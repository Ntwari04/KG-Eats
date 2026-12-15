import os

from alembic import context
from sqlalchemy import create_engine, pool

config = context.config


def database_url():
    url = config.get_main_option('sqlalchemy.url') or os.environ.get('KE_DATABASE_URL')
    if not url:
        raise RuntimeError('Set KE_DATABASE_URL, e.g. postgresql+psycopg://user:pass@host/db')
    return url


def run_migrations_offline():
    context.configure(url=database_url(), literal_binds=True, dialect_opts={'paramstyle': 'named'})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
