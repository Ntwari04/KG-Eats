"""Run the four Kigali Eats sites together on this computer: customer, restaurant, courier and admin.

    start                  (start.cmd: the same as the line below, for every day)
    .venv\\Scripts\\python.exe run_sites.py --migrate --simulated-payments

    .venv\\Scripts\\python.exe run_sites.py --admin 0788123456 --load-demo --simulated-payments   (the first run)

Settings (KE_DATABASE_URL, KE_AUTH_SECRET and the rest) come from your terminal, or from a .env file next to this
script for any that the terminal does not set: copy .env.example to .env and fill it in. .env stays on this computer
(it is in .gitignore) and its values are never printed. --migrate applies any new database migrations first, the same
as `alembic upgrade head`; without it the sites refuse to start on a database that is not up to date.

Each site is its own server on its own port, all on the database in KE_DATABASE_URL, and each keeps its own sign-in cookie,
so you can be the admin, a restaurant, a courier and a customer in four browser tabs at once.

    customer    http://127.0.0.1:8010/app/sign-in
    restaurant  http://127.0.0.1:8011/app/sign-in
    courier     http://127.0.0.1:8012/app/sign-in
    admin       http://127.0.0.1:8013/app/sign-in        (--base-port N moves all four)

The admin site starts first, alone, because only it may make the first admin account (--admin) or load the demo data
(--load-demo); the other three start once it answers. Only the admin site runs the payment sweep, and only the customer
site gets --simulated-payments. Press Ctrl+C once to stop all four. It uses run_supabase.py for each site, so the same
rules apply: it never resets or deletes anything, and sign-in codes are printed here unless an SMS provider is set.
Everything is reachable from this computer only.
"""
import argparse
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'backend_lab'))

import run_demo  # noqa: E402  (its port check)
import run_supabase  # noqa: E402  (its database address and secret checks)

SITES = ('customer', 'restaurant', 'courier', 'admin')
START_ORDER = ('admin', 'customer', 'restaurant', 'courier')
DEFAULT_BASE_PORT = 8010
HOST = run_supabase.HOST
READY_SECONDS = 90


def parse_args(argv):
    p = argparse.ArgumentParser(prog='run_sites.py', description='Run the customer, restaurant, courier and admin sites.')
    p.add_argument('--admin', metavar='PHONE', help='make this Rwandan mobile number an admin (needed on the first run)')
    p.add_argument('--load-demo', action='store_true', help='add the demo restaurants, dishes and accounts')
    p.add_argument('--simulated-payments', action='store_true',
                   help='let a signed-in customer mark their own order as paid (the customer site only; for a look around)')
    p.add_argument('--migrate', action='store_true',
                   help='bring the database up to date (alembic upgrade head) before starting')
    p.add_argument('--base-port', type=int, default=DEFAULT_BASE_PORT,
                   help='the customer site port; restaurant, courier and admin use the next three (default %(default)s)')
    return p.parse_args(argv)


def ports_for(base):
    return {site: base + i for i, site in enumerate(SITES)}


def urls(ports):
    return {site: f'http://{HOST}:{port}/app/sign-in' for site, port in ports.items()}


def child_args(site, port, args):
    """The command line, after run_supabase.py, for one site."""
    cmd = ['--surface', site, '--port', str(port)]
    if site == 'admin':  # only the admin site makes the admin account, loads the demo and runs the payment sweep
        if args.admin:
            cmd += ['--admin', args.admin]
        if args.load_demo:
            cmd += ['--load-demo']
    else:
        cmd += ['--no-sweep']
    if site == 'customer' and args.simulated_payments:
        cmd += ['--simulated-payments']
    return cmd


def prefixed(site, line):
    return f'[{site}]'.ljust(13) + line


def read_env_file(path):
    """KEY=VALUE lines from a .env file; # comments, blank lines and lines without a name are skipped. {} if no file."""
    try:
        text = Path(path).read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return {}
    found = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = (part.strip() for part in line.split('=', 1))
        if not key or not key.replace('_', '').isalnum():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        found[key] = value
    return found


def migrate(url):
    """alembic upgrade head on this database."""
    from alembic import command
    from alembic.config import Config
    cfg = Config(str(ROOT / 'alembic.ini'))
    cfg.set_main_option('script_location', str(ROOT / 'migrations'))
    cfg.set_main_option('sqlalchemy.url', url.replace('%', '%%'))  # the ini format reads % specially
    command.upgrade(cfg, 'head')


def migrate_or_stop(url, migrate):
    print('Bringing the database up to date...', flush=True)
    try:
        migrate(url)
    except Exception as exc:  # never shows the address: the message may hold the host but not the password
        reason = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
        password = url.split('://', 1)[-1].split('@', 1)[0].partition(':')[2] if '@' in url else ''
        if password:
            reason = reason.replace(password, '***')
        sys.exit(f'The database could not be brought up to date, so no site was started: {reason}')
    print('Database is up to date.', flush=True)


def spawn(site, cmd, env):
    """Start one site as a child process whose output is shown here, each line marked with the site's name."""
    proc = subprocess.Popen(cmd, env=env, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding='utf-8', errors='replace', bufsize=1)

    def pump():
        for line in proc.stdout:
            line = line.rstrip('\r\n')
            if line:
                print(prefixed(site, line), flush=True)
    threading.Thread(target=pump, daemon=True).start()
    return proc


def wait_ready(port, proc, timeout):
    """True once something answers on the port; False if the process stops first or the time runs out."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection((HOST, port), timeout=1):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def stop_all(procs):
    for proc in procs.values():
        if proc.poll() is None:
            proc.terminate()
    for proc in procs.values():
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


def main(argv=None, env=None, spawn=spawn, wait_ready=wait_ready, sleep=time.sleep, migrate=migrate, env_file=None):
    if env is None and env_file is None:
        env_file = ROOT / '.env'
    env = dict(os.environ if env is None else env)
    if env_file is not None:
        env = {**read_env_file(env_file), **env}  # the terminal wins over the file
    args = parse_args(sys.argv[1:] if argv is None else argv)
    ports = ports_for(args.base_port)
    busy = [f'{site} (port {port})' for site, port in ports.items() if not run_demo.port_is_free(port)]
    if busy:
        sys.exit('These ports are already in use, probably by another copy of the app: ' + ', '.join(busy) +
                 '. Stop that one (Ctrl+C in its terminal), or choose another range with --base-port.')
    url = run_supabase.database_url(env)  # stops with a plain message if it is not set; never shown
    if args.migrate:
        migrate_or_stop(url, migrate)
    secret, generated = run_supabase.auth_secret(env)
    child_env = {**env, 'KE_AUTH_SECRET': secret, 'PYTHONUNBUFFERED': '1'}
    child_env.setdefault('KE_COURIER_SITE_URL', f'http://{HOST}:{ports["courier"]}')  # the customer's "Deliver" card
    child_env.setdefault('KE_RESTAURANT_SITE_URL', f'http://{HOST}:{ports["restaurant"]}')  # "Add your restaurant"

    def start(site):
        return spawn(site, [sys.executable, str(ROOT / 'run_supabase.py')] + child_args(site, ports[site], args), child_env)

    procs = {}
    try:
        procs['admin'] = start('admin')
        if not wait_ready(ports['admin'], procs['admin'], READY_SECONDS):
            stop_all(procs)
            sys.exit('The admin site did not start, so the others were not started. Its messages are above.')
        for site in START_ORDER[1:]:
            procs[site] = start(site)
        print('\nKigali Eats is running on your database, one site per audience (this computer only):')
        for site, url in urls(ports).items():
            print(f'  {site:<11} {url}')
        print('Use a different browser tab or window for each: every site keeps its own sign-in.')
        if generated:
            print('No KE_AUTH_SECRET was set, so everybody is signed out each time you restart.')
        print('Press Ctrl+C to stop all four.\n', flush=True)
        while True:
            sleep(1)
            gone = [site for site, proc in procs.items() if proc.poll() is not None]
            if gone:
                print(f'\nThe {gone[0]} site stopped. Stopping the others.', flush=True)
                break
    except KeyboardInterrupt:
        print('\nStopping all four sites.', flush=True)
    finally:
        stop_all(procs)


if __name__ == '__main__':
    main()
