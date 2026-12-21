"""Retention of the sign-in trail: records older than config/retention.json's window are removed, nothing else.

auth_events can only grow: a trigger refuses updates, deletes and truncates. Retention is the one controlled way
to remove rows: a delete is allowed only inside a transaction that says it is a purge, only on this table, and
only for rows older than the window. Everything else about the table stays append-only. The window in the
shipped file is a placeholder for the team to agree.

Needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
"""
import io
import json
import os
import sys
import tempfile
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
    from app import audit, retention, sweep
    from app.api import create_app
    from app.auth import AuthConfig, AuthService
    from app.payments.service import PaymentsConfig
    from app.retention import RetentionConfig


    def RC(auth_days, rejected_days=30, unused_days=7):
        return RetentionConfig(auth_days, rejected_days, unused_days)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
PHONE, OTHER = '+250788500001', '+250788500002'
AUTH = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=3, lockout_seconds=900,
                  max_code_requests_per_hour=5, session_ttl_seconds=604_800) if pg_testdb.AVAILABLE else None


def days(n):
    return timedelta(days=n)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class RetentionConfigTests(unittest.TestCase):
    def write(self, content):
        folder = tempfile.mkdtemp(prefix='ke-retention-')
        self.addCleanup(lambda: [p.unlink() for p in Path(folder).iterdir()] and Path(folder).rmdir())
        path = Path(folder) / 'retention.json'
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding='utf-8')
        return path

    def test_the_shipped_file_loads(self):
        cfg = retention.load_retention_config()
        self.assertIs(type(cfg.auth_events_days), int)
        self.assertGreaterEqual(cfg.auth_events_days, 1)

    def test_a_file_can_be_chosen_by_environment_variable(self):
        path = self.write({'auth_events_days': 45, 'rejected_photos_days': 20, 'unused_photos_days': 3,
                           'courier_positions_hours': 12, 'notifications_days': 60})
        with mock.patch.dict(os.environ, {'KE_RETENTION_CONFIG': str(path)}):
            cfg = retention.load_retention_config()
        self.assertEqual((cfg.auth_events_days, cfg.rejected_photos_days, cfg.unused_photos_days,
                          cfg.courier_positions_hours, cfg.notifications_days), (45, 20, 3, 12, 60))

    def test_bad_files_are_refused(self):
        good = {'auth_events_days': 30, 'rejected_photos_days': 30, 'unused_photos_days': 7,
                'courier_positions_hours': 24, 'notifications_days': 90}
        longest = {key: 3650 for key in good}
        longest['courier_positions_hours'] = 168  # a week: a position only matters while a delivery is under way
        bad = {'not an object': '[1]', 'missing everything': {}, 'extra key': {**good, 'x': 1}}
        for key in good:
            bad[f'{key} missing'] = {k: v for k, v in good.items() if k != key}
            for label, value in {'zero': 0, 'negative': -1, 'over the longest': longest[key] + 1, 'text': '30',
                                 'boolean': True, 'fraction': 1.5}.items():
                bad[f'{key} {label}'] = {**good, key: value}
        for label, content in bad.items():
            with self.subTest(label), self.assertRaises(ValueError):
                retention.load_retention_config(self.write(content))
        for key in good:
            for ok in (1, longest[key]):
                self.assertEqual(getattr(retention.load_retention_config(self.write({**good, key: ok})), key), ok)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class PurgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        audit.install(cls.engine)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('boss','admin','+250788500090')"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):  # the table only grows, so the guard is switched off just to empty it between tests
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text('DELETE FROM auth_events'))
            c.execute(sa.text('DELETE FROM catalog_events'))

    # --- helpers ---------------------------------------------------------------------------------------
    def add(self, when, event='signed_in', phone=PHONE):
        with self.engine.begin() as c:
            c.execute(sa.text('INSERT INTO auth_events (phone, event, created_at) VALUES (:p, :e, :t)'),
                      {'p': phone, 'e': event, 't': when})

    def events(self):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT event FROM auth_events ORDER BY created_at, id')).scalars().all()

    def purge(self, window=30, **kw):
        return retention.purge_auth_events(self.engine, NOW, RC(window), **kw)

    # --- what is removed ---------------------------------------------------------------------------------
    def test_only_records_older_than_the_window_are_removed(self):
        self.add(NOW - days(31), 'wrong_code')
        self.add(NOW - days(30), 'code_requested')  # exactly at the edge: not older, kept
        self.add(NOW - days(29), 'signed_in')
        self.add(NOW, 'signed_out')
        self.assertEqual(self.purge(30), 1)
        self.assertEqual(self.events(), ['code_requested', 'signed_in', 'signed_out'])

    def test_one_second_past_the_edge_goes(self):
        self.add(NOW - days(30) - timedelta(seconds=1), 'wrong_code')
        self.add(NOW - days(30) + timedelta(seconds=1), 'signed_in')
        self.assertEqual(self.purge(30), 1)
        self.assertEqual(self.events(), ['signed_in'])

    def test_a_longer_window_keeps_more(self):
        self.add(NOW - days(100))
        self.assertEqual(self.purge(365), 0)
        self.assertEqual(self.purge(99), 1)
        self.assertEqual(self.events(), [])

    def test_nothing_to_remove_is_fine_and_says_zero(self):
        self.assertEqual(self.purge(), 0)
        self.add(NOW)
        self.assertEqual(self.purge(), 0)
        self.assertEqual(len(self.events()), 1)

    def test_many_old_records_go_in_small_batches(self):
        for n in range(12):
            self.add(NOW - days(60) - timedelta(minutes=n), phone=PHONE if n % 2 else OTHER)
        self.add(NOW - days(1))
        self.assertEqual(self.purge(30, batch=5), 12)
        self.assertEqual(len(self.events()), 1)

    def test_a_batch_must_be_a_positive_whole_number(self):
        for bad in (0, -1, 2.5, None, '5', True):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.purge(30, batch=bad)

    def test_nothing_but_the_sign_in_trail_is_touched(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO catalog_events (actor_id, subject_type, subject_id, event, created_at) "
                              "VALUES ('boss','menu_item','m1','price_changed', :t)"), {'t': NOW - days(900)})
        self.add(NOW - days(900))
        self.assertEqual(self.purge(30), 1)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text('SELECT COUNT(*) FROM catalog_events')).scalar(), 1)

    # --- the table is still append-only for everything else ----------------------------------------------
    def refused(self, sql, flag=None):
        with self.assertRaisesRegex(sa.exc.DBAPIError, 'cannot be changed or deleted|append-only'):
            with self.engine.begin() as c:
                if flag is not None:
                    c.execute(sa.text("SELECT set_config('ke.purge_auth_events', :f, true)"), {'f': flag})
                c.execute(sa.text(sql))

    def test_without_the_purge_a_delete_is_still_refused(self):
        self.add(NOW - days(900))
        self.refused('DELETE FROM auth_events')
        self.assertEqual(len(self.events()), 1)

    def test_updates_and_truncates_are_refused_even_inside_a_purge(self):
        self.add(NOW - days(900))
        for sql in ("UPDATE auth_events SET event = 'signed_out'", 'TRUNCATE auth_events'):
            with self.subTest(sql):
                self.refused(sql, flag='on')
        self.assertEqual(len(self.events()), 1)

    def test_only_the_exact_word_on_opens_the_delete(self):
        self.add(NOW - days(900))
        for flag in ('off', 'true', '1', 'ON ', ''):
            with self.subTest(flag):
                self.refused('DELETE FROM auth_events', flag=flag)
        self.assertEqual(len(self.events()), 1)

    def test_the_purge_setting_does_not_open_the_other_event_tables(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO catalog_events (actor_id, subject_type, subject_id, event) "
                              "VALUES ('boss','menu_item','m1','price_changed')"))
        self.refused('DELETE FROM catalog_events', flag='on')

    def test_the_permission_ends_with_the_purge(self):
        self.add(NOW - days(900))
        self.add(NOW - days(900))
        self.assertEqual(self.purge(30), 2)
        self.add(NOW - days(900))
        self.refused('DELETE FROM auth_events')  # a later plain delete is refused again
        with self.engine.connect() as c:
            self.assertIn(c.execute(sa.text("SELECT current_setting('ke.purge_auth_events', true)")).scalar(), (None, ''))

    # --- it leaves a trace without personal data ---------------------------------------------------------
    def test_a_purge_is_logged_with_a_count_and_never_a_phone_number(self):
        self.add(NOW - days(60), phone=PHONE)
        self.add(NOW - days(61), phone=OTHER)
        with self.assertLogs('kigali_eats.audit', 'INFO') as logs:
            self.purge(30)
        lines = [r for r in logs.records if r.fields.get('kind') == 'retention']
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0].fields['event'], lines[0].fields['new']), ('purged', 2))
        self.assertEqual(lines[0].fields['old'], (NOW - days(30)).isoformat())
        self.assertFalse(any(PHONE in line or OTHER in line for line in logs.output))

    def test_a_purge_that_removed_nothing_is_not_logged(self):
        self.add(NOW)
        with self.assertNoLogs('kigali_eats.audit', 'INFO'):
            self.purge(30)

    def test_the_log_line_is_written_for_each_batch_that_committed_only(self):
        for n in range(3):
            self.add(NOW - days(60) - timedelta(minutes=n))
        with self.assertLogs('kigali_eats.audit', 'INFO') as logs:
            self.purge(30, batch=2)
        counts = [r.fields['new'] for r in logs.records if r.fields.get('kind') == 'retention']
        self.assertEqual(sum(counts), 3)

    # --- who runs it ---------------------------------------------------------------------------------------
    def background(self, every=0.05, purge_every=3600, window=30):
        return sweep.BackgroundSweep(self.engine, PaymentsConfig(payment_timeout_seconds=120), every, lambda: NOW,
                                     retention_cfg=RC(window), purge_every=purge_every)

    def wait_for(self, condition, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.02)
        return condition()

    def test_the_running_server_purges_at_once_and_then_only_once_an_interval(self):
        self.add(NOW - days(60), 'wrong_code')
        runner = self.background(purge_every=3600)
        runner.start()
        try:
            self.assertTrue(self.wait_for(lambda: self.events() == []))
            self.add(NOW - days(60), 'code_requested')  # old again, but the next purge is an hour away
            self.assertTrue(self.wait_for(lambda: runner.rounds >= 3))
            self.assertEqual(self.events(), ['code_requested'])
        finally:
            runner.stop()

    def test_with_a_short_interval_it_keeps_purging(self):
        runner = self.background(purge_every=0)
        runner.start()
        try:
            self.assertTrue(self.wait_for(lambda: runner.rounds >= 1))
            self.add(NOW - days(60))
            self.assertTrue(self.wait_for(lambda: self.events() == []))
        finally:
            runner.stop()

    def test_without_a_retention_setting_the_background_sweep_purges_nothing(self):
        self.add(NOW - days(900))
        plain = sweep.BackgroundSweep(self.engine, PaymentsConfig(payment_timeout_seconds=120), 0.05, lambda: NOW)
        with self.assertNoLogs('kigali_eats', 'ERROR'):  # nothing is attempted, so nothing fails quietly either
            plain.start()
            try:
                self.assertTrue(self.wait_for(lambda: plain.rounds >= 2))
            finally:
                plain.stop()
        self.assertEqual(len(self.events()), 1)

    def test_a_failing_purge_does_not_stop_the_payment_sweep(self):
        runner = self.background(purge_every=0)
        with mock.patch.object(sweep.retention, 'purge_auth_events', side_effect=RuntimeError('boom 0788500001')), \
                self.assertLogs('kigali_eats', 'ERROR') as logs:
            runner.start()
            try:
                self.assertTrue(self.wait_for(lambda: runner.rounds >= 3))
            finally:
                runner.stop()
        self.assertTrue(any('RuntimeError' in line for line in logs.output))
        self.assertFalse(any('0788500001' in line for line in logs.output))

    def test_the_sweep_command_purges_too_and_says_so(self):
        self.add(NOW - days(900))
        self.add(NOW - days(10))
        out = io.StringIO()
        code = sweep.main([], env={'KE_DATABASE_URL': self.url}, out=out, clock=lambda: NOW)
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('1 sign-in records past retention removed', out.getvalue())
        self.assertEqual(len(self.events()), 1)

    def test_the_sweep_command_fails_loudly_when_the_purge_fails(self):
        out = io.StringIO()
        with mock.patch.object(sweep.retention, 'purge_auth_events', side_effect=RuntimeError('boom 0788500001')), \
                self.assertLogs('kigali_eats', 'ERROR') as logs:
            code = sweep.main([], env={'KE_DATABASE_URL': self.url}, out=out, clock=lambda: NOW)
        self.assertEqual(code, 1)
        self.assertIn('retention failed', out.getvalue())
        self.assertTrue(any('RuntimeError' in line for line in logs.output))
        self.assertFalse(any('0788500001' in line for line in logs.output))  # the kind of error, never its text

    def test_the_server_built_from_the_environment_purges_while_it_runs(self):
        from app import main
        self.add(datetime.now(timezone.utc) - days(5000))
        env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_SWEEP_EVERY': '1'}
        with mock.patch.dict(os.environ, env):
            app = main.create()
        with TestClient(app):
            self.assertTrue(self.wait_for(lambda: self.events() == []))

    # --- the admin is told ----------------------------------------------------------------------------------
    def test_the_trail_screen_says_how_long_records_are_kept(self):
        svc = AuthService(AUTH, b'k' * 32, mock.Mock())
        for days_kept in (45, 180):
            app = create_app(self.engine, svc, lambda: NOW, retention_cfg=RC(days_kept))
            browser = TestClient(app, follow_redirects=False)
            browser.cookies.set('ke_session', svc.create_token('boss', NOW))
            page = browser.get('/app/admin/sign-ins').text
            with self.subTest(days_kept):
                self.assertIn(f'kept for {days_kept} days', page)


if __name__ == '__main__':
    unittest.main()
