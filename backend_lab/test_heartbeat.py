"""The payment sweep leaves a heartbeat, and the admin board warns when it has stopped.

Every round of the sweep (the server's own, or `python -m app.sweep` from a scheduler) records the time and
whether it went well. The board shows 'running' only while the last round is recent (config/operations.json,
sweep_stale_minutes) and went well; otherwise it says plainly that the sweep never ran, has gone quiet, or is
failing, because until it runs an unpaid payment stays pending.

Needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
"""
import io
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from fastapi.testclient import TestClient
    from app import audit, heartbeat, sweep
    from app.api import create_app
    from app.auth import AuthConfig, AuthService
    from app.payments.service import PaymentsConfig
    from app.stats import OperationsConfig

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
PAY = PaymentsConfig(payment_timeout_seconds=120) if pg_testdb.AVAILABLE else None
OPS = OperationsConfig(5, 10, 60, 20, 5) if pg_testdb.AVAILABLE else None
AUTH = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=3, lockout_seconds=900,
                  max_code_requests_per_hour=5, session_ttl_seconds=604_800) if pg_testdb.AVAILABLE else None


def mins(n):
    return timedelta(minutes=n)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class HeartbeatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        audit.install(cls.engine)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('boss','admin','+250788700090'),"
                              "('cust','customer','+250788700091')"))
        cls.svc = AuthService(AUTH, b'k' * 32, mock.Mock())

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM job_heartbeats'))

    # --- helpers --------------------------------------------------------------------------------------------
    def status(self, now=NOW, stale=5):
        with self.engine.connect() as c:
            return heartbeat.status(c, heartbeat.PAYMENT_SWEEP, now, stale)

    def beat(self, when=NOW, error=None):
        heartbeat.beat(self.engine, heartbeat.PAYMENT_SWEEP, when, error)

    def wait_for(self, condition, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.02)
        return condition()

    # --- the record -------------------------------------------------------------------------------------------
    def test_before_any_round_the_state_is_never(self):
        self.assertEqual(self.status(), {'state': 'never', 'last_run_at': None, 'minutes_since': None, 'last_error': None})

    def test_a_recent_good_round_is_running(self):
        self.beat(NOW - mins(2))
        self.assertEqual(self.status(), {'state': 'running', 'last_run_at': NOW - mins(2), 'minutes_since': 2,
                                         'last_error': None})

    def test_exactly_the_limit_counts_as_gone_quiet_and_a_second_less_does_not(self):
        self.beat(NOW - mins(5))
        self.assertEqual(self.status(stale=5)['state'], 'stale')
        self.beat(NOW - mins(5) + timedelta(seconds=1))
        self.assertEqual(self.status(stale=5)['state'], 'running')
        self.assertEqual(self.status(stale=5)['minutes_since'], 4)  # whole minutes, rounded down

    def test_a_recent_round_that_went_wrong_is_failing_and_says_what_kind_of_error(self):
        self.beat(NOW - mins(1), error='OperationalError')
        got = self.status()
        self.assertEqual((got['state'], got['last_error'], got['minutes_since']), ('failing', 'OperationalError', 1))

    def test_gone_quiet_wins_over_failing(self):
        self.beat(NOW - mins(30), error='OperationalError')
        self.assertEqual(self.status()['state'], 'stale')

    def test_there_is_one_record_that_each_round_overwrites(self):
        self.beat(NOW - mins(10), error='OperationalError')
        self.beat(NOW - mins(1))
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text('SELECT COUNT(*) FROM job_heartbeats')).scalar(), 1)
        got = self.status()
        self.assertEqual((got['state'], got['last_error'], got['minutes_since']), ('running', None, 1))

    def test_a_clock_that_runs_behind_is_not_a_negative_age(self):
        self.beat(NOW + mins(3))
        self.assertEqual(self.status()['minutes_since'], 0)

    def test_only_a_known_job_may_beat_and_the_error_is_a_kind_not_a_message(self):
        with self.assertRaises(ValueError):
            heartbeat.beat(self.engine, 'something_else', NOW)
        for bad in ('database down at 0788123456', 'two words', '', 5, 'x' * 80):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.beat(error=bad)
        with self.assertRaises(ValueError):
            heartbeat.status(mock.Mock(), 'something_else', NOW, 5)

    def test_the_database_itself_refuses_an_unknown_job(self):
        with self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO job_heartbeats (name, last_run_at) VALUES ('rogue', now())"))

    # --- who beats -------------------------------------------------------------------------------------------
    def runner(self, every=0.05):
        return sweep.BackgroundSweep(self.engine, PAY, every, lambda: NOW)

    def test_the_server_sweep_beats_every_round(self):
        runner = self.runner()
        runner.start()
        try:
            self.assertTrue(self.wait_for(lambda: self.status()['state'] == 'running'))
        finally:
            runner.stop()
        self.assertEqual(self.status()['last_run_at'], NOW)

    def test_a_round_that_raises_is_recorded_by_the_kind_of_error_only(self):
        def broken(engine, now, cfg):
            raise sa.exc.OperationalError('x', {}, Exception('connection to 0788123456 lost'))

        runner = self.runner()
        with mock.patch.object(sweep, 'sweep_once', broken), self.assertLogs('kigali_eats', 'ERROR'):
            runner.start()
            try:
                self.assertTrue(self.wait_for(lambda: self.status()['state'] == 'failing'))
            finally:
                runner.stop()
        self.assertEqual(self.status()['last_error'], 'OperationalError')

    def test_a_round_that_could_not_sweep_some_payments_is_failing_too(self):
        runner = self.runner()
        with mock.patch.object(sweep, 'sweep_once', return_value={'timed_out': [], 'errors': 2}):
            runner.start()
            try:
                self.assertTrue(self.wait_for(lambda: self.status()['state'] == 'failing'))
            finally:
                runner.stop()
        self.assertEqual(self.status()['last_error'], 'PaymentErrors')

    def test_a_good_round_after_a_bad_one_clears_the_warning(self):
        results = [{'timed_out': [], 'errors': 1}]
        runner = self.runner()

        def sweep_once(engine, now, cfg):
            return results.pop(0) if results else {'timed_out': [], 'errors': 0}

        with mock.patch.object(sweep, 'sweep_once', sweep_once):
            runner.start()
            try:
                self.assertTrue(self.wait_for(lambda: runner.rounds >= 3))
            finally:
                runner.stop()
        self.assertEqual(self.status()['state'], 'running')

    def test_a_heartbeat_that_cannot_be_written_does_not_stop_the_sweep(self):
        runner = self.runner()
        with mock.patch.object(heartbeat, 'beat', side_effect=RuntimeError('db 0788123456')), \
                self.assertLogs('kigali_eats', 'ERROR') as logs:
            runner.start()
            try:
                self.assertTrue(self.wait_for(lambda: runner.rounds >= 3))
            finally:
                runner.stop()
        self.assertTrue(any('RuntimeError' in line for line in logs.output))
        self.assertFalse(any('0788123456' in line for line in logs.output))

    def test_the_sweep_command_beats_too(self):
        out = io.StringIO()
        code = sweep.main([], env={'KE_DATABASE_URL': self.url}, out=out, clock=lambda: NOW)
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(self.status()['state'], 'running')

    def test_the_sweep_command_records_a_failed_round(self):
        out = io.StringIO()
        with mock.patch.object(sweep, 'sweep_once', side_effect=RuntimeError('boom')), \
                self.assertLogs('kigali_eats', 'ERROR'):
            sweep.main([], env={'KE_DATABASE_URL': self.url}, out=out, clock=lambda: NOW)
        self.assertEqual((self.status()['state'], self.status()['last_error']), ('failing', 'RuntimeError'))

    def test_the_sweep_command_records_payments_it_could_not_sweep_as_failing(self):
        out = io.StringIO()
        with mock.patch.object(sweep, 'sweep_once', return_value={'timed_out': [], 'errors': 2}):
            sweep.main([], env={'KE_DATABASE_URL': self.url}, out=out, clock=lambda: NOW)
        got = self.status()
        self.assertEqual((got['state'], got['last_error']), ('failing', 'PaymentErrors'))

    # --- the board ---------------------------------------------------------------------------------------------
    def board(self, clock=lambda: NOW, cfg=OPS):
        app = create_app(self.engine, self.svc, clock, operations_cfg=cfg)
        browser = TestClient(app, follow_redirects=False)
        browser.cookies.set('ke_session', self.svc.create_token('boss', NOW))
        return browser

    def line(self, page):
        start = page.index('data-sweep')
        return page[page.rindex('<', 0, start):page.index('</p>', start)]

    def test_the_api_reports_the_sweep_to_admins(self):
        self.beat(NOW - mins(2))
        token = self.svc.create_token('boss', NOW)
        body = TestClient(create_app(self.engine, self.svc, lambda: NOW, operations_cfg=OPS)).get(
            '/admin/stats', headers={'Authorization': f'Bearer {token}'}).json()
        self.assertEqual((body['sweep']['state'], body['sweep']['minutes_since'], body['sweep']['last_error']),
                         ('running', 2, None))

    def test_the_board_says_running_calmly_when_all_is_well(self):
        self.beat(NOW - mins(1))
        page = self.board().get('/app/admin/operations').text
        line = self.line(page)
        self.assertIn('data-sweep="running"', line)
        self.assertIn('Payment sweep: running', line)
        self.assertIn('1 minute ago', line)
        self.assertNotIn('class="error"', line)
        self.assertNotIn('role="alert"', line)

    def test_the_board_warns_when_the_sweep_never_ran(self):
        line = self.line(self.board().get('/app/admin/operations').text)
        self.assertIn('data-sweep="never"', line)
        self.assertIn('has never run', line)
        self.assertIn('class="error"', line)
        self.assertIn('role="alert"', line)

    def test_the_board_warns_when_the_sweep_has_gone_quiet_and_says_for_how_long(self):
        self.beat(NOW - mins(42))
        line = self.line(self.board().get('/app/admin/operations').text)
        self.assertIn('data-sweep="stale"', line)
        self.assertIn('42 minutes ago', line)
        self.assertIn('role="alert"', line)

    def test_the_quiet_warning_says_one_minute_not_one_minutes(self):
        self.beat(NOW - mins(1))
        line = self.line(self.board(cfg=OperationsConfig(5, 10, 60, 20, 1)).get('/app/admin/operations').text)
        self.assertIn('data-sweep="stale"', line)
        self.assertIn('1 minute ago', line)
        self.assertNotIn('1 minutes', line)

    def test_the_board_warns_when_the_sweep_is_failing(self):
        self.beat(NOW - mins(1), error='OperationalError')
        line = self.line(self.board().get('/app/admin/operations').text)
        self.assertIn('data-sweep="failing"', line)
        self.assertIn('errors', line)
        self.assertIn('role="alert"', line)
        self.assertNotIn('OperationalError', line)  # a kind of error is for the logs, not for the board

    def test_how_quiet_is_too_quiet_comes_from_the_config(self):
        self.beat(NOW - mins(8))
        strict = self.board(cfg=OperationsConfig(5, 10, 60, 20, 5)).get('/app/admin/operations').text
        relaxed = self.board(cfg=OperationsConfig(5, 10, 60, 20, 30)).get('/app/admin/operations').text
        self.assertIn('data-sweep="stale"', strict)
        self.assertIn('data-sweep="running"', relaxed)

    def test_the_board_page_still_refreshes_by_itself_so_the_warning_appears_unprompted(self):
        self.assertIn('http-equiv="refresh"', self.board().get('/app/admin/operations').text)


if __name__ == '__main__':
    unittest.main()
