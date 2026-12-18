"""The app can be served: uvicorn is a listed requirement and `uvicorn --factory app.main:create` really answers.

The serving test needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent


class RequirementsTests(unittest.TestCase):
    def test_uvicorn_is_a_requirement(self):
        lines = [l.strip().lower() for l in (ROOT / 'requirements.txt').read_text(encoding='utf-8').splitlines()]
        self.assertTrue(any(re.match(r'uvicorn(\[[a-z,]+\])?(>=|==|~=)\d', l) for l in lines), lines)

    def test_the_main_module_no_longer_says_uvicorn_is_missing(self):
        self.assertNotIn('not in requirements', (ROOT / 'app' / 'main.py').read_text(encoding='utf-8'))


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class ServeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            cls.port = s.getsockname()[1]
        env = {**os.environ, 'KE_DATABASE_URL': cls.url, 'KE_AUTH_SECRET': 'x' * 40}
        env['KE_SWEEP_EVERY'] = '1'
        env.pop('KE_API_DOCS', None)
        cls.logdir = tempfile.mkdtemp(prefix='ke-serve-')
        cls.log = Path(cls.logdir) / 'server.log'
        cls.logfile = open(cls.log, 'wb')
        cls.proc = subprocess.Popen(
            [sys.executable, '-m', 'uvicorn', '--factory', 'app.main:create', '--host', '127.0.0.1',
             '--port', str(cls.port)], cwd=ROOT, env=env, stdout=cls.logfile, stderr=subprocess.STDOUT)
        deadline = time.time() + 40
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                break
            try:
                cls.get('/app/sign-in')
                return
            except OSError:
                time.sleep(0.3)
        cls.tearDownClass()
        raise AssertionError('the server did not start; log: ' + cls.tail())

    @classmethod
    def tail(cls):
        cls.logfile.flush()
        text = cls.log.read_text(encoding='utf-8', errors='replace') if cls.log.exists() else ''
        return text[-1500:].replace(cls.url, '<database url>')

    @classmethod
    def tearDownClass(cls):
        if cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(10)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        cls.logfile.close()
        shutil.rmtree(cls.logdir, ignore_errors=True)
        cls.drop()

    @classmethod
    def get(cls, path):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{cls.port}{path}', timeout=5) as r:
                return r.status, r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode('utf-8', 'replace')

    def test_a_screen_is_served_over_real_http(self):
        status, body = self.get('/app/sign-in')
        self.assertEqual(status, 200)
        self.assertIn('<form', body)

    def test_the_stylesheet_is_served(self):
        status, body = self.get('/app/static/style.css')
        self.assertEqual(status, 200)
        self.assertIn('--indigo: #5145E5', body)

    def test_the_api_answers_and_refuses_strangers(self):
        self.assertEqual(self.get('/me')[0], 401)

    def test_the_route_list_is_not_published_unless_asked(self):
        for path in ('/docs', '/redoc', '/openapi.json'):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_the_running_server_times_out_an_unpaid_payment_by_itself(self):
        import sqlalchemy as sa
        from datetime import datetime, timedelta, timezone
        from app.payments.provider import SimulatedProvider
        from app.payments.service import start_payment
        from app.placement import place_order
        from app.pricing import load_pricing_config
        engine = sa.create_engine(self.url)
        try:
            with engine.begin() as c:
                c.execute(sa.text("INSERT INTO users (id, role) VALUES ('c1','customer'),('o1','restaurant')"))
                c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','o1','Imizi Kitchen',1500)"))
                c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf) VALUES ('m1','r1','Isombe',4500)"))
                order = place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 3000, 300,
                                    'serve-sweep-key', load_pricing_config())
                payment = start_payment(c, SimulatedProvider(), 'c1', order['id'], '0788123456',
                                        datetime.now(timezone.utc) - timedelta(hours=1))
            status = None
            for _ in range(100):  # the server sweeps every second
                with engine.connect() as c:
                    status = c.execute(sa.text('SELECT status FROM payments WHERE id = :p'), {'p': payment['id']}).scalar()
                if status == 'timed_out':
                    break
                time.sleep(0.2)
            self.assertEqual(status, 'timed_out', self.tail())
        finally:
            engine.dispose()


if __name__ == '__main__':
    unittest.main()
