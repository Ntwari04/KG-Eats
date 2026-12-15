"""Sign-in attempts in the audit trail: auth_events, and a log line for each (never with the phone or a code).

Recorded: a code requested, a code request refused (number locked, or too many codes), a wrong code, the
wrong code that locks the number, a sign-in refused because the number is locked, a code that was expired or
already used, a successful sign-in, and a sign-out. Not recorded: nonsense input and numbers nobody has
requested a code for, so a stranger cannot fill the table by typing.

Refusals are written in their own small transaction, because the request that was refused rolls back.
The same refusal repeated straight away is written once, so hammering a locked number does not grow the table.

Needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
"""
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
    from app import audit
    from app.api import create_app
    from app.auth import AuthConfig, AuthService, PhoneLocked, RateLimited

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
CFG = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=3, lockout_seconds=900,
                 max_code_requests_per_hour=3, session_ttl_seconds=604_800) if pg_testdb.AVAILABLE else None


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
class AuthAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=10)
        audit.install(cls.engine)
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        type(self).n += 1
        self.phone = f'+2507882{self.n:05d}'
        self.sender = Sender()
        self.svc = AuthService(CFG, b'k' * 32, self.sender)

    # --- helpers ----------------------------------------------------------------------------------------
    def request(self, now=NOW, phone=None):
        with self.engine.begin() as c:
            self.svc.request_code(c, phone or self.phone, now)

    def request_refused(self, exc, now=NOW):
        """The request as the API runs it: an exception rolls the caller's transaction back."""
        with self.assertRaises(exc):
            with self.engine.begin() as c:
                self.svc.request_code(c, self.phone, now)

    def verify(self, code, now=NOW, phone=None):
        with self.engine.begin() as c:
            return self.svc.verify_code(c, phone or self.phone, code, now)

    def right(self):
        return self.sender.last(self.phone)

    def wrong(self):
        return '000000' if self.right() != '000000' else '111111'

    def trail(self, phone=None):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT event FROM auth_events WHERE phone=:p ORDER BY id'),
                             {'p': phone or self.phone}).scalars().all()

    def rows(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).all()

    # --- what gets recorded -------------------------------------------------------------------------------
    def test_requesting_a_code_is_recorded_for_the_number(self):
        self.request()
        self.assertEqual(self.trail(), ['code_requested'])
        row = self.rows('SELECT user_id, created_at FROM auth_events WHERE phone=:p', p=self.phone)[0]
        self.assertEqual(tuple(row), (None, NOW))  # nobody has an account yet

    def test_a_good_sign_in_is_recorded_with_the_user(self):
        self.request()
        result = self.verify(self.right())
        self.assertTrue(result.ok)
        self.assertEqual(self.trail(), ['code_requested', 'signed_in'])
        self.assertEqual(self.rows("SELECT user_id FROM auth_events WHERE event='signed_in' AND phone=:p",
                                   p=self.phone)[0][0], result.user_id)

    def test_wrong_codes_are_recorded_and_the_one_that_locks_the_number_says_so(self):
        self.request()
        for _ in range(CFG.max_attempts):
            self.assertFalse(self.verify(self.wrong()).ok)
        self.assertEqual(self.trail(), ['code_requested'] + ['wrong_code'] * (CFG.max_attempts - 1) + ['locked_out'])

    def test_a_sign_in_refused_because_the_number_is_locked_is_recorded_once(self):
        self.request()
        for _ in range(CFG.max_attempts):
            self.verify(self.wrong())
        for _ in range(4):  # even the right code is refused while locked; trying over and over adds nothing
            self.assertEqual(self.verify(self.right(), NOW + secs(10)).reason, 'locked')
        self.assertEqual(self.trail().count('sign_in_blocked'), 1)

    def test_a_refused_code_request_survives_the_rollback_of_the_request(self):
        self.request()
        for _ in range(CFG.max_attempts):
            self.verify(self.wrong())
        self.request_refused(PhoneLocked, NOW + secs(10))
        self.assertIn('code_request_blocked', self.trail())
        self.request_refused(PhoneLocked, NOW + secs(20))
        self.assertEqual(self.trail().count('code_request_blocked'), 1)

    def test_too_many_codes_is_recorded_and_not_repeated(self):
        for i in range(CFG.max_code_requests_per_hour):
            self.request(NOW + secs(i))
        self.request_refused(RateLimited, NOW + secs(30))
        self.request_refused(RateLimited, NOW + secs(31))
        self.assertEqual(self.trail(), ['code_requested'] * CFG.max_code_requests_per_hour + ['code_request_limited'])

    def test_an_expired_code_and_a_used_code_are_recorded(self):
        self.request()
        self.assertFalse(self.verify(self.right(), NOW + secs(CFG.code_ttl_seconds)).ok)
        self.assertEqual(self.trail()[-1], 'code_rejected')
        self.request(NOW + secs(1000))
        self.assertTrue(self.verify(self.right(), NOW + secs(1001)).ok)
        self.assertFalse(self.verify(self.right(), NOW + secs(1002)).ok)  # replaying a used code
        self.assertEqual(self.trail()[-2:], ['signed_in', 'code_rejected'])

    def test_nonsense_and_strangers_leave_nothing(self):
        self.verify('123456')  # a number nobody asked a code for
        self.verify('123456', phone='not a phone')
        self.request()
        before = self.trail()
        self.verify('12', )  # the wrong shape of code
        self.verify('abcdef')
        self.verify(None)
        self.assertEqual(self.trail(), before)
        self.assertEqual(self.trail('+250788299999'), [])
        with self.assertRaises(ValueError), self.engine.begin() as c:
            self.svc.request_code(c, 'nonsense', NOW)

    def test_signing_out_is_recorded_once_with_the_user(self):
        self.request()
        result = self.verify(self.right())
        with self.engine.begin() as c:
            self.assertTrue(self.svc.revoke_token(c, result.token, NOW))
        with self.engine.begin() as c:
            self.assertFalse(self.svc.revoke_token(c, result.token, NOW))
            self.assertFalse(self.svc.revoke_token(c, 'junk', NOW))
        self.assertEqual(self.trail(), ['code_requested', 'signed_in', 'signed_out'])
        self.assertEqual(self.rows("SELECT user_id FROM auth_events WHERE event='signed_out' AND phone=:p",
                                   p=self.phone)[0][0], result.user_id)

    def test_signing_out_everywhere_is_recorded_each_time_with_the_user(self):
        self.request()
        result = self.verify(self.right())
        with self.engine.begin() as c:
            self.assertTrue(self.svc.sign_out_everywhere(c, result.user_id, NOW))
        with self.engine.begin() as c:
            self.assertTrue(self.svc.sign_out_everywhere(c, result.user_id, NOW))
            self.assertFalse(self.svc.sign_out_everywhere(c, 'no-such-user', NOW))
        self.assertEqual(self.trail(), ['code_requested', 'signed_in', 'signed_out_everywhere', 'signed_out_everywhere'])
        self.assertEqual(self.rows("SELECT DISTINCT user_id FROM auth_events WHERE event='signed_out_everywhere' AND phone=:p",
                                   p=self.phone), [(result.user_id,)])

    def test_signing_out_everywhere_never_puts_the_phone_number_in_the_log(self):
        self.request()
        result = self.verify(self.right())
        with self.assertLogs('kigali_eats.audit', level='INFO') as logs:
            with self.engine.begin() as c:
                self.svc.sign_out_everywhere(c, result.user_id, NOW)
        self.assertNotIn(self.phone, str(logs.output))
        self.assertTrue(any(r.fields.get('event') == 'signed_out_everywhere' for r in logs.records))

    def test_a_failed_sign_in_that_rolls_back_leaves_no_sign_in_record(self):
        self.request()
        code = self.right()
        with self.assertRaises(RuntimeError):
            with self.engine.begin() as c:
                self.svc.verify_code(c, self.phone, code, NOW)
                raise RuntimeError('something later in the request failed')
        self.assertEqual(self.trail(), ['code_requested'])

    # --- the table itself ---------------------------------------------------------------------------------
    def test_rows_can_be_added_but_never_changed_or_removed(self):
        self.request()
        for sql in ("UPDATE auth_events SET event='signed_in'", 'DELETE FROM auth_events', 'TRUNCATE auth_events'):
            with self.subTest(sql), self.assertRaises(sa.exc.DBAPIError), self.engine.begin() as c:
                c.execute(sa.text(sql))
        self.assertEqual(self.trail(), ['code_requested'])

    def test_the_database_refuses_a_bad_event_or_phone(self):
        for label, args in {'event': dict(p=self.phone, e='hacked'), 'phone': dict(p='0788', e='signed_in')}.items():
            with self.subTest(label), self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
                c.execute(sa.text('INSERT INTO auth_events (phone, event) VALUES (:p, :e)'), args)

    # --- the log lines --------------------------------------------------------------------------------------
    def test_log_lines_name_the_event_but_never_the_phone_or_the_code(self):
        with self.assertLogs('kigali_eats.audit', 'INFO') as logs:
            self.request()
            code = self.right()
            self.verify(self.wrong())
            self.verify(code)
        lines = [r.fields for r in logs.records if getattr(r, 'fields', {}).get('kind') == 'auth']
        self.assertEqual([l['event'] for l in lines], ['code_requested', 'wrong_code', 'signed_in'])
        self.assertTrue(lines[2]['actor_id'].startswith('u-'))
        shown = ' '.join(str(r.fields) for r in logs.records if hasattr(r, 'fields')) + ' '.join(logs.output)
        self.assertNotIn(self.phone, shown)
        self.assertNotIn(self.phone[4:], shown)
        self.assertNotIn(code, shown)

    def test_a_refusal_is_logged_after_its_own_commit(self):
        for i in range(CFG.max_code_requests_per_hour):
            self.request(NOW + secs(i))
        with self.assertLogs('kigali_eats.audit', 'INFO') as logs:
            self.request_refused(RateLimited, NOW + secs(30))
        events = [r.fields['event'] for r in logs.records if getattr(r, 'fields', {}).get('kind') == 'auth']
        self.assertEqual(events, ['code_request_limited'])

    def test_the_recorder_itself_refuses_an_event_it_does_not_know(self):
        with self.assertRaises(ValueError), self.engine.begin() as c:  # not a database error: refused before any SQL
            audit.record_auth_event(c, 'password_reset', self.phone, None, NOW)
        self.assertEqual(self.trail(), [])

    def test_the_audit_log_allow_list_has_no_room_for_a_phone(self):
        with self.assertRaises(ValueError):
            audit.clean_fields({'kind': 'auth', 'event': 'signed_in', 'phone': self.phone})

    # --- through the real routes ----------------------------------------------------------------------------
    def test_the_api_routes_leave_the_same_trail(self):
        app = create_app(self.engine, self.svc, lambda: NOW)
        http = TestClient(app, follow_redirects=False)
        self.assertEqual(http.post('/auth/request-code', json={'phone': self.phone}).status_code, 202)
        for _ in range(CFG.max_attempts):
            self.assertEqual(http.post('/auth/verify', json={'phone': self.phone, 'code': self.wrong()}).status_code, 401)
        self.assertEqual(http.post('/auth/verify', json={'phone': self.phone, 'code': self.right()}).status_code, 429)
        self.assertEqual(http.post('/auth/request-code', json={'phone': self.phone}).status_code, 429)
        self.assertEqual(self.trail(), ['code_requested', 'wrong_code', 'wrong_code', 'locked_out',
                                        'sign_in_blocked', 'code_request_blocked'])

    def test_the_web_screens_leave_the_same_trail(self):
        app = create_app(self.engine, self.svc, lambda: NOW)
        web = TestClient(app, follow_redirects=False)
        self.assertEqual(web.post('/app/sign-in', data={'phone': self.phone}).status_code, 200)
        for _ in range(CFG.max_attempts):
            web.post('/app/verify', data={'phone': self.phone, 'code': self.wrong()})
        self.assertEqual(web.post('/app/sign-in', data={'phone': self.phone}).status_code, 429)
        self.assertEqual(self.trail(), ['code_requested', 'wrong_code', 'wrong_code', 'locked_out',
                                        'code_request_blocked'])
        other = f'+2507883{self.n:05d}'
        self.assertEqual(web.post('/app/sign-in', data={'phone': other}).status_code, 200)
        web.post('/app/verify', data={'phone': other, 'code': self.sender.last(other)})
        self.assertEqual(self.trail(other), ['code_requested', 'signed_in'])
        self.assertEqual(web.post('/app/sign-out').status_code, 303)
        self.assertEqual(self.trail(other), ['code_requested', 'signed_in', 'signed_out'])


if __name__ == '__main__':
    unittest.main()
