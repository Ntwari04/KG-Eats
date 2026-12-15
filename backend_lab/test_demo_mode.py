"""KE_SIMULATED_PAYMENTS: the opt-in that lets a started server run in demo mode.

Demo mode adds routes that mark a payment as paid without any money moving (the "Demo: approve the payment"
button and an admin-only outcome route). It must never be on by accident: off unless asked for, a typo stops the
server from starting instead of guessing, and switching it on is logged as a warning at start-up.

Needs the app's libraries (installed with Postgres support); the start-up tests also need Postgres (see pg_testdb.py).
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if pg_testdb.AVAILABLE:
    from app import demo_mode, main

OUTCOME_ROUTE = '/payments/simulated/{payment_id}/outcome'
APPROVE_ROUTE = '/app/orders/{order_id}/demo-approve'


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class SettingTests(unittest.TestCase):
    def test_it_is_off_unless_asked_for(self):
        for env in ({}, {'KE_SIMULATED_PAYMENTS': ''}, {'KE_SIMULATED_PAYMENTS': '  '}):
            with self.subTest(env):
                self.assertIs(demo_mode.enabled_from_env(env), False)

    def test_the_off_words_keep_it_off(self):
        for value in ('0', 'off', 'OFF', 'false', 'False', 'no', ' no '):
            with self.subTest(value):
                self.assertIs(demo_mode.enabled_from_env({'KE_SIMULATED_PAYMENTS': value}), False)

    def test_the_on_words_turn_it_on(self):
        for value in ('1', 'on', 'ON', 'true', 'True', 'yes', ' yes '):
            with self.subTest(value):
                self.assertIs(demo_mode.enabled_from_env({'KE_SIMULATED_PAYMENTS': value}), True)

    def test_anything_else_is_an_error_that_names_the_setting(self):
        for value in ('maybe', '2', 'enabled', 'tru', 'y'):
            with self.subTest(value), self.assertRaisesRegex(ValueError, 'KE_SIMULATED_PAYMENTS'):
                demo_mode.enabled_from_env({'KE_SIMULATED_PAYMENTS': value})

    def test_the_error_does_not_echo_the_value_back(self):
        with self.assertRaises(ValueError) as ctx:
            demo_mode.enabled_from_env({'KE_SIMULATED_PAYMENTS': 'sekret-typo'})
        self.assertNotIn('sekret-typo', str(ctx.exception))


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class StartUpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()

    @classmethod
    def tearDownClass(cls):
        cls.drop()

    def create(self, **extra):
        env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_SWEEP_EVERY': '0', **extra}
        with mock.patch.dict(os.environ, env):
            if 'KE_SIMULATED_PAYMENTS' not in extra:
                os.environ.pop('KE_SIMULATED_PAYMENTS', None)  # restored when the with block ends
            return main.create()

    @staticmethod
    def paths(app):
        return {getattr(r, 'path', None) for r in app.routes}

    def test_a_server_started_normally_has_no_demo_routes(self):
        paths = self.paths(self.create())
        self.assertNotIn(OUTCOME_ROUTE, paths)
        self.assertNotIn(APPROVE_ROUTE, paths)

    def test_switching_it_on_adds_both_demo_routes(self):
        paths = self.paths(self.create(KE_SIMULATED_PAYMENTS='1'))
        self.assertIn(OUTCOME_ROUTE, paths)
        self.assertIn(APPROVE_ROUTE, paths)

    def test_the_off_words_start_a_normal_server(self):
        paths = self.paths(self.create(KE_SIMULATED_PAYMENTS='off'))
        self.assertNotIn(APPROVE_ROUTE, paths)

    def test_switching_it_on_is_logged_as_a_warning(self):
        with self.assertLogs('kigali_eats', 'WARNING') as logs:
            self.create(KE_SIMULATED_PAYMENTS='1')
        self.assertTrue(any('SIMULATED PAYMENTS' in line and 'no real money' in line for line in logs.output))

    def test_a_normal_start_does_not_log_that_warning(self):
        with self.assertLogs('kigali_eats', 'WARNING') as logs:
            self.create()  # the scanner-off warning guarantees something is logged
        self.assertFalse(any('SIMULATED PAYMENTS' in line for line in logs.output))

    def test_a_typo_stops_the_server_from_starting(self):
        with self.assertRaisesRegex(RuntimeError, 'KE_SIMULATED_PAYMENTS'):
            self.create(KE_SIMULATED_PAYMENTS='maybe')

    def test_the_demo_button_really_appears_on_a_started_server(self):
        from fastapi.testclient import TestClient
        app = self.create(KE_SIMULATED_PAYMENTS='1')
        with TestClient(app) as client:
            # the route exists, so a visitor who is not signed in is sent to sign in instead of getting a 404
            self.assertNotEqual(client.post('/app/orders/x/demo-approve', follow_redirects=False).status_code, 404)
        normal = self.create()
        with TestClient(normal) as client:
            self.assertEqual(client.post('/app/orders/x/demo-approve', follow_redirects=False).status_code, 404)


if __name__ == '__main__':
    unittest.main()
