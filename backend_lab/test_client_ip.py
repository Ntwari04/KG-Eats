"""The sign-in trail records the network address each attempt came from.

The address is taken from the direct connection. Behind reverse proxies the number of proxies is configured
(KE_FORWARDED_HOPS) and the address is read from that position counted from the RIGHT of X-Forwarded-For, which the
visitor cannot forge; with no proxies the header is ignored. An address that cannot be read is stored as nothing, and
never stops a sign-in. It lives in auth_events beside the phone number (so it is removed with it by the retention
purge), is shown only to admins and is never written to the log.

The reading rules need no database; the rest needs Postgres (see pg_testdb.py).
"""
import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import client_ip  # noqa: E402  (no database needed)

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from fastapi.testclient import TestClient
    from app import audit, auth_trail
    from app.api import create_app
    from app.auth import AuthConfig, AuthService

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
ALICE = '+250788500001'


class ReadingTests(unittest.TestCase):
    def test_with_no_proxies_the_direct_connection_is_the_address_and_the_header_is_ignored(self):
        self.assertEqual(client_ip.from_request('203.0.113.7', '198.51.100.1', 0), '203.0.113.7')
        self.assertEqual(client_ip.from_request('203.0.113.7', None, 0), '203.0.113.7')

    def test_behind_one_proxy_it_is_the_last_entry_so_a_forged_first_entry_changes_nothing(self):
        self.assertEqual(client_ip.from_request('10.0.0.2', '198.51.100.9', 1), '198.51.100.9')
        self.assertEqual(client_ip.from_request('10.0.0.2', '6.6.6.6, 198.51.100.9', 1), '198.51.100.9')

    def test_behind_two_proxies_it_is_the_second_from_the_right(self):
        self.assertEqual(client_ip.from_request('10.0.0.2', '6.6.6.6, 198.51.100.9, 10.0.0.1', 2), '198.51.100.9')

    def test_a_header_with_too_few_entries_is_not_trusted(self):
        self.assertIsNone(client_ip.from_request('10.0.0.2', '198.51.100.9', 2))
        self.assertIsNone(client_ip.from_request('10.0.0.2', None, 1))
        self.assertIsNone(client_ip.from_request('10.0.0.2', '', 1))

    def test_anything_that_is_not_an_address_is_nothing(self):
        for peer in (None, '', 'testclient', 'not an ip', '203.0.113.256', '203.0.113.7:80', '1.2.3.4%eth0'):
            with self.subTest(peer):
                self.assertIsNone(client_ip.from_request(peer, None, 0))
        for header in ('garbage', '198.51.100.9, nonsense', '<script>', '198.51.100.9;DROP', 'a' * 5000):
            with self.subTest(header[:20]):
                self.assertIsNone(client_ip.from_request('10.0.0.2', header, 1))

    def test_an_oversized_header_is_not_trusted_even_if_its_last_entry_is_an_address(self):
        long = '1.1.1.1, ' * 300 + '198.51.100.9'
        self.assertGreater(len(long), 2048)
        self.assertIsNone(client_ip.from_request('10.0.0.2', long, 1))
        self.assertEqual(client_ip.from_request('10.0.0.2', '1.1.1.1, ' * 10 + '198.51.100.9', 1), '198.51.100.9')

    def test_an_address_with_an_interface_scope_is_refused(self):
        self.assertIsNone(client_ip.from_request('fe80::1%eth0', None, 0))
        self.assertIsNone(client_ip.from_request('10.0.0.2', 'fe80::1%eth0', 1))
        self.assertEqual(client_ip.from_request('fe80::1', None, 0), 'fe80::1')

    def test_spacing_and_case_are_tidied_and_ipv6_is_written_one_way(self):
        self.assertEqual(client_ip.from_request('10.0.0.2', '  198.51.100.9  ', 1), '198.51.100.9')
        self.assertEqual(client_ip.from_request('2001:DB8:0:0:0:0:0:1', None, 0), '2001:db8::1')
        self.assertEqual(client_ip.from_request('10.0.0.2', '2001:db8::2', 1), '2001:db8::2')

    def test_the_setting_is_a_small_whole_number_and_defaults_to_none(self):
        self.assertEqual(client_ip.hops_from_env({}), 0)
        self.assertEqual(client_ip.hops_from_env({'KE_FORWARDED_HOPS': '2'}), 2)
        self.assertEqual(client_ip.hops_from_env({'KE_FORWARDED_HOPS': '0'}), 0)
        for bad in ('', '-1', '11', '1.5', 'one', ' 1', '01', '+1', '١'):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, 'KE_FORWARDED_HOPS'):
                client_ip.hops_from_env({'KE_FORWARDED_HOPS': bad})

    def test_the_current_address_is_nothing_outside_a_request(self):
        self.assertIsNone(client_ip.current.get())


class Sender:
    def __init__(self):
        self.sent = []

    def send(self, phone, code):
        self.sent.append((phone, code))

    def last(self, phone):
        return [c for p, c in self.sent if p == phone][-1]


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class RecordedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=10)
        audit.install(cls.engine)
        cls.sender = Sender()
        cfg = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=3, lockout_seconds=900,
                         max_code_requests_per_hour=50, session_ttl_seconds=604_800)
        cls.svc = AuthService(cfg, b'k' * 32, cls.sender)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('boss','admin','+250788500090'),"
                              "('cust','customer','+250788500001')"))
        cls.app = create_app(cls.engine, cls.svc, lambda: NOW)
        cls.proxied = create_app(cls.engine, cls.svc, lambda: NOW, forwarded_hops=1)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text('DELETE FROM auth_events'))
            c.execute(sa.text('DELETE FROM auth_codes'))

    # --- helpers ----------------------------------------------------------------------------------------
    def client(self, ip, app=None, headers=None):
        return TestClient(app or self.app, follow_redirects=False, client=(ip, 41000), headers=headers or {})

    def ips(self):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT event, host(ip) FROM auth_events ORDER BY id')).all()

    def sign_in(self, http, phone=ALICE):
        self.assertEqual(http.post('/auth/request-code', json={'phone': phone}).status_code, 202)
        r = http.post('/auth/verify', json={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['token']

    # --- capture ---------------------------------------------------------------------------------------
    def test_every_step_of_a_sign_in_records_where_it_came_from(self):
        self.sign_in(self.client('203.0.113.7'))
        self.assertEqual(self.ips(), [('code_requested', '203.0.113.7'), ('signed_in', '203.0.113.7')])

    def test_a_wrong_code_and_a_sign_out_are_recorded_too(self):
        http = self.client('203.0.113.8')
        http.post('/auth/request-code', json={'phone': ALICE})
        wrong = '000000' if self.sender.last(ALICE) != '000000' else '111111'
        self.assertEqual(http.post('/auth/verify', json={'phone': ALICE, 'code': wrong}).status_code, 401)
        token = self.sign_in(http)
        http.post('/auth/sign-out', headers={'Authorization': f'Bearer {token}'})
        got = dict(self.ips())
        self.assertEqual(got['wrong_code'], '203.0.113.8')
        self.assertEqual(got['signed_out'], '203.0.113.8')

    def test_the_browser_screens_record_it_as_well(self):
        web = self.client('203.0.113.9')
        web.post('/app/sign-in', data={'phone': ALICE})
        self.assertIn(('code_requested', '203.0.113.9'), self.ips())

    def test_ipv6_is_recorded(self):
        self.sign_in(self.client('2001:db8::7'))
        self.assertEqual(self.ips()[0][1], '2001:db8::7')

    def test_each_request_has_its_own_address_and_none_leaks_to_work_outside_a_request(self):
        self.sign_in(self.client('203.0.113.10'))
        self.sign_in(self.client('203.0.113.11'))
        self.assertEqual([ip for _e, ip in self.ips()], ['203.0.113.10', '203.0.113.10', '203.0.113.11', '203.0.113.11'])
        with self.engine.begin() as c:
            self.svc.request_code(c, ALICE, NOW)  # a direct call, as the sweep or a script would make
        self.assertIsNone(self.ips()[-1][1])
        self.assertIsNone(client_ip.current.get())

    def test_forged_headers_are_ignored_without_a_proxy(self):
        self.sign_in(self.client('203.0.113.12', headers={'X-Forwarded-For': '6.6.6.6'}))
        self.assertEqual({ip for _e, ip in self.ips()}, {'203.0.113.12'})

    def test_behind_a_proxy_the_address_the_proxy_saw_is_recorded_not_a_forged_one(self):
        http = self.client('10.0.0.2', app=self.proxied, headers={'X-Forwarded-For': '6.6.6.6, 198.51.100.20'})
        self.sign_in(http)
        self.assertEqual({ip for _e, ip in self.ips()}, {'198.51.100.20'})

    def test_an_unreadable_address_is_stored_as_nothing_and_the_sign_in_still_works(self):
        self.sign_in(self.client('testclient'))  # not an address at all
        self.assertEqual({ip for _e, ip in self.ips()}, {None})
        self.sign_in(self.client('10.0.0.2', app=self.proxied, headers={'X-Forwarded-For': 'nonsense'}))
        self.assertEqual(self.ips()[-1][1], None)

    def test_the_database_refuses_a_value_that_is_not_an_address(self):
        with self.assertRaises(sa.exc.DBAPIError), self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO auth_events (phone, event, created_at, ip) "
                              "VALUES ('+250788500001', 'code_requested', now(), 'abc')"))

    def test_the_address_is_never_written_to_the_log(self):
        with self.assertLogs('kigali_eats', 'INFO') as logs:
            self.sign_in(self.client('203.0.113.13'))
        self.assertTrue(logs.output)
        self.assertFalse(any('203.0.113.13' in line for line in logs.output))

    def test_the_server_reads_the_proxy_count_from_its_environment(self):
        from app import main
        base = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_SWEEP_EVERY': 'off'}
        with mock.patch.dict(os.environ, {**base, 'KE_FORWARDED_HOPS': '1'}):
            app = main.create()
        self.client('10.0.0.2', app=app, headers={'X-Forwarded-For': '6.6.6.6, 198.51.100.30'}).post(
            '/auth/request-code', json={'phone': ALICE})  # this app has its own code sender: only the request matters
        self.assertEqual(self.ips(), [('code_requested', '198.51.100.30')])
        with mock.patch.dict(os.environ, base):  # not set: no proxies, the header means nothing
            app = main.create()
        self.client('203.0.113.18', app=app, headers={'X-Forwarded-For': '6.6.6.6'}).post(
            '/auth/request-code', json={'phone': ALICE})
        self.assertEqual(self.ips()[-1], ('code_requested', '203.0.113.18'))

    def test_a_bad_proxy_count_stops_the_server_from_starting(self):
        from app import main
        env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_FORWARDED_HOPS': 'two'}
        with mock.patch.dict(os.environ, env), self.assertRaisesRegex(RuntimeError, 'KE_FORWARDED_HOPS'):
            main.create()

    # --- reading ---------------------------------------------------------------------------------------
    def list(self):
        with self.engine.begin() as c:
            return auth_trail.list_auth_events(c, 'boss')['events']

    def test_the_trail_returns_the_address_or_nothing(self):
        self.sign_in(self.client('203.0.113.14'))
        with self.engine.begin() as c:
            self.svc.request_code(c, ALICE, NOW)
        got = [e['ip'] for e in self.list()]
        self.assertEqual(got, [None, '203.0.113.14', '203.0.113.14'])

    def test_the_api_shows_it_to_admins_only(self):
        self.sign_in(self.client('203.0.113.15'))
        http = self.client('203.0.113.99')
        admin = {'Authorization': f"Bearer {self.svc.create_token('boss', NOW)}"}
        body = http.get('/admin/auth-events', headers=admin).json()
        self.assertEqual(body['events'][0]['ip'], '203.0.113.15')
        other = {'Authorization': f"Bearer {self.svc.create_token('cust', NOW)}"}
        self.assertEqual(http.get('/admin/auth-events', headers=other).status_code, 403)

    def test_the_screen_has_a_from_column_and_says_what_it_holds(self):
        self.sign_in(self.client('203.0.113.16'))
        b = self.client('203.0.113.99')
        b.cookies.set('ke_session', self.svc.create_token('boss', NOW))
        page = b.get('/app/admin/sign-ins').text
        self.assertIn('<th>From</th>', page)
        self.assertIn('203.0.113.16', page)
        self.assertIn('network address', page)

    def test_an_attempt_with_no_address_shows_a_dash_not_the_word_none(self):
        with self.engine.begin() as c:
            self.svc.request_code(c, ALICE, NOW)
        b = self.client('203.0.113.99')
        b.cookies.set('ke_session', self.svc.create_token('boss', NOW))
        page = b.get('/app/admin/sign-ins').text
        self.assertNotIn('None', page)

    # --- filtering by address ---------------------------------------------------------------------------
    def seed(self):
        """Four attempts: two from 203.0.113.1 (Alice, then Bob), one from 203.0.113.10, one from an IPv6 address."""
        rows = [(ALICE, 'code_requested', '203.0.113.1'), ('+250788500002', 'code_requested', '203.0.113.1'),
                (ALICE, 'signed_in', '203.0.113.10'), (ALICE, 'wrong_code', '2001:db8::7')]
        with self.engine.begin() as c:
            for i, (phone, event, ip) in enumerate(rows):
                c.execute(sa.text('INSERT INTO auth_events (phone, event, created_at, ip) '
                                  'VALUES (:p, :e, :t, CAST(:ip AS inet))'),
                          {'p': phone, 'e': event, 't': NOW - timedelta(seconds=100 - i), 'ip': ip})

    def by_ip(self, **kw):
        with self.engine.begin() as c:
            return [(e['phone'], e['event']) for e in auth_trail.list_auth_events(c, 'boss', **kw)['events']]

    def test_the_trail_can_be_filtered_by_address_exactly(self):
        self.seed()
        self.assertEqual(self.by_ip(ip='203.0.113.1'), [('+250788500002', 'code_requested'), (ALICE, 'code_requested')])
        self.assertEqual(self.by_ip(ip='203.0.113.10'), [(ALICE, 'signed_in')])  # .1 does not match .10
        self.assertEqual(self.by_ip(ip='203.0.113.99'), [])

    def test_an_ipv6_address_matches_however_it_is_written(self):
        self.seed()
        for spelling in ('2001:db8::7', '2001:DB8:0:0:0:0:0:7', ' 2001:db8:0::7 '):
            with self.subTest(spelling):
                self.assertEqual(self.by_ip(ip=spelling), [(ALICE, 'wrong_code')])

    def test_the_address_filter_combines_with_the_others_and_with_paging(self):
        self.seed()
        self.assertEqual(self.by_ip(ip='203.0.113.1', phone='0788500001'), [(ALICE, 'code_requested')])
        self.assertEqual(self.by_ip(ip='203.0.113.1', event='signed_in'), [])
        with self.engine.begin() as c:
            first = auth_trail.list_auth_events(c, 'boss', ip='203.0.113.1', limit=1)
            second = auth_trail.list_auth_events(c, 'boss', ip='203.0.113.1', limit=1, before_id=first['next_before_id'])
        self.assertEqual(len(first['events']) + len(second['events']), 2)
        self.assertIsNone(second['next_before_id'])

    def test_attempts_with_no_address_never_match(self):
        with self.engine.begin() as c:
            self.svc.request_code(c, ALICE, NOW)
        self.assertEqual(self.by_ip(ip='203.0.113.1'), [])

    def test_a_filter_that_is_not_an_address_is_refused(self):
        for bad in ('nonsense', '203.0.113.7/32', '203.0.113.0/24', '1.2.3.4%x', '', '   ', '203.0.113', 'fe80::1%eth0'):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, 'network address'):
                self.by_ip(ip=bad)

    def test_the_api_filters_and_refuses_like_the_service(self):
        self.seed()
        http = self.client('203.0.113.99')
        admin = {'Authorization': f"Bearer {self.svc.create_token('boss', NOW)}"}
        got = http.get('/admin/auth-events?ip=203.0.113.10', headers=admin).json()
        self.assertEqual([e['ip'] for e in got['events']], ['203.0.113.10'])
        self.assertEqual(http.get('/admin/auth-events?ip=nonsense', headers=admin).status_code, 400)

    def test_the_screen_has_an_address_box_that_keeps_its_value_and_filters(self):
        self.seed()
        b = self.client('203.0.113.99')
        b.cookies.set('ke_session', self.svc.create_token('boss', NOW))
        page = b.get('/app/admin/sign-ins?ip=203.0.113.10').text
        self.assertIn('name="ip"', page)
        self.assertIn('value="203.0.113.10"', page)
        self.assertIn('<td>Signed in</td>', page)
        self.assertNotIn('<td>Wrong code</td>', page)
        self.assertIn('No sign-in activity', b.get('/app/admin/sign-ins?ip=203.0.113.99').text)
        bad = b.get('/app/admin/sign-ins?ip=nonsense')
        self.assertEqual(bad.status_code, 400)
        self.assertIn('role="alert"', bad.text)
        self.assertEqual(b.get('/app/admin/sign-ins?ip=').status_code, 200)  # an empty box means no filter

    def test_the_older_link_keeps_the_address_filter(self):
        with self.engine.begin() as c:
            for i in range(51):
                c.execute(sa.text("INSERT INTO auth_events (phone, event, created_at, ip) VALUES (:p, 'code_requested', "
                                  ":t, CAST('203.0.113.5' AS inet))"), {'p': ALICE, 't': NOW - timedelta(seconds=1000 - i)})
        b = self.client('203.0.113.99')
        b.cookies.set('ke_session', self.svc.create_token('boss', NOW))
        first = b.get('/app/admin/sign-ins?ip=203.0.113.5').text
        link = re.search(r'href="(/app/admin/sign-ins\?[^"]*)"[^>]*>Older', first).group(1).replace('&amp;', '&')
        self.assertIn('ip=203.0.113.5', link)

    def test_there_is_an_index_so_the_filter_stays_fast_as_the_trail_grows(self):
        with self.engine.connect() as c:
            defs = dict(c.execute(sa.text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'auth_events'")).all())
        self.assertIn('(ip, id)', defs.get('ix_auth_events_ip', ''))

    def test_the_address_box_has_a_label_a_screen_reader_can_use(self):
        b = self.client('203.0.113.99')
        b.cookies.set('ke_session', self.svc.create_token('boss', NOW))
        page = b.get('/app/admin/sign-ins').text
        self.assertRegex(page, r'<label class="caption" for="ip">Network address</label>\s*<input id="ip" name="ip"')

    def test_the_retention_purge_removes_the_address_with_its_row(self):
        self.sign_in(self.client('203.0.113.17'))
        from app import retention
        cfg = retention.RetentionConfig(1, 30, 7)
        retention.purge_auth_events(self.engine, NOW + timedelta(days=2), cfg)
        self.assertEqual(self.ips(), [])


if __name__ == '__main__':
    unittest.main()
