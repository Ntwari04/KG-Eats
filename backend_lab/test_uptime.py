"""Uptime: /health tells an uptime checker (and Docker) whether a site can do its job, and a scheduled GitHub check
watches the four live addresses.

/health answers 200 while the site reaches the database. On the admin site, which runs the payment sweep, it also
answers 503 once the sweep has gone quiet (config/operations.json sweep_stale_minutes), because until it runs again
unpaid payments stay pending. The body says which part is down, never an error message or anything about a user.

The database tests need Postgres (see pg_testdb.py); the workflow and docs tests run anywhere.
"""
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
SITES = ('customer', 'restaurant', 'courier', 'admin')

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from fastapi.testclient import TestClient
    from app import heartbeat
    from app.api import create_app
    from app.auth import AuthConfig, AuthService
    from app.stats import OperationsConfig

    AUTH = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=3, lockout_seconds=900,
                      max_code_requests_per_hour=5, session_ttl_seconds=604_800)
    OPS = OperationsConfig(5, 10, 60, 20, 5)  # the sweep is called quiet after 5 minutes


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class HealthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        cls.auth = AuthService(AUTH, b'k' * 32, mock.Mock())
        cls.sites = {s: create_app(cls.engine, cls.auth, lambda: NOW, operations_cfg=OPS, surface=s) for s in SITES}

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM job_heartbeats'))

    def health(self, site):
        return TestClient(self.sites[site], base_url='https://testserver').get('/health')

    def beat(self, minutes_ago):
        heartbeat.beat(self.engine, heartbeat.PAYMENT_SWEEP, NOW - timedelta(minutes=minutes_ago))

    def test_every_site_is_up_while_it_reaches_the_database(self):
        self.beat(1)
        for site in SITES:
            with self.subTest(site=site):
                r = self.health(site)
                self.assertEqual(r.status_code, 200)
                self.assertEqual((r.json()['status'], r.json()['database']), ('ok', 'ok'))

    def test_a_site_that_cannot_reach_the_database_is_down_and_says_only_that(self):
        dead = sa.create_engine('postgresql+psycopg://nobody:secret@127.0.0.1:9/none',
                                connect_args={'connect_timeout': 2})
        try:
            for site in ('customer', 'admin'):
                with self.subTest(site=site):
                    app = create_app(dead, self.auth, lambda: NOW, operations_cfg=OPS, surface=site)
                    r = TestClient(app, base_url='https://testserver').get('/health')
                    self.assertEqual(r.status_code, 503)
                    self.assertEqual(r.json(), {'status': 'down', 'database': 'unreachable'})
                    self.assertNotIn('secret', r.text)
                    self.assertNotIn('127.0.0.1', r.text)
        finally:
            dead.dispose()

    def test_the_admin_site_is_down_once_the_payment_sweep_has_gone_quiet(self):
        self.beat(5)
        r = self.health('admin')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json(), {'status': 'down', 'database': 'ok', 'sweep': 'stale'})

    def test_a_recent_sweep_keeps_the_admin_site_up(self):
        self.beat(4)
        r = self.health('admin')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {'status': 'ok', 'database': 'ok', 'sweep': 'running'})

    def test_a_sweep_that_has_not_run_yet_does_not_page_anyone(self):
        r = self.health('admin')  # a fresh server, before its first round: the board says so instead
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['sweep'], 'never')

    def test_the_other_sites_do_not_run_the_sweep_so_they_do_not_report_it(self):
        self.beat(60)
        for site in ('customer', 'restaurant', 'courier'):
            with self.subTest(site=site):
                r = self.health(site)
                self.assertEqual(r.status_code, 200)
                self.assertNotIn('sweep', r.json())

    def test_the_answer_is_never_cached(self):
        for minutes_ago in (1, 60):  # up and down
            self.beat(minutes_ago)
            r = self.health('admin')
            with self.subTest(status=r.status_code):
                self.assertIn('no-store', r.headers.get('cache-control', ''))


class UptimeWorkflowTests(unittest.TestCase):
    """.github/workflows/uptime.yml: a free backup to an uptime service, run by GitHub on a schedule."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / '.github/workflows/uptime.yml').read_text(encoding='utf-8')

    def test_it_runs_on_a_schedule_and_by_hand(self):
        self.assertRegex(self.text, r"(?m)^\s+- cron: '\*/(5|10|15) \* \* \* \*'$")
        self.assertIn('workflow_dispatch:', self.text)

    def test_it_reads_the_domain_from_a_repository_variable_and_skips_until_one_is_set(self):
        self.assertIn('vars.KE_UPTIME_DOMAIN', self.text)
        self.assertRegex(self.text, r'(?s)if \[ -z "\$DOMAIN" \].*?exit 0')

    def test_it_checks_all_four_sites_health_over_https(self):
        for host in ('https://$DOMAIN/health', 'https://restaurant.$DOMAIN/health', 'https://courier.$DOMAIN/health',
                     'https://admin.$DOMAIN/health'):
            with self.subTest(host=host):
                self.assertIn(host, self.text)

    def test_any_answer_but_200_fails_the_run_after_all_four_are_tried(self):
        self.assertIn('--max-time', self.text)
        self.assertIn('-w', self.text)
        self.assertRegex(self.text, r'!= "200"')
        self.assertRegex(self.text, r'(?s)failed=1.*exit "?\$failed"?')

    def test_it_needs_no_secrets_and_no_write_access(self):
        self.assertNotIn('secrets.', self.text)
        self.assertRegex(self.text, r'(?m)^permissions: \{\}$')


class DeployDocTests(unittest.TestCase):
    def test_the_guide_tells_how_to_watch_the_four_sites(self):
        text = (ROOT / 'docs/deploy.md').read_text(encoding='utf-8')
        self.assertNotIn('Nothing pages you when a site is down', text)
        for needed in ('KE_UPTIME_DOMAIN', 'https://admin.', '/health', '503', 'sweep'):
            with self.subTest(needed=needed):
                self.assertIn(needed, text)
        self.assertTrue(re.search(r'(?i)uptimerobot|better stack', text))


if __name__ == '__main__':
    unittest.main()
