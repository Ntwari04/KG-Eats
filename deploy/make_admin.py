"""Make a phone number an admin on the production database, once, before anyone signs in to the admin site.

    docker compose run --rm admin python deploy/make_admin.py 0788123456

It reads KE_DATABASE_URL from the environment (deploy/.env), refuses a database that is not fully migrated, and never
promotes a number that already has a customer, restaurant or courier account. Running it again for the same number
changes nothing. It uses the same checks as run_supabase.py --admin.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import run_supabase  # noqa: E402


def main(argv, env):
    if len(argv) != 1:
        sys.exit('Usage: python deploy/make_admin.py 0788123456')
    phone = run_supabase.admin_phone(argv[0])
    url = run_supabase.database_url(env)
    import sqlalchemy as sa
    engine = sa.create_engine(url, pool_pre_ping=True)
    try:
        run_supabase.check_head(engine)
        with engine.begin() as conn:
            result = run_supabase.ensure_admin(conn, phone)
    finally:
        engine.dispose()
    print(f'Admin account: {result}.')
    return result


if __name__ == '__main__':
    import os
    main(sys.argv[1:], os.environ)
