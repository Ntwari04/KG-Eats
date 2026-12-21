"""Run Kigali Eats on this computer, using the database in KE_DATABASE_URL (for example your Supabase project).

    .venv\\Scripts\\python.exe run_supabase.py --admin 0788123456 --load-demo

Set KE_DATABASE_URL (and, to stay signed in across restarts, KE_AUTH_SECRET) in your own terminal first; see
docs/supabase.md. Run `alembic upgrade head` once before the first start.

What it does, in order, stopping with a plain message before it changes anything if something is wrong:
  1. Checks that the port is free, that KE_DATABASE_URL is set, and that the database is fully migrated.
  2. --admin PHONE: makes that number an admin account (only if nobody else uses it). Needed on the first run.
  3. --load-demo: adds the demo restaurants, dishes and accounts (config/demo.json), but with YOUR number as the admin
     instead of the fake demo admin. Safe to repeat: it only adds what is missing.
  4. Starts the app on http://127.0.0.1:PORT, reachable from this computer only.

It never resets, drops or deletes anything. Sign-in codes are printed in this terminal unless an SMS provider is set
(KE_SMS_PROVIDER, see app/sms.py). Payments are NOT simulated unless you pass --simulated-payments, which lets any
signed-in customer mark their own order as paid: use it only for a look around on your own computer.

The demo accounts use made-up phone numbers. Before real people use this database, delete the demo data.
"""
import argparse
import os
import secrets
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'backend_lab'))

import run_demo  # noqa: E402  (its helpers: port check, request log level, SMS choice)
from app import surfaces  # noqa: E402

HOST = '127.0.0.1'


def parse_args(argv):
    p = argparse.ArgumentParser(prog='run_supabase.py', description='Run the app on the database in KE_DATABASE_URL.')
    p.add_argument('--admin', metavar='PHONE', help='make this Rwandan mobile number an admin (needed on the first run)')
    p.add_argument('--load-demo', action='store_true', help='add the demo restaurants, dishes and accounts')
    p.add_argument('--simulated-payments', action='store_true',
                   help='let a signed-in customer mark their own order as paid (a look around on your own computer only)')
    p.add_argument('--port', type=int, default=int(os.environ.get('KE_DEMO_PORT', '8000')))
    p.add_argument('--surface', choices=surfaces.SURFACES, default='all',
                   help='which site to be: customer, restaurant, courier or admin serve only that audience (see '
                        'run_sites.py to start all four); the default serves every screen')
    p.add_argument('--no-sweep', action='store_true',
                   help='do not run the payment sweep in this process (when another process runs it)')
    return p.parse_args(argv)


def admin_phone(raw):
    from app import auth
    try:
        return auth.normalize_phone(raw)
    except ValueError:
        sys.exit('That is not a Rwandan mobile number such as 0788 123 456.')  # never repeats what was typed


def database_url(env):
    url = (env.get('KE_DATABASE_URL') or '').strip()
    if not url:
        sys.exit('Set KE_DATABASE_URL first (see docs/supabase.md). It is read from your terminal and never shown.')
    return url


def auth_secret(env):
    """(secret, generated). A made-up secret works but signs everybody out at the next start."""
    from app import auth
    given = (env.get('KE_AUTH_SECRET') or '').strip()
    if given:
        if len(given.encode()) < auth.MIN_SECRET_BYTES:
            sys.exit(f'KE_AUTH_SECRET is too short: use at least {auth.MIN_SECRET_BYTES} characters.')
        return given, False
    return secrets.token_hex(24), True


def _head_revision():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    cfg = Config(str(ROOT / 'alembic.ini'))
    cfg.set_main_option('script_location', str(ROOT / 'migrations'))
    return ScriptDirectory.from_config(cfg).get_current_head()


def check_head(engine):
    import sqlalchemy as sa
    fix = 'Run `.venv\\Scripts\\python.exe -m alembic upgrade head` first (see docs/supabase.md).'
    if not sa.inspect(engine).has_table('alembic_version'):
        sys.exit(f'The database has no tables yet. {fix}')
    with engine.connect() as c:
        current = c.execute(sa.text('SELECT version_num FROM alembic_version')).scalars().all()
    if current != [_head_revision()]:
        sys.exit(f'The database is not up to date. {fix}')


def ensure_admin(conn, phone):
    """'created' or 'exists'. Stops (changing nothing) if the number already belongs to a non-admin account."""
    import sqlalchemy as sa
    row = conn.execute(sa.text('SELECT role FROM users WHERE phone = :p'), {'p': phone}).first()
    if row is None:
        conn.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i, 'admin', :p)"),
                     {'i': 'u-' + uuid.uuid4().hex, 'p': phone})
        return 'created'
    if row[0] != 'admin':
        sys.exit(f'That number already has a {row[0]} account, so it was not made an admin. '
                 'Use another number, or change the role yourself in the database.')
    return 'exists'


def has_admin(conn):
    import sqlalchemy as sa
    return bool(conn.execute(sa.text("SELECT 1 FROM users WHERE role = 'admin' LIMIT 1")).first())


def load_demo(conn, now, phone):
    """Demo data with the given admin in place of the fake demo admin. Adds only what is missing."""
    import sqlalchemy as sa
    from app import seed
    admin_id = conn.execute(sa.text("SELECT id FROM users WHERE phone = :p AND role = 'admin'"), {'p': phone}).scalar()
    data = {**seed.load_demo_data(), 'admin': {'id': admin_id, 'phone': phone}}
    return seed.seed_demo(conn, now, data)


def serve(app, port, level):
    run_demo.serve(app, HOST, port, level)  # no proxy in front: forwarded headers are ignored (see run_demo.serve)


def main(argv=None, env=None):
    env = os.environ if env is None else env
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if not run_demo.port_is_free(args.port):
        sys.exit(f'Port {args.port} is already in use, probably by another copy of the app. Stop that one first '
                 f'(Ctrl+C in its terminal), or choose another: --port {args.port + 1}')
    url = database_url(env)
    secret, generated = auth_secret(env)
    phone = admin_phone(args.admin) if args.admin else None
    real_sms = run_demo.sms_sender(env)
    level = run_demo.log_level(env)
    from app import routing
    try:
        road_router = routing.from_env(env)  # KE_ROUTING_URL: road distances; unset prices by the straight line
    except ValueError as exc:
        sys.exit(str(exc))

    import sqlalchemy as sa
    from app import api, auth, push, sweep
    engine = sa.create_engine(url, pool_pre_ping=True)
    check_head(engine)
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:  # one transaction: if anything below stops, nothing is kept
        if phone:
            print(f'Admin account: {ensure_admin(conn, phone)}.')
        if not has_admin(conn):
            sys.exit('The database has no admin yet. Start once with --admin YOUR-PHONE-NUMBER.')
        if args.load_demo:
            if not phone:
                sys.exit('--load-demo also needs --admin YOUR-PHONE-NUMBER, so the demo gets your admin and not a fake one.')
            made = load_demo(conn, now, phone)
            print('Demo data added: ' + ', '.join(f'{n} {k}' for k, n in made.items()) + '.')

    class PrintingSender(auth.SimulatedCodeSender):
        def send(self, phone_, code):
            super().send(phone_, code)
            print(f'\n  >>> Sign-in code for {phone_}: {code}\n', flush=True)

    service = auth.AuthService(auth.load_auth_config(), secret.encode(), real_sms or PrintingSender())
    push_cfg = push.load_push_config(env)
    app = api.create_app(engine, service, simulated_payments=args.simulated_payments, surface=args.surface,
                         courier_site_url=env.get('KE_COURIER_SITE_URL') or None,
                         restaurant_site_url=env.get('KE_RESTAURANT_SITE_URL') or None, road_router=road_router,
                         push_cfg=push_cfg)
    app.state.sweep = None if args.no_sweep else sweep.attach(app, engine, 60, retention_cfg=app.state.retention)
    if push_cfg is not None:
        push.attach(app, engine, push_cfg)
    site = 'Kigali Eats' if args.surface == 'all' else f'Kigali Eats {args.surface} site'
    print(f'\n{site} is running on your database: http://{HOST}:{args.port}/app/sign-in  (this computer only)')
    if args.surface in ('all', 'customer'):  # payments are the customer site's business
        print('Payments are SIMULATED: any signed-in customer can mark an order as paid.' if args.simulated_payments
              else 'Payments are not simulated, so an order cannot be paid until a real provider exists.')
    print("Sign-in codes are sent by SMS through Africa's Talking." if real_sms
          else 'Sign-in codes appear here. Press Ctrl+C to stop.')
    if generated:
        print('No KE_AUTH_SECRET was set, so everybody is signed out each time you restart.')
    print(flush=True)
    serve(app, args.port, level)


if __name__ == '__main__':
    main()
