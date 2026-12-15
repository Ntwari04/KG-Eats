"""The payment sweep (python -m app.sweep): pending payments older than the timeout are timed out.

The rule itself is expire_stale_payments (tested in test_payments); this is the command that actually runs it,
one payment per transaction so one bad row cannot hold up the rest.

Needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
"""
import io
import json
import logging
import os
import subprocess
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
    from app import sweep
    from app.payments.provider import SimulatedProvider
    from app.payments.service import PaymentsConfig, apply_outcome, start_payment
    from app.placement import place_order
    from app.pricing import load_pricing_config
    from app.reconciliation import reconciliation_report

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
CFG = PaymentsConfig(payment_timeout_seconds=120) if pg_testdb.AVAILABLE else None


def secs(n):
    return timedelta(seconds=n)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class SweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        cls.pricing = load_pricing_config()
        cls.provider = SimulatedProvider()
        cls.n = 0
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES ('c1','customer'),('o1','restaurant')"))
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','o1','Imizi Kitchen',1500)"))
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf) VALUES ('m1','r1','Isombe',4500)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def pending(self, started):
        """An order with a payment started at `started`, still pending."""
        type(self).n += 1
        with self.engine.begin() as c:
            order = place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 2}], 'Kimironko market', 3000, 300,
                                f'sweep-key-{self.n:05d}', self.pricing)
            payment = start_payment(c, self.provider, 'c1', order['id'], '0788123456', started)
        return order['id'], payment['id']

    def states(self, order, payment):
        with self.engine.connect() as c:
            o = c.execute(sa.text('SELECT payment_status FROM orders WHERE id=:o'), {'o': order}).scalar()
            p = c.execute(sa.text('SELECT status FROM payments WHERE id=:p'), {'p': payment}).scalar()
        return o, p

    def events(self, payment):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT event FROM payment_events WHERE payment_id=:p ORDER BY id'),
                             {'p': payment}).scalars().all()

    # --- one sweep -------------------------------------------------------------------------------
    def test_a_payment_past_the_timeout_is_timed_out_and_a_fresh_one_is_left_alone(self):
        old_order, old = self.pending(NOW - secs(300))
        new_order, new = self.pending(NOW - secs(30))
        result = sweep.sweep_once(self.engine, NOW, CFG)
        self.assertIn(old, result['timed_out'])
        self.assertNotIn(new, result['timed_out'])
        self.assertEqual(result['errors'], 0)
        self.assertEqual(self.states(old_order, old), ('failed', 'timed_out'))
        self.assertEqual(self.states(new_order, new), ('pending', 'pending'))
        self.assertEqual(self.events(old)[-1], 'timed_out')

    def test_the_exact_timeout_counts_and_a_second_sweep_has_nothing_to_do(self):
        order, pid = self.pending(NOW - secs(120))
        self.assertIn(pid, sweep.sweep_once(self.engine, NOW, CFG)['timed_out'])
        again = sweep.sweep_once(self.engine, NOW, CFG)
        self.assertNotIn(pid, again['timed_out'])
        self.assertEqual(self.events(pid).count('timed_out'), 1)

    def test_a_late_success_after_the_sweep_still_counts_as_money_received(self):
        order, pid = self.pending(NOW - secs(300))
        sweep.sweep_once(self.engine, NOW, CFG)
        with self.engine.begin() as c:
            apply_outcome(c, pid, 'succeeded', NOW + secs(10))
        self.assertEqual(self.states(order, pid), ('paid', 'succeeded'))

    def test_a_payment_that_settled_after_the_list_was_made_is_not_reported_as_timed_out(self):
        order, pid = self.pending(NOW - secs(300))
        with self.engine.begin() as c:
            apply_outcome(c, pid, 'succeeded', NOW - secs(10))  # the money arrived while the sweep was starting
        with mock.patch.object(sweep, 'stale_payment_ids', return_value=[pid]):
            result = sweep.sweep_once(self.engine, NOW, CFG)
        self.assertEqual(result, {'timed_out': [], 'errors': 0})
        self.assertEqual(self.states(order, pid), ('paid', 'succeeded'))

    def test_finished_payments_are_never_touched(self):
        order, pid = self.pending(NOW - secs(300))
        with self.engine.begin() as c:
            apply_outcome(c, pid, 'succeeded', NOW - secs(250))
        self.assertNotIn(pid, sweep.sweep_once(self.engine, NOW + secs(9999), CFG)['timed_out'])
        self.assertEqual(self.states(order, pid), ('paid', 'succeeded'))

    def test_the_reconciliation_report_stops_listing_it_as_stuck(self):
        order, pid = self.pending(NOW - secs(300))
        with self.engine.connect() as c:
            stuck = [r['order_id'] for r in reconciliation_report(c, NOW, CFG)['stuck_pending_payments']]
        self.assertIn(order, stuck)
        sweep.sweep_once(self.engine, NOW, CFG)
        with self.engine.connect() as c:
            stuck = [r['order_id'] for r in reconciliation_report(c, NOW, CFG)['stuck_pending_payments']]
        self.assertNotIn(order, stuck)

    def test_one_bad_payment_does_not_stop_the_others(self):
        o1, first = self.pending(NOW - secs(400))
        o2, second = self.pending(NOW - secs(300))
        real = sweep.apply_outcome

        def flaky(conn, payment_id, outcome, now):
            if payment_id == first:
                raise RuntimeError('boom')
            return real(conn, payment_id, outcome, now)

        with mock.patch.object(sweep, 'apply_outcome', flaky), self.assertLogs('kigali_eats', 'WARNING') as logs:
            result = sweep.sweep_once(self.engine, NOW, CFG)
        self.assertEqual(result['errors'], 1)
        self.assertIn(second, result['timed_out'])
        self.assertNotIn(first, result['timed_out'])
        self.assertEqual(self.states(o2, second), ('failed', 'timed_out'))
        self.assertEqual(self.states(o1, first), ('pending', 'pending'))  # left for the next sweep
        self.assertTrue(any(first in line for line in logs.output))  # the payment id is logged, nothing personal
        self.assertFalse(any('0788123456' in line or '250788123456' in line for line in logs.output))

    # --- the command -----------------------------------------------------------------------------
    def run_main(self, argv, **kw):
        out = io.StringIO()
        code = sweep.main(argv, env={'KE_DATABASE_URL': self.url}, out=out, clock=lambda: NOW, **kw)
        return code, out.getvalue()

    def test_main_runs_once_and_says_what_it_did(self):
        order, pid = self.pending(NOW - secs(300))
        with self.assertLogs('kigali_eats.audit', 'INFO') as logs:  # the timeout is in the event log, like any other
            code, text = self.run_main([])
        self.assertEqual(code, 0, text)
        self.assertIn('timed out', text)
        self.assertTrue(any(getattr(r, 'fields', {}).get('payment_id') == pid and r.fields['event'] == 'timed_out'
                            for r in logs.records))
        self.assertEqual(self.states(order, pid), ('failed', 'timed_out'))

    def test_main_needs_a_database_and_a_sane_interval(self):
        out = io.StringIO()
        self.assertEqual(sweep.main([], env={}, out=out), 2)
        self.assertIn('KE_DATABASE_URL', out.getvalue())
        for bad in ('0', '-5', 'abc', '1.5'):
            with self.subTest(bad), self.assertRaises(SystemExit):
                with mock.patch('sys.stderr', io.StringIO()):
                    sweep.main(['--every', bad], env={'KE_DATABASE_URL': self.url}, out=io.StringIO())

    def test_main_returns_failure_when_a_payment_could_not_be_swept(self):
        self.pending(NOW - secs(300))
        with mock.patch.object(sweep, 'apply_outcome', side_effect=RuntimeError('boom')), \
                self.assertLogs('kigali_eats', 'WARNING'):
            code, text = self.run_main([])
        self.assertEqual(code, 1)
        self.assertIn('error', text)

    def test_a_timeout_that_is_rolled_back_is_not_in_the_event_log(self):
        order, pid = self.pending(NOW - secs(300))
        real = sweep.apply_outcome

        def applies_then_fails(conn, payment_id, outcome, now):
            real(conn, payment_id, outcome, now)
            raise RuntimeError('boom')  # after the event was queued, before the commit

        with mock.patch.object(sweep, 'apply_outcome', applies_then_fails),                 self.assertLogs('kigali_eats', 'WARNING'), self.assertNoLogs('kigali_eats.audit', 'INFO'):
            self.run_main([])
        self.assertEqual(self.states(order, pid), ('pending', 'pending'))

    def test_every_keeps_sweeping_on_a_timer(self):
        sleeps = []
        order, pid = self.pending(NOW - secs(300))
        code, text = self.run_main(['--every', '30'], sleep=sleeps.append, max_runs=3)
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [30, 30])  # three sweeps, a pause between each
        self.assertEqual(text.count('timed out'), 3)
        self.assertEqual(self.states(order, pid), ('failed', 'timed_out'))

    def test_every_survives_a_failing_sweep_round(self):
        calls = []

        def broken_then_fine(engine, now, cfg):
            calls.append(1)
            if len(calls) == 1:
                raise sa.exc.OperationalError('x', {}, Exception('db went away'))
            return {'timed_out': [], 'errors': 0}

        with mock.patch.object(sweep, 'sweep_once', broken_then_fine), self.assertLogs('kigali_eats', 'ERROR'):
            code, text = self.run_main(['--every', '5'], sleep=lambda s: None, max_runs=2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(code, 0)

    # --- sweeping inside the running server --------------------------------------------------------------
    def wait_for(self, condition, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.02)
        return condition()

    def background(self, every=0.05, clock=lambda: NOW):
        return sweep.BackgroundSweep(self.engine, CFG, every, clock)

    def test_the_background_sweep_times_out_stale_payments_and_leaves_fresh_ones(self):
        stale = self.pending(NOW - secs(300))
        fresh = self.pending(NOW - secs(30))
        runner = self.background()
        runner.start()
        try:
            self.assertTrue(self.wait_for(lambda: self.states(*stale) == ('failed', 'timed_out')))
        finally:
            runner.stop()
        self.assertEqual(self.states(*fresh), ('pending', 'pending'))

    def test_it_keeps_going_so_a_payment_that_goes_stale_later_is_caught_too(self):
        runner = self.background()
        runner.start()
        try:
            self.assertTrue(self.wait_for(lambda: runner.rounds >= 2))
            later = self.pending(NOW - secs(500))  # becomes stale only after the sweep is already running
            self.assertTrue(self.wait_for(lambda: self.states(*later) == ('failed', 'timed_out')))
        finally:
            runner.stop()

    def test_stopping_ends_the_thread_and_the_sweeping(self):
        runner = self.background()
        runner.start()
        self.assertTrue(self.wait_for(lambda: runner.rounds >= 1))
        runner.stop()
        self.assertFalse(runner.running)
        rounds = runner.rounds
        left = self.pending(NOW - secs(500))
        time.sleep(0.3)
        self.assertEqual((runner.rounds, self.states(*left)), (rounds, ('pending', 'pending')))
        runner.stop()  # stopping twice is fine
        self.assertFalse(runner.running)

    def test_starting_twice_does_not_start_a_second_thread(self):
        runner = self.background(every=60)
        before = threading.active_count()
        runner.start()
        runner.start()
        try:
            self.assertEqual(threading.active_count(), before + 1)
        finally:
            runner.stop()
        self.assertEqual(threading.active_count(), before)

    def test_the_first_round_is_straight_away_not_after_a_wait(self):
        runner = self.background(every=3600)
        runner.start()
        try:
            self.assertTrue(self.wait_for(lambda: runner.rounds >= 1, seconds=5))
        finally:
            runner.stop()

    def test_a_wait_that_is_not_above_zero_is_refused(self):
        for bad in (0, -1, 0.0, float('nan')):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.background(every=bad)

    def test_attaching_to_an_app_keeps_the_sweep_on_the_app_and_runs_it_with_the_app(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        plain = FastAPI()
        runner = sweep.attach(plain, self.engine, 3600, CFG, lambda: NOW)
        self.assertIs(plain.state.sweep, runner)
        self.assertFalse(runner.running)
        with TestClient(plain):
            self.assertTrue(runner.running)
        self.assertFalse(runner.running)

    def test_a_failing_round_does_not_end_the_sweep(self):
        calls = []

        def broken_then_fine(engine, now, cfg):
            calls.append(1)
            if len(calls) == 1:
                raise sa.exc.OperationalError('x', {}, Exception('db went away with 0788123456 in it'))
            return {'timed_out': [], 'errors': 0}

        runner = self.background()
        with mock.patch.object(sweep, 'sweep_once', broken_then_fine), self.assertLogs('kigali_eats', 'ERROR') as logs:
            runner.start()
            try:
                self.assertTrue(self.wait_for(lambda: len(calls) >= 3))
            finally:
                runner.stop()
        self.assertTrue(any('OperationalError' in line for line in logs.output))
        self.assertFalse(any('0788123456' in line for line in logs.output))  # the type of error, never its text

    def test_the_server_sweeps_while_it_runs_and_stops_when_it_stops(self):
        from fastapi.testclient import TestClient
        from app import main
        order, pid = self.pending(datetime.now(timezone.utc) - secs(3600))
        env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_SWEEP_EVERY': '1'}
        with mock.patch.dict(os.environ, env):
            app = main.create()
        self.assertIsNotNone(app.state.sweep)
        self.assertFalse(app.state.sweep.running)  # nothing runs until the server does
        with TestClient(app):
            self.assertTrue(app.state.sweep.running)
            self.assertTrue(self.wait_for(lambda: self.states(order, pid) == ('failed', 'timed_out')))
        self.assertFalse(app.state.sweep.running)

    def test_the_server_can_be_told_not_to_sweep(self):
        from app import main
        for off in ('0', 'off'):
            env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_SWEEP_EVERY': off}
            with self.subTest(off), mock.patch.dict(os.environ, env):
                self.assertIsNone(main.create().state.sweep)

    def test_a_bad_setting_stops_the_server_from_starting(self):
        from app import main
        env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_SWEEP_EVERY': 'often'}
        with mock.patch.dict(os.environ, env), self.assertRaisesRegex(RuntimeError, 'KE_SWEEP_EVERY'):
            main.create()

    def test_the_real_command_line_works(self):
        order, pid = self.pending(datetime.now(timezone.utc) - secs(3600))
        env = {**os.environ, 'KE_DATABASE_URL': self.url}
        done = subprocess.run([sys.executable, '-m', 'app.sweep'], cwd=ROOT, env=env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr.replace(self.url, '<url>'))
        self.assertIn('timed out', done.stdout)
        self.assertEqual(self.states(order, pid), ('failed', 'timed_out'))


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)  # the app's libraries are installed with it
class IntervalSettingTests(unittest.TestCase):
    """KE_SWEEP_EVERY: how often the running server sweeps. Needs no database, only the app's libraries."""

    def setUp(self):
        from app import sweep as module
        self.read = module.interval_from_env

    def test_it_sweeps_every_minute_unless_told_otherwise(self):
        self.assertEqual(self.read({}), 60)
        self.assertEqual(self.read({'KE_SWEEP_EVERY': ''}), 60)
        self.assertEqual(self.read({'KE_SWEEP_EVERY': ' 45 '}), 45)

    def test_zero_or_off_turns_it_off_for_those_who_use_a_scheduler(self):
        for value in ('0', 'off', 'OFF', 'Off'):
            with self.subTest(value):
                self.assertIsNone(self.read({'KE_SWEEP_EVERY': value}))

    def test_anything_else_is_refused_by_name(self):
        for bad in ('often', '-5', '1.5', '1e3', '86401', '5 seconds', '00', '000'):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, 'KE_SWEEP_EVERY'):
                self.read({'KE_SWEEP_EVERY': bad})
        self.assertEqual(self.read({'KE_SWEEP_EVERY': '86400'}), 86400)  # a day is the longest wait


if __name__ == '__main__':
    unittest.main()
