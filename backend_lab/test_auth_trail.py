"""Reading the sign-in trail: an admin-only list of auth_events (GET /admin/auth-events, /app/admin/sign-ins).

Newest first, filtered by phone number and/or event, paged with a cursor. Shows who tried to sign in and what
happened; never a code, a code hash or a token (those are not in the table at all).

Needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
"""
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from fastapi.testclient import TestClient
    from app import audit, auth_trail
    from app.api import create_app
    from app.auth import AuthConfig, AuthService
    from app.web import format as fmt

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
CFG = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=3, lockout_seconds=900,
                 max_code_requests_per_hour=5, session_ttl_seconds=604_800) if pg_testdb.AVAILABLE else None
ALICE, BOB = '+250788400001', '+250788400002'


def secs(n):
    return timedelta(seconds=n)


class Sender:
    def __init__(self):
        self.sent = []

    def send(self, phone, code):
        self.sent.append((phone, code))

    def last(self, phone):
        return [c for p, c in self.sent if p == phone][-1]


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class TrailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=10)
        audit.install(cls.engine)
        cls.sender = Sender()
        cls.svc = AuthService(CFG, b'k' * 32, cls.sender)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('boss','admin','+250788400090'),"
                              "('cust','customer','+250788400091'),('cour','courier','+250788400092'),"
                              "('shop','restaurant','+250788400093')"))
        cls.app = create_app(cls.engine, cls.svc, lambda: NOW)
        cls.http = TestClient(cls.app, follow_redirects=False)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):  # every test starts from an empty trail (it only grows, so the guard trigger is bypassed)
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text('DELETE FROM auth_events'))
            c.execute(sa.text('DELETE FROM auth_codes'))

    # --- helpers --------------------------------------------------------------------------------------
    def request(self, phone, now):
        with self.engine.begin() as c:
            self.svc.request_code(c, phone, now)

    def verify(self, phone, code, now):
        with self.engine.begin() as c:
            return self.svc.verify_code(c, phone, code, now)

    def story(self):
        """Alice requests, gets one wrong, then signs in. Bob requests and never finishes. Oldest first."""
        self.request(ALICE, NOW - secs(500))
        self.request(BOB, NOW - secs(400))
        self.verify(ALICE, '000000' if self.sender.last(ALICE) != '000000' else '111111', NOW - secs(450))
        self.verify(ALICE, self.sender.last(ALICE), NOW - secs(420))

    def list(self, who='boss', **kw):
        with self.engine.begin() as c:
            return auth_trail.list_auth_events(c, who, **kw)

    def admin_token(self):
        return self.svc.create_token('boss', NOW)

    def get(self, path, who='boss'):
        return self.http.get(path, headers={'Authorization': f'Bearer {self.svc.create_token(who, NOW)}'})

    def browser(self, who='boss'):
        b = TestClient(self.app, follow_redirects=False)
        b.cookies.set('ke_session', self.svc.create_token(who, NOW))
        return b

    # --- the service ----------------------------------------------------------------------------------
    def test_an_empty_trail(self):
        self.assertEqual(self.list(), {'events': [], 'next_before_id': None})

    def test_events_come_newest_first_with_who_what_and_when(self):
        self.story()
        events = self.list()['events']
        self.assertEqual([(e['phone'], e['event']) for e in events],
                         [(ALICE, 'signed_in'), (ALICE, 'wrong_code'), (BOB, 'code_requested'),
                          (ALICE, 'code_requested')])
        self.assertEqual(set(events[0]), {'id', 'phone', 'user_id', 'event', 'created_at', 'ip'})
        self.assertEqual(events[0]['created_at'], NOW - secs(420))
        self.assertTrue(events[0]['user_id'].startswith('u-'))
        self.assertIsNone(events[1]['user_id'])

    def test_filter_by_phone_in_any_accepted_format(self):
        self.story()
        for spelled in (ALICE, '0788400001', '788400001', '+250 788 400 001'):
            with self.subTest(spelled):
                self.assertEqual({e['phone'] for e in self.list(phone=spelled)['events']}, {ALICE})
        self.assertEqual(self.list(phone='0788400099'), {'events': [], 'next_before_id': None})

    def test_filter_by_event_and_both_together(self):
        self.story()
        self.assertEqual([e['phone'] for e in self.list(event='code_requested')['events']], [BOB, ALICE])
        self.assertEqual([e['event'] for e in self.list(event='wrong_code', phone=ALICE)['events']], ['wrong_code'])
        self.assertEqual(self.list(event='wrong_code', phone=BOB)['events'], [])

    def test_bad_filters_are_refused(self):
        for kw in ({'phone': 'nonsense'}, {'event': 'password_reset'}, {'limit': 0}, {'limit': 501}, {'limit': True},
                   {'limit': 1.5}, {'before_id': -1}, {'before_id': 'x'}):
            with self.subTest(kw), self.assertRaises(ValueError):
                self.list(**kw)

    def test_pages_do_not_overlap_and_end_cleanly(self):
        for i in range(5):
            self.request(ALICE, NOW - secs(1000 - i))
        seen, cursor, pages = [], None, 0
        while True:
            page = self.list(limit=2, before_id=cursor)
            seen += [e['id'] for e in page['events']]
            pages += 1
            cursor = page['next_before_id']
            if cursor is None:
                break
        self.assertEqual((pages, len(seen), len(set(seen))), (3, 5, 5))
        self.assertEqual(seen, sorted(seen, reverse=True))
        exact = self.list(limit=5)  # exactly one full page: nothing older, so no cursor
        self.assertEqual((len(exact['events']), exact['next_before_id']), (5, None))

    def test_only_an_admin_may_read_it(self):
        self.story()
        for who in ('cust', 'cour', 'shop', 'nobody'):
            with self.subTest(who), self.assertRaises(PermissionError):
                self.list(who)

    def test_no_secret_is_in_what_comes_back(self):
        self.story()
        shown = repr(self.list())
        for event in self.list()['events']:
            self.assertNotIn(self.sender.last(event['phone']), shown)
        for word in ('code_hash', 'token', 'jti'):
            self.assertNotIn(word, shown)

    # --- the API --------------------------------------------------------------------------------------
    def test_the_api_route(self):
        self.story()
        r = self.get('/admin/auth-events')
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(set(body), {'events', 'next_before_id'})
        self.assertEqual(body['events'][0]['event'], 'signed_in')
        mine = self.get(f'/admin/auth-events?phone=0788400002&event=code_requested').json()
        self.assertEqual([(e['phone'], e['event']) for e in mine['events']], [(BOB, 'code_requested')])
        page = self.get('/admin/auth-events?limit=1').json()
        self.assertEqual(len(page['events']), 1)
        older = self.get(f"/admin/auth-events?limit=10&before_id={page['next_before_id']}").json()
        self.assertEqual(len(older['events']), 3)

    def test_the_api_refuses_bad_input_and_other_roles(self):
        self.assertEqual(self.get('/admin/auth-events?phone=nonsense').status_code, 400)
        self.assertEqual(self.get('/admin/auth-events?event=nonsense').status_code, 400)
        for bad in ('limit=0', 'limit=501', 'limit=abc', 'before_id=abc'):
            self.assertEqual(self.get(f'/admin/auth-events?{bad}').status_code, 422, bad)
        for who in ('cust', 'cour', 'shop'):
            self.assertEqual(self.get('/admin/auth-events', who).status_code, 403, who)
        self.assertEqual(self.http.get('/admin/auth-events').status_code, 401)

    # --- the screen -----------------------------------------------------------------------------------
    def test_the_screen_lists_the_trail_in_words(self):
        self.story()
        page = self.browser().get('/app/admin/sign-ins')
        self.assertEqual(page.status_code, 200)
        for needle in ('Sign-in trail', fmt.phone(ALICE), fmt.phone(BOB), 'Signed in', 'Wrong code', 'Code requested'):
            self.assertIn(needle, page.text)
        self.assertNotIn(ALICE, page.text)  # shown spaced out, as everywhere else
        table = page.text[page.text.index('<tbody>'):]
        self.assertLess(table.index('Signed in'), table.index('Code requested'))  # newest first

    def test_every_kind_of_event_is_shown_in_its_own_words(self):
        with self.engine.begin() as c:
            for event in audit.AUTH_EVENTS:
                c.execute(sa.text('INSERT INTO auth_events (phone, event, created_at) VALUES (:p, :e, :t)'),
                          {'p': ALICE, 'e': event, 't': NOW})
        page = self.browser().get('/app/admin/sign-ins').text
        rows = re.findall(r'<td>([^<]*)</td>\s*<td>[^<]*</td>\s*</tr>', page[page.index('<tbody>'):])  # the label, then the address
        self.assertEqual(len(rows), len(audit.AUTH_EVENTS))
        self.assertEqual(len(set(rows)), len(rows))  # no two events look alike
        for event in audit.AUTH_EVENTS:
            self.assertNotIn(event, ' '.join(rows))  # words, never the stored name
        self.assertIn('Signed out everywhere', rows)
        self.assertIn('Signed out', rows)

    def test_the_screen_filters_by_phone_and_event(self):
        self.story()
        b = self.browser()
        page = b.get('/app/admin/sign-ins?phone=0788400002').text
        self.assertIn(fmt.phone(BOB), page)
        self.assertNotIn(fmt.phone(ALICE), page)
        page = b.get('/app/admin/sign-ins?event=wrong_code').text
        self.assertIn('Wrong code', page)
        self.assertNotIn('Signed in</td>', page)
        self.assertIn('value="0788400002"', b.get('/app/admin/sign-ins?phone=0788400002').text)  # the form keeps it
        self.assertIn('No sign-in activity', b.get('/app/admin/sign-ins?phone=0788400077').text)
        self.assertRegex(b.get('/app/admin/sign-ins?event=wrong_code').text, r'<option value="wrong_code" selected>')
        self.assertNotRegex(b.get('/app/admin/sign-ins?event=wrong_code').text, r'<option value="signed_in" selected>')
        self.assertIn('Who tried to sign in', b.get('/app/admin/sign-ins').text)

    def test_the_screen_refuses_nonsense_filters_politely(self):
        b = self.browser()
        for query in ('phone=nonsense', 'event=nonsense', 'before_id=abc'):
            r = b.get('/app/admin/sign-ins?' + query)
            self.assertEqual(r.status_code, 400, query)
            self.assertIn('role="alert"', r.text)

    def test_the_screen_pages_with_an_older_link(self):
        with self.engine.begin() as c:  # one more than a screenful
            for i in range(51):
                c.execute(sa.text("INSERT INTO auth_events (phone, event, created_at) VALUES (:p, 'code_requested', :t)"),
                          {'p': ALICE, 't': NOW - secs(1000 - i)})
        b = self.browser()
        first = b.get('/app/admin/sign-ins').text
        self.assertEqual(first.count(fmt.phone(ALICE)), 50)
        link = re.search(r'href="(/app/admin/sign-ins\?[^"]*before_id=\d+[^"]*)"', first)
        self.assertIsNotNone(link, first)
        self.assertIn('Older', first)
        second = b.get(link.group(1).replace('&amp;', '&')).text
        self.assertEqual(second.count(fmt.phone(ALICE)), 1)
        self.assertNotIn('Older', second)

    def test_the_older_link_keeps_the_filters(self):
        with self.engine.begin() as c:
            for i in range(51):
                c.execute(sa.text("INSERT INTO auth_events (phone, event, created_at) VALUES (:p, 'code_requested', :t)"),
                          {'p': ALICE, 't': NOW - secs(1000 - i)})
            c.execute(sa.text("INSERT INTO auth_events (phone, event, created_at) VALUES (:p, 'signed_in', :t)"),
                      {'p': BOB, 't': NOW - secs(2000)})
        b = self.browser()
        first = b.get('/app/admin/sign-ins?phone=0788400001&event=code_requested').text
        link = re.search(r'href="(/app/admin/sign-ins\?[^"]*)"[^>]*>Older', first).group(1).replace('&amp;', '&')
        self.assertIn('phone=0788400001', link)
        self.assertIn('event=code_requested', link)
        second = b.get(link).text
        self.assertEqual(second.count(fmt.phone(ALICE)), 1)
        self.assertNotIn(fmt.phone(BOB), second)  # still only Alice's code requests

    def test_the_screen_is_for_admins_only(self):
        self.assertEqual(client_get(self.app, '/app/admin/sign-ins').headers['location'], '/app/sign-in')
        for who in ('cust', 'cour', 'shop'):
            self.assertEqual(self.browser(who).get('/app/admin/sign-ins').status_code, 403, who)

    def test_the_admin_header_has_the_third_tab_and_marks_it(self):
        b = self.browser()
        trail, ops = b.get('/app/admin/sign-ins').text, b.get('/app/admin/operations').text
        self.assertRegex(trail, r'<a class="side-link" href="/app/admin/sign-ins" data-tip="Sign-in trail" aria-current="page"><svg.*?</svg><span class="side-label">Sign-in trail</span>')
        self.assertNotRegex(trail, r'href="/app/admin/operations"[^>]*aria-current="page"')
        self.assertIn('href="/app/admin/sign-ins"', ops)
        self.assertNotRegex(ops, r'href="/app/admin/sign-ins"[^>]*aria-current="page"')


def client_get(app, path):
    return TestClient(app, follow_redirects=False).get(path)


if __name__ == '__main__':
    unittest.main()
