"""run_supabase.py runs the app on the database in KE_DATABASE_URL (for example your Supabase project), on this
computer only. It must never reset or wipe that database, must stop before changing anything when something is
wrong, must make the admin account and demo data only when asked, and must never leave the demo admin account
(a fake phone number) in a database that real people may use.

The tests that need a database use a throwaway Postgres (see pg_testdb.py); without one they are skipped.
"""
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg_testdb  # noqa: E402
import run_supabase  # noqa: E402

ADMIN = '0788 123 456'
ADMIN_E164 = '+250788123456'
DEMO_ADMIN_PHONE = '+250788000001'


def stopped(fn, *args, **kwargs):
    """Run fn, expect the program to stop with a message; return that message."""
    with self_quiet(), unittest.TestCase().assertRaises(SystemExit) as exit_:
        fn(*args, **kwargs)
    return str(exit_.exception)


class self_quiet:
    def __enter__(self):
        self.a, self.b = redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())
        self.a.__enter__(), self.b.__enter__()

    def __exit__(self, *exc):
        self.b.__exit__(*exc), self.a.__exit__(*exc)
        return False


class DocsTests(unittest.TestCase):
    def test_the_secret_command_in_the_docs_makes_a_long_enough_secret(self):
        # `Get-Random -Count 48` over 16 values returns only 16 items, so that command made a 16-character secret
        text = (Path(__file__).resolve().parent.parent / 'docs' / 'supabase.md').read_text(encoding='utf-8')
        self.assertNotIn('Get-Random -Count', text)
        self.assertIn('RandomNumberGenerator', text)
        self.assertIn('[byte[]]::new(32)', text)  # 32 random bytes are 64 hex characters, above the 32 required


class SettingsTests(unittest.TestCase):
    def test_the_admin_number_is_turned_into_international_form(self):
        self.assertEqual(run_supabase.admin_phone(ADMIN), ADMIN_E164)
        self.assertEqual(run_supabase.admin_phone('+250788123456'), ADMIN_E164)

    def test_a_bad_admin_number_stops_with_a_message_that_does_not_repeat_it(self):
        message = stopped(run_supabase.admin_phone, '12345 secret')
        self.assertIn('Rwandan mobile number', message)
        self.assertNotIn('12345', message)

    def test_the_database_address_is_required_and_never_shown_in_the_message(self):
        self.assertIn('KE_DATABASE_URL', stopped(run_supabase.database_url, {}))
        self.assertIn('KE_DATABASE_URL', stopped(run_supabase.database_url, {'KE_DATABASE_URL': '  '}))
        self.assertEqual(run_supabase.database_url({'KE_DATABASE_URL': ' postgresql+psycopg://h/db '}),
                         'postgresql+psycopg://h/db')

    def test_a_given_secret_is_used_and_a_missing_one_is_made_up_and_reported(self):
        given = 'a' * 40
        self.assertEqual(run_supabase.auth_secret({'KE_AUTH_SECRET': given}), (given, False))
        made, generated = run_supabase.auth_secret({})
        self.assertTrue(generated)
        self.assertGreaterEqual(len(made), 40)
        self.assertNotEqual(made, run_supabase.auth_secret({})[0])  # a new one each time

    def test_a_secret_that_is_too_short_is_refused_without_showing_it(self):
        message = stopped(run_supabase.auth_secret, {'KE_AUTH_SECRET': 'short-one'})
        self.assertIn('KE_AUTH_SECRET', message)
        self.assertNotIn('short-one', message)

    def test_the_options_default_to_the_safe_choice(self):
        args = run_supabase.parse_args([])
        self.assertIsNone(args.admin)
        self.assertFalse(args.load_demo)
        self.assertFalse(args.simulated_payments)  # nobody can mark an order as paid unless it is asked for
        self.assertEqual(args.port, 8000)

    def test_it_runs_every_screen_unless_told_which_site_to_be(self):
        args = run_supabase.parse_args([])
        self.assertEqual(args.surface, 'all')
        self.assertFalse(args.no_sweep)

    def test_each_site_can_be_chosen_and_nothing_else(self):
        for site in ('customer', 'restaurant', 'courier', 'admin', 'all'):
            self.assertEqual(run_supabase.parse_args(['--surface', site]).surface, site)
        with self_quiet(), self.assertRaises(SystemExit):
            run_supabase.parse_args(['--surface', 'staff'])

    def test_it_listens_on_this_computer_only(self):
        self.assertEqual(run_supabase.HOST, '127.0.0.1')
        try:
            import uvicorn  # noqa: F401
        except ImportError:
            self.skipTest('uvicorn is not installed')
        with mock.patch('uvicorn.run') as run:
            run_supabase.serve(object(), 8123, 'info')
        self.assertEqual(run.call_args.kwargs['host'], '127.0.0.1')
        self.assertEqual(run.call_args.kwargs['port'], 8123)

    def test_a_visitor_cannot_choose_their_own_address_with_a_forwarded_header(self):
        """Run straight on this computer, with no proxy, the app must see the real connection. uvicorn would
        otherwise take the address from X-Forwarded-For (it trusts that header from 127.0.0.1), and then anyone could
        start a fresh per-address limit on code requests by sending a different header each time."""
        try:
            import socket
            import threading
            import time
            import uvicorn
            from fastapi import FastAPI, Request
            import httpx
        except ImportError:
            self.skipTest('uvicorn, fastapi or httpx is not installed')
        app = FastAPI()

        @app.get('/who')
        def who(request: Request):
            return {'host': request.client.host}

        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        with mock.patch('uvicorn.run') as run:
            run_supabase.serve(app, port, 'warning')
        server = uvicorn.Server(uvicorn.Config(app, **run.call_args.kwargs))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            self.assertTrue(server.started, 'the test server did not start')
            plain = httpx.get(f'http://127.0.0.1:{port}/who', timeout=10).json()['host']
            forged = httpx.get(f'http://127.0.0.1:{port}/who', timeout=10,
                               headers={'X-Forwarded-For': '203.0.113.9', 'Forwarded': 'for=203.0.113.9'}).json()['host']
        finally:
            server.should_exit = True
            thread.join(10)
        self.assertEqual(plain, '127.0.0.1')
        self.assertEqual(forged, '127.0.0.1')

    def test_serve_turns_the_forwarded_headers_off(self):
        try:
            import uvicorn  # noqa: F401
        except ImportError:
            self.skipTest('uvicorn is not installed')
        with mock.patch('uvicorn.run') as run:
            run_supabase.serve(object(), 8123, 'info')
        self.assertIs(run.call_args.kwargs['proxy_headers'], False)

    def test_a_taken_port_stops_it_before_anything_else(self):
        env = {'KE_DATABASE_URL': 'postgresql+psycopg://nobody@127.0.0.1:1/none'}  # would fail if it were used
        with mock.patch.object(run_supabase.run_demo, 'port_is_free', lambda port: False):
            self.assertIn('already in use', stopped(run_supabase.main, [], env))


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class DatabaseTests(unittest.TestCase):
    def setUp(self):
        import sqlalchemy as sa
        self.sa = sa
        self.url, drop = pg_testdb.create_migrated_database()
        self.addCleanup(drop)
        self.engine = sa.create_engine(self.url)
        self.addCleanup(self.engine.dispose)
        self.env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 48}
        self.served = []
        patches = [mock.patch.object(run_supabase, 'serve', lambda app, port, level: self.served.append((app, port))),
                   mock.patch.object(run_supabase.run_demo, 'port_is_free', lambda port: True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def scalar(self, sql, **params):
        with self.engine.connect() as c:
            return c.execute(self.sa.text(sql), params).scalar()

    def run_main(self, *argv, env=None):
        with self_quiet():
            run_supabase.main(list(argv), env or self.env)

    # --- the admin account -------------------------------------------------------------------------------------
    def test_the_first_run_creates_one_admin_on_the_given_number_and_nothing_else(self):
        self.run_main('--admin', ADMIN)
        self.assertEqual(self.scalar('select count(*) from users'), 1)
        self.assertEqual(self.scalar("select role from users where phone = :p", p=ADMIN_E164), 'admin')
        self.assertEqual(self.scalar('select count(*) from restaurants'), 0)
        self.assertEqual(len(self.served), 1)  # and the app was started

    def test_a_second_run_does_not_make_another_admin(self):
        self.run_main('--admin', ADMIN)
        self.run_main('--admin', ADMIN)
        self.assertEqual(self.scalar("select count(*) from users where role = 'admin'"), 1)

    def test_later_runs_need_no_admin_option_once_an_admin_exists(self):
        self.run_main('--admin', ADMIN)
        self.run_main()
        self.assertEqual(len(self.served), 2)

    def test_an_empty_database_without_an_admin_option_stops_and_changes_nothing(self):
        message = stopped(run_supabase.main, [], self.env)
        self.assertIn('--admin', message)
        self.assertEqual(self.scalar('select count(*) from users'), 0)
        self.assertEqual(self.served, [])

    def test_demo_data_without_an_admin_option_is_refused_and_adds_nothing(self):
        self.run_main('--admin', ADMIN)
        message = stopped(run_supabase.main, ['--load-demo'], self.env)
        self.assertIn('--admin', message)
        self.assertEqual(self.scalar('select count(*) from restaurants'), 0)

    def test_a_number_that_is_already_a_customer_is_not_quietly_promoted(self):
        with self.engine.begin() as c:
            c.execute(self.sa.text("insert into users (id, role, phone) values ('u-1', 'customer', :p)"),
                      {'p': ADMIN_E164})
        message = stopped(run_supabase.main, ['--admin', ADMIN], self.env)
        self.assertIn('customer', message)
        self.assertNotIn(ADMIN_E164, message)
        self.assertEqual(self.scalar("select role from users where phone = :p", p=ADMIN_E164), 'customer')
        self.assertEqual(self.served, [])

    # --- the database must already be built --------------------------------------------------------------------
    def test_a_database_without_the_tables_is_refused_and_pointed_to_the_migration_step(self):
        sa = self.sa
        server = sa.engine.make_url(pg_testdb.SERVER_URL)
        admin = sa.create_engine(server, isolation_level='AUTOCOMMIT')
        with admin.connect() as c:
            c.execute(sa.text('CREATE DATABASE ke_test_blank_run'))
        self.addCleanup(lambda: (admin.connect().execute(sa.text('DROP DATABASE IF EXISTS ke_test_blank_run WITH (FORCE)')),
                                 admin.dispose()))
        blank = server.set(database='ke_test_blank_run').render_as_string(hide_password=False)
        message = stopped(run_supabase.main, ['--admin', ADMIN], {**self.env, 'KE_DATABASE_URL': blank})
        self.assertIn('alembic upgrade head', message)
        self.assertEqual(self.served, [])

    def test_a_database_one_migration_behind_is_refused_and_left_alone(self):
        url, drop = pg_testdb.create_migrated_database('0020')
        self.addCleanup(drop)
        message = stopped(run_supabase.main, ['--admin', ADMIN], {**self.env, 'KE_DATABASE_URL': url})
        self.assertIn('alembic upgrade head', message)
        engine = self.sa.create_engine(url)
        with engine.connect() as c:
            self.assertEqual(c.execute(self.sa.text('select count(*) from users')).scalar(), 0)
        engine.dispose()

    def test_it_never_deletes_anything_that_is_already_there(self):
        self.run_main('--admin', ADMIN)
        with self.engine.begin() as c:
            c.execute(self.sa.text("insert into users (id, role, phone) values ('u-keep', 'customer', '+250788999999')"))
        self.run_main('--admin', ADMIN, '--load-demo')
        self.assertEqual(self.scalar("select count(*) from users where id = 'u-keep'"), 1)

    # --- demo data ---------------------------------------------------------------------------------------------
    def test_demo_data_is_loaded_when_asked_without_the_fake_demo_admin(self):
        self.run_main('--admin', ADMIN, '--load-demo')
        self.assertGreaterEqual(self.scalar('select count(*) from restaurants'), 2)
        self.assertGreaterEqual(self.scalar('select count(*) from menu_items'), 5)
        self.assertEqual(self.scalar("select count(*) from users where phone = :p", p=DEMO_ADMIN_PHONE), 0)
        self.assertEqual(self.scalar("select count(*) from users where role = 'admin'"), 1)
        self.assertEqual(self.scalar("select phone from users where role = 'admin'"), ADMIN_E164)

    def test_loading_the_demo_twice_adds_nothing_more(self):
        self.run_main('--admin', ADMIN, '--load-demo')
        before = [self.scalar(f'select count(*) from {t}') for t in ('users', 'restaurants', 'menu_items', 'orders')]
        self.run_main('--admin', ADMIN, '--load-demo')
        after = [self.scalar(f'select count(*) from {t}') for t in ('users', 'restaurants', 'menu_items', 'orders')]
        self.assertEqual(before, after)

    def test_demo_data_is_not_loaded_unless_asked(self):
        self.run_main('--admin', ADMIN)
        self.assertEqual(self.scalar('select count(*) from restaurants'), 0)

    # --- payments ----------------------------------------------------------------------------------------------
    def routes(self):
        return {getattr(r, 'path', None) for r in self.served[-1][0].routes}

    def test_nobody_can_mark_an_order_as_paid_by_default(self):
        self.run_main('--admin', ADMIN)
        self.assertNotIn('/payments/simulated/{payment_id}/outcome', self.routes())

    def test_the_simulated_payment_routes_exist_only_when_asked_for(self):
        self.run_main('--admin', ADMIN, '--simulated-payments')
        self.assertIn('/payments/simulated/{payment_id}/outcome', self.routes())

    # --- the sign-in codes -------------------------------------------------------------------------------------
    def test_sign_in_codes_are_printed_in_the_terminal_when_no_sms_provider_is_set(self):
        self.run_main('--admin', ADMIN)
        app = self.served[-1][0]
        out = io.StringIO()
        with redirect_stdout(out):
            app.state.auth.sender.send(ADMIN_E164, '123456')
        self.assertIn('123456', out.getvalue())

    def test_the_terminal_says_whether_the_admin_was_made_or_already_there(self):
        first, second = io.StringIO(), io.StringIO()
        with redirect_stdout(first), redirect_stderr(io.StringIO()):
            run_supabase.main(['--admin', ADMIN], self.env)
        with redirect_stdout(second), redirect_stderr(io.StringIO()):
            run_supabase.main(['--admin', ADMIN], self.env)
        self.assertIn('Admin account: created.', first.getvalue())
        self.assertIn('Admin account: exists.', second.getvalue())

    def test_when_an_sms_provider_is_set_the_real_sender_is_used_and_codes_are_not_printed(self):
        from app import sms
        env = {**self.env, 'KE_SMS_PROVIDER': 'africastalking', 'KE_AT_USERNAME': 'sandbox',
               'KE_AT_API_KEY': 'atsk_' + 'a' * 60, 'KE_AT_SANDBOX': 'on'}
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_supabase.main(['--admin', ADMIN], env)
        self.assertIsInstance(self.served[-1][0].state.auth.sender, sms.AfricasTalkingSender)
        self.assertIn('Africa', out.getvalue())
        self.assertNotIn('atsk_', out.getvalue())

    # --- one site per audience ---------------------------------------------------------------------------------
    def test_the_chosen_site_is_the_one_that_runs(self):
        for site in ('customer', 'restaurant', 'courier', 'admin'):
            with self.subTest(site=site):
                self.run_main('--admin', ADMIN, '--surface', site)
                app = self.served[-1][0]
                self.assertEqual((app.state.surface, app.state.session_cookie), (site, f'ke_session_{site}'))

    def test_the_other_sites_addresses_and_the_road_router_come_from_the_environment(self):
        env = {**self.env, 'KE_COURIER_SITE_URL': 'http://127.0.0.1:8012',
               'KE_RESTAURANT_SITE_URL': 'http://127.0.0.1:8011', 'KE_ROUTING_URL': 'http://127.0.0.1:5000'}
        self.run_main('--admin', ADMIN, '--surface', 'customer', env=env)
        state = self.served[-1][0].state
        self.assertEqual((state.courier_site_url, state.restaurant_site_url),
                         ('http://127.0.0.1:8012', 'http://127.0.0.1:8011'))
        self.assertEqual(state.road_router.base_url, 'http://127.0.0.1:5000')
        self.run_main('--surface', 'customer')
        self.assertIsNone(self.served[-1][0].state.road_router)

    def test_a_bad_road_router_address_stops_it_with_a_plain_message(self):
        message = stopped(run_supabase.main, ['--admin', ADMIN], {**self.env, 'KE_ROUTING_URL': 'osrm'})
        self.assertIn('KE_ROUTING_URL', message)

    def test_with_no_choice_every_screen_runs_as_before(self):
        self.run_main('--admin', ADMIN)
        self.assertEqual(self.served[-1][0].state.surface, 'all')

    def test_the_payment_sweep_runs_unless_switched_off_for_this_site(self):
        self.run_main('--admin', ADMIN)
        self.assertIsNotNone(self.served[-1][0].state.sweep)
        self.run_main('--surface', 'customer', '--no-sweep')
        self.assertIsNone(self.served[-1][0].state.sweep)

    def test_only_the_customer_and_all_banners_talk_about_payments(self):
        for site, talks in (('all', True), ('customer', True), ('restaurant', False), ('courier', False), ('admin', False)):
            with self.subTest(site=site):
                out = io.StringIO()
                with redirect_stdout(out), redirect_stderr(io.StringIO()):
                    run_supabase.main(['--admin', ADMIN, '--surface', site], self.env)
                self.assertEqual('Payments' in out.getvalue(), talks)

    def test_the_banner_names_the_site(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_supabase.main(['--admin', ADMIN, '--surface', 'courier', '--port', '8012'], self.env)
        self.assertIn('courier site', out.getvalue())
        self.assertIn('http://127.0.0.1:8012/app/sign-in', out.getvalue())

    def test_a_start_that_fails_part_way_keeps_nothing_it_had_begun(self):
        def fails(conn, now, phone):
            raise SystemExit('the demo could not be loaded')
        with mock.patch.object(run_supabase, 'load_demo', fails):
            self.assertIn('could not be loaded', stopped(run_supabase.main, ['--admin', ADMIN, '--load-demo'], self.env))
        self.assertEqual(self.scalar('select count(*) from users'), 0)  # the admin made a moment earlier is rolled back
        self.assertEqual(self.served, [])

    def test_the_banner_says_what_it_did_without_showing_secrets(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_supabase.main(['--admin', ADMIN, '--load-demo'], self.env)
        text = out.getvalue()
        self.assertIn('http://127.0.0.1:8000', text)
        self.assertNotIn('k' * 48, text)
        self.assertNotIn(self.url, text)
        self.assertNotIn('postgresql', text)


if __name__ == '__main__':
    unittest.main()
