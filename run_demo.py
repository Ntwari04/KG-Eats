"""Run Kigali Eats on your own computer for a look around (development only).

    .venv\\Scripts\\python.exe run_demo.py

What it does, in order:
  1. Reads the password of the local Postgres container `kigali-eats-pg` (start it first: docker start kigali-eats-pg).
  2. Creates a fresh database called ke_demo, applies the migrations and loads the demo data (config/demo.json).
  3. Starts the app on http://127.0.0.1:8000 in DEMO MODE: payments are simulated and nobody pays real money.
  4. Prints every sign-in code in this terminal, because no SMS is sent.

It deletes and recreates the ke_demo database each time. Never use it for real customers.
Every request is printed in the terminal (set KE_DEMO_LOG=off to silence that). Stop it with Ctrl+C.

To open it from a phone on your home Wi-Fi, set KE_DEMO_HOST to this computer's Wi-Fi address (see ipconfig).
Anyone on that network can then open it. It is plain http, so the courier app and the browser's location do not work.

To try Africa's Talking's sandbox instead of printing the codes, set KE_SMS_PROVIDER and the KE_AT_* settings first
(see app/sms.py and docs/supabase.md); the codes are then sent as SMS and never printed.
"""
import ipaddress
import os
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'backend_lab'))

PORT = int(os.environ.get('KE_DEMO_PORT', '8000'))
DB_NAME = os.environ.get('KE_DEMO_DB', 'ke_demo')
HOME_NETWORKS = [ipaddress.IPv4Network(n) for n in ('127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]


def serve(app, host, port, level):
    """Run the app on this computer, with no proxy in front. The forwarded headers are switched off: left on, uvicorn
    trusts X-Forwarded-For from 127.0.0.1 and takes the visitor's address from it, so a visitor could pick a fresh
    address for every request and get round the per-address limits on sign-in codes."""
    import uvicorn
    uvicorn.run(app, host=host, port=port, log_level=level, proxy_headers=False)


def demo_host(env=None):
    """The address to listen on: this computer only, or with KE_DEMO_HOST your own address on a home network, so a
    phone on the same Wi-Fi can open the demo. Every interface (0.0.0.0) and public addresses are refused."""
    value = (os.environ if env is None else env).get('KE_DEMO_HOST', '').strip() or '127.0.0.1'
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        address = None
    if address is None or not any(address in net for net in HOME_NETWORKS):
        sys.exit('KE_DEMO_HOST must be an address on your own network, such as 192.168.0.10.')
    return value


def port_is_free(port, host='127.0.0.1'):
    import socket
    with socket.socket() as s:
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def log_level(env=None):
    """Each request is printed in the terminal (method, path, status) unless KE_DEMO_LOG is 0/off/false/no.
    Form fields are never printed, so sign-in codes and phone numbers stay out of it."""
    value = (os.environ if env is None else env).get('KE_DEMO_LOG', 'on').strip().lower()
    if value in ('1', 'on', 'true', 'yes'):
        return 'info'
    if value in ('0', 'off', 'false', 'no'):
        return 'warning'
    sys.exit('KE_DEMO_LOG must be on or off.')


def sms_sender(env=None):
    """The real SMS sender when KE_SMS_PROVIDER and KE_AT_* are set (to try Africa's Talking's sandbox), else None:
    then the codes are printed in this terminal. A wrong setting stops the demo with a message that never repeats it."""
    from app import sms
    try:
        return sms.from_env(os.environ if env is None else env)
    except ValueError as exc:
        sys.exit(str(exc))


def container_password():
    out = subprocess.run(['docker', 'exec', 'kigali-eats-pg', 'printenv', 'POSTGRES_PASSWORD'],
                         capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip():
        sys.exit('Cannot reach the Postgres container. Start Docker, then run: docker start kigali-eats-pg')
    return out.stdout.strip()


def fresh_database(server):
    import sqlalchemy as sa
    admin = sa.create_engine(server, isolation_level='AUTOCOMMIT')
    with admin.connect() as c:
        c.execute(sa.text(f'DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)'))
        c.execute(sa.text(f'CREATE DATABASE {DB_NAME}'))
    admin.dispose()
    url = server.set(database=DB_NAME).render_as_string(hide_password=False)
    import pg_testdb
    from alembic import command
    command.upgrade(pg_testdb.alembic_config(url), 'head')
    from app import seed
    engine = sa.create_engine(url)
    with engine.begin() as c:
        seed.seed_demo(c, datetime.now(timezone.utc))
    engine.dispose()
    return url


def main():
    # Check first: a second copy would otherwise reset ke_demo under the first one, which then rejects every
    # sign-in and sends people back to the phone-number page.
    host = demo_host()
    if not port_is_free(PORT) or (host != '127.0.0.1' and not port_is_free(PORT, host)):
        sys.exit(f'Port {PORT} is already in use, probably by another copy of this demo. Stop that one first '
                 f'(Ctrl+C in its terminal), or pick another port: $env:KE_DEMO_PORT = "{PORT + 1}"')
    real_sms = sms_sender()  # before the database is touched: a typo must not cost you the demo data
    # Heavy imports come after the check, so it can be tested with the standard library alone.
    import sqlalchemy as sa

    server = sa.engine.make_url(f'postgresql+psycopg://postgres:{container_password()}@127.0.0.1:54330/postgres')
    url = fresh_database(server)
    os.environ.update({'KE_DATABASE_URL': url, 'KE_AUTH_SECRET': secrets.token_hex(24), 'KE_SIMULATED_PAYMENTS': '1'})
    from app import api, auth, push, sweep

    class PrintingSender(auth.SimulatedCodeSender):
        def send(self, phone, code):
            super().send(phone, code)
            print(f'\n  >>> Sign-in code for {phone}: {code}\n', flush=True)

    from app import mail, mail_jobs

    class PrintingMail:  # no mail server set: emails appear here, like the SMS codes
        def send(self, to, subject, body):
            print(f'\n  >>> Email to {to}: {subject}\n{body}\n', flush=True)

    engine = sa.create_engine(url, pool_pre_ping=True)
    service = auth.AuthService(auth.load_auth_config(), auth.secret_from_env(), real_sms or PrintingSender())
    push_cfg = push.load_push_config(os.environ)
    app = api.create_app(engine, service, simulated_payments=True, push_cfg=push_cfg)
    app.state.sweep = sweep.attach(app, engine, 60, retention_cfg=app.state.retention)
    app.state.mail = mail.from_env(os.environ) or PrintingMail()
    mail_jobs.attach(app, engine, app.state.mail, mail.alert_address(os.environ))
    if push_cfg is not None:
        push.attach(app, engine, push_cfg)
    print(f'\nKigali Eats demo is running: http://{host}:{PORT}/app/sign-in')
    if host != '127.0.0.1':
        print('Anyone on this network can open it while it runs. Demo data only.')
    print('Demo phones: admin 0788000001, customer 0788000002, courier 0788000003, owners 0788000004 and 0788000005.')
    if real_sms:
        print(f"Sign-in codes are sent by SMS through Africa's Talking ({'SANDBOX' if real_sms.sandbox else 'LIVE'}); "
              'they are not printed here. Press Ctrl+C to stop.\n', flush=True)
    else:
        print('Sign-in codes appear here. Press Ctrl+C to stop.\n', flush=True)
    serve(app, host, PORT, log_level())


if __name__ == '__main__':
    main()
