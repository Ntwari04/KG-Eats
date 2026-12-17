"""Proving it is really them, without signing in: confirm_code and short-lived signed claims.

The More menu asks for a fresh SMS code before it changes anything that matters (profile details, the wallet PIN,
a new phone number). confirm_code checks a code exactly like sign-in does, with the same lock-out and the same
audit trail, but it never creates an account and never hands out a session. The claims are small signed
tokens (a "step-up" that lasts ten minutes, a pending new phone number) that cannot be mistaken for a session.
"""
import json
import unittest
from datetime import datetime, timedelta, timezone

import pg_testdb

try:
    import sqlalchemy as sa
    from app.auth import AuthConfig, AuthError, AuthService
    HAVE = pg_testdb.AVAILABLE
except ImportError:  # pragma: no cover
    HAVE = False

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
PHONE = '+250788400001'
OTHER = '+250788400002'


class Sender:
    def __init__(self):
        self.sent = []

    def send(self, phone, code):
        self.sent.append((phone, code))

    def last(self, phone):
        return [c for p, c in self.sent if p == phone][-1]


@unittest.skipUnless(HAVE, 'needs sqlalchemy/alembic and KE_TEST_DATABASE_URL')
class StepUpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url)
        cls.cfg = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=5, lockout_seconds=900,
                             max_code_requests_per_hour=50, session_ttl_seconds=604_800)
        cls.sender = Sender()
        cls.auth = AuthService(cls.cfg, b's' * 32, cls.sender)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('u1','customer',:p)"), {'p': PHONE})

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def code_for(self, phone, now=NOW):
        with self.engine.begin() as c:
            self.auth.request_code(c, phone, now)
        return self.sender.last(phone)

    def confirm(self, phone, code, now=NOW, user_id=None):
        with self.engine.begin() as c:
            return self.auth.confirm_code(c, phone, code, now, user_id=user_id)

    def scalar(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).scalar()

    def events(self, phone):
        with self.engine.connect() as c:
            return [r[0] for r in c.execute(sa.text('SELECT event FROM auth_events WHERE phone = :p ORDER BY id'), {'p': phone})]

    # --- confirm_code --------------------------------------------------------------------------------------------
    def test_a_right_code_confirms_and_hands_out_nothing_to_sign_in_with(self):
        result = self.confirm(PHONE, self.code_for(PHONE), user_id='u1')
        self.assertTrue(result.ok)
        self.assertIsNone(result.token)
        self.assertEqual(result.user_id, 'u1')

    def test_a_confirmation_is_written_to_the_trail_with_the_person(self):
        self.confirm(PHONE, self.code_for(PHONE), user_id='u1')
        self.assertEqual(self.events(PHONE)[-1], 'code_confirmed')
        self.assertEqual(self.scalar("SELECT user_id FROM auth_events WHERE phone = :p AND event = 'code_confirmed' "
                                     'ORDER BY id DESC LIMIT 1', p=PHONE), 'u1')
        self.assertNotIn('signed_in', self.events(PHONE)[-2:])

    def test_a_number_nobody_has_yet_confirms_without_an_account_appearing(self):
        phone = '+250788400077'
        before = self.scalar('SELECT COUNT(*) FROM users')
        self.assertTrue(self.confirm(phone, self.code_for(phone)).ok)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM users'), before)
        self.assertIsNone(self.scalar('SELECT 1 FROM users WHERE phone = :p', p=phone))

    def test_a_code_works_once(self):
        code = self.code_for(PHONE)
        self.assertTrue(self.confirm(PHONE, code).ok)
        again = self.confirm(PHONE, code)
        self.assertEqual((again.ok, again.reason), (False, 'invalid'))

    def test_a_confirmed_code_cannot_then_sign_in_and_a_sign_in_code_cannot_confirm(self):
        code = self.code_for(PHONE)
        self.assertTrue(self.confirm(PHONE, code).ok)
        with self.engine.begin() as c:
            self.assertFalse(self.auth.verify_code(c, PHONE, code, NOW).ok)
        code = self.code_for(PHONE)
        with self.engine.begin() as c:
            self.assertTrue(self.auth.verify_code(c, PHONE, code, NOW).ok)
        self.assertFalse(self.confirm(PHONE, code).ok)

    def test_a_wrong_code_is_refused_and_counted_like_at_sign_in(self):
        phone = '+250788400004'  # its own number, because five wrong codes lock a number
        self.code_for(phone)
        for _ in range(5):
            self.assertEqual(self.confirm(phone, '000000').reason, 'invalid')  # the fifth locks the number
        locked = self.confirm(phone, '000000', now=NOW + timedelta(seconds=5))
        self.assertEqual((locked.ok, locked.reason), (False, 'locked'))
        self.assertIn('locked_out', self.events(phone))

    def test_an_expired_code_is_refused(self):
        phone = '+250788400003'
        code = self.code_for(phone)
        late = self.confirm(phone, code, now=NOW + timedelta(seconds=301))
        self.assertEqual((late.ok, late.reason), (False, 'invalid'))

    def test_junk_is_refused_without_an_error(self):
        for phone, code in (('nope', '123456'), (PHONE, 'abc'), (PHONE, '12345'), (PHONE, None), (PHONE, 123456)):
            self.assertFalse(self.confirm(phone, code).ok, (phone, code))

    def test_a_code_for_one_number_does_not_confirm_another(self):
        code = self.code_for(OTHER)
        self.assertFalse(self.confirm(PHONE, code).ok)

    # --- signed claims -------------------------------------------------------------------------------------------
    def test_a_step_up_is_good_for_its_person_and_purpose_for_ten_minutes(self):
        token = self.auth.sign_claims('stepup', 'u1', NOW)
        self.assertEqual(self.auth.read_claims(token, 'stepup', 'u1', NOW), {})
        self.assertEqual(self.auth.read_claims(token, 'stepup', 'u1', NOW + timedelta(seconds=599)), {})
        self.assertIsNone(self.auth.read_claims(token, 'stepup', 'u1', NOW + timedelta(seconds=600)))
        self.assertIsNone(self.auth.read_claims(token, 'stepup', 'u2', NOW))
        self.assertIsNone(self.auth.read_claims(token, 'newphone', 'u1', NOW))

    def test_a_claim_carries_data_and_can_be_shorter_lived(self):
        token = self.auth.sign_claims('newphone', 'u1', NOW, ttl=120, data={'phone': OTHER})
        self.assertEqual(self.auth.read_claims(token, 'newphone', 'u1', NOW + timedelta(seconds=119)), {'phone': OTHER})
        self.assertIsNone(self.auth.read_claims(token, 'newphone', 'u1', NOW + timedelta(seconds=120)))

    def test_a_tampered_or_foreign_claim_is_refused(self):
        token = self.auth.sign_claims('newphone', 'u1', NOW, data={'phone': OTHER})
        body, signature = token.split('.')
        forged = json.dumps({'typ': 'newphone', 'sub': 'u1', 'exp': 9999999999, 'data': {'phone': PHONE}},
                            sort_keys=True, separators=(',', ':'))
        from app.auth import _b64
        for bad in (f'{_b64(forged.encode())}.{signature}', f'{body}.{signature[:-2]}AA', body, '', 'a.b.c', None, 5):
            self.assertIsNone(self.auth.read_claims(bad, 'newphone', 'u1', NOW), bad)
        other = AuthService(self.cfg, b't' * 32, self.sender)  # another server secret
        self.assertIsNone(other.read_claims(token, 'newphone', 'u1', NOW))

    def test_a_claim_is_never_a_session_and_a_session_is_never_a_claim(self):
        claim = self.auth.sign_claims('stepup', 'u1', NOW)
        with self.engine.begin() as c:
            with self.assertRaises(AuthError):
                self.auth.authenticate(c, claim, NOW)
        session = self.auth.create_token('u1', NOW, 0)
        self.assertIsNone(self.auth.read_claims(session, 'stepup', 'u1', NOW))


if __name__ == '__main__':
    unittest.main()
