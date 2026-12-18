"""Phone sign-in with one-time codes and signed session tokens (app/auth.py).

Done when codes expire and repeated wrong codes are blocked.
The pure tests (phone numbers, tokens, config) always run; the database tests
need Postgres (see pg_testdb.py).
"""
import json
import re
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import auth  # noqa: E402
from app.auth import AuthConfig, AuthError, AuthService, PhoneLocked, RateLimited  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
SECRET = b'k' * 32
CFG = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=5, lockout_seconds=900,
                 max_code_requests_per_hour=5, session_ttl_seconds=604_800,
                 max_code_requests_per_number_per_hour=10, max_code_requests_per_address_per_hour=10)


def secs(n):
    return timedelta(seconds=n)


class RecordingSender:
    """Stands in for SMS: remembers what would have been sent."""

    def __init__(self):
        self.sent = []

    def send(self, phone, code):
        self.sent.append((phone, code))

    def last_code(self, phone):
        return [c for p, c in self.sent if p == phone][-1]


class PhoneTests(unittest.TestCase):
    def test_accepted_formats_normalise_to_one_form(self):
        for raw in ('0788123456', '788123456', '+250788123456', '250788123456',
                    '+250 788 123 456', '078-812-3456', ' 0788 123 456 '):
            with self.subTest(raw=raw):
                self.assertEqual(auth.normalize_phone(raw), '+250788123456')

    def test_rwandan_mobile_prefixes(self):
        for prefix in ('72', '73', '78', '79'):
            self.assertEqual(auth.normalize_phone(f'0{prefix}1234567'), f'+250{prefix}1234567')
        for prefix in ('70', '71', '74', '75', '76', '77'):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                auth.normalize_phone(f'0{prefix}1234567')

    def test_rejected(self):
        for bad in ('', '123', '+25068812345', '0688123456', '+254788123456', '07881234567',
                    '078812345', 'abcdefghij', '+250788123456x', None, 788123456, 0.5, [], True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                auth.normalize_phone(bad)


class CodeTests(unittest.TestCase):
    def test_codes_are_fixed_length_digits(self):
        for _ in range(500):
            self.assertRegex(auth.generate_code(6), r'^\d{6}$')
        self.assertRegex(auth.generate_code(4), r'^\d{4}$')

    def test_leading_zeros_are_kept(self):
        seen_zero = any(auth.generate_code(6).startswith('0') for _ in range(2000))
        self.assertTrue(seen_zero)


class TokenTests(unittest.TestCase):
    def svc(self, secret=SECRET, cfg=CFG):
        return AuthService(cfg, secret, RecordingSender())

    def test_round_trip(self):
        s = self.svc()
        token = s.create_token('user-1', NOW)
        self.assertEqual(s.verify_token(token, NOW + secs(10)), 'user-1')

    def test_expires_exactly_at_session_ttl(self):
        s = self.svc()
        token = s.create_token('user-1', NOW)
        self.assertEqual(s.verify_token(token, NOW + secs(CFG.session_ttl_seconds - 1)), 'user-1')
        with self.assertRaises(AuthError):
            s.verify_token(token, NOW + secs(CFG.session_ttl_seconds))

    def test_tampering_is_rejected(self):
        s = self.svc()
        token = s.create_token('user-1', NOW)
        payload, sig = token.split('.')
        other = s.create_token('user-2', NOW).split('.')[0]
        for label, bad in [('payload swapped', f'{other}.{sig}'),
                           ('signature changed',
                            f"{payload}.{sig[:-2]}{'BB' if sig.endswith('AA') else 'AA'}"),
                           ('signature removed', f'{payload}.'),
                           ('no dot', payload), ('empty', ''), ('garbage', '!!!.???'),
                           ('too many parts', token + '.x')]:
            with self.subTest(label), self.assertRaises(AuthError):
                s.verify_token(bad, NOW)

    def test_every_token_has_its_own_id_so_one_sign_out_ends_one_session(self):
        s = self.svc()
        a, b = s.create_token('user-1', NOW), s.create_token('user-1', NOW)
        self.assertNotEqual(a, b)  # same person, same second: still two sessions
        self.assertNotEqual(s.token_id(a), s.token_id(b))
        self.assertRegex(s.token_id(a), r'^[0-9a-f]{32}$')

    def test_a_properly_signed_token_without_an_id_is_refused(self):
        s = self.svc()
        payload = json.dumps({'sub': 'user-1', 'iat': int(NOW.timestamp()),
                              'exp': int(NOW.timestamp()) + 1000}, sort_keys=True, separators=(',', ':'))
        body = auth._b64(payload.encode())
        old_style = f'{body}.{s._sign(body)}'  # what this service issued before sessions could end
        with self.assertRaises(AuthError):
            s.verify_token(old_style, NOW)
        for bad_id in (None, 7, '', ['x']):
            body = auth._b64(json.dumps({'sub': 'user-1', 'jti': bad_id, 'exp': int(NOW.timestamp()) + 1000}).encode())
            with self.subTest(bad_id), self.assertRaises(AuthError):
                s.verify_token(f'{body}.{s._sign(body)}', NOW)

    def test_a_token_without_a_valid_session_generation_is_refused(self):
        s = self.svc()
        base = {'sub': 'user-1', 'iat': int(NOW.timestamp()), 'exp': int(NOW.timestamp()) + 1000, 'jti': 'a' * 32}
        for label, gen in (('missing', None), ('negative', -1), ('text', '0'), ('boolean', True), ('fraction', 0.5)):
            claims = dict(base) if gen is None else {**base, 'gen': gen}
            body = auth._b64(json.dumps(claims).encode())
            with self.subTest(label), self.assertRaises(AuthError):
                s.verify_token(f'{body}.{s._sign(body)}', NOW)
        body = auth._b64(json.dumps({**base, 'gen': 3}).encode())
        self.assertEqual(s.verify_token(f'{body}.{s._sign(body)}', NOW), 'user-1')

    def test_token_from_another_secret_is_rejected(self):
        token = self.svc(b'a' * 32).create_token('user-1', NOW)
        with self.assertRaises(AuthError):
            self.svc(b'b' * 32).verify_token(token, NOW)

    def test_non_string_tokens_rejected(self):
        for bad in (None, 123, b'abc', {}):
            with self.subTest(bad=bad), self.assertRaises(AuthError):
                self.svc().verify_token(bad, NOW)

    def test_weak_secrets_refused(self):
        for bad in (b'', b'short', 'a' * 40, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                AuthService(CFG, bad, RecordingSender())

    def test_token_does_not_carry_the_phone_or_role(self):
        token = self.svc().create_token('user-1', NOW)
        self.assertNotIn('+250', token)
        import base64
        payload = base64.urlsafe_b64decode(token.split('.')[0] + '==')
        self.assertEqual(set(json.loads(payload)), {'sub', 'iat', 'exp', 'jti', 'gen'})


class ConfigTests(unittest.TestCase):
    GOOD = {'code_length': 6, 'code_ttl_seconds': 300, 'max_attempts': 5, 'lockout_seconds': 900,
            'max_code_requests_per_hour': 5, 'session_ttl_seconds': 604800,
            'max_code_requests_per_number_per_hour': 10, 'max_code_requests_per_address_per_hour': 10}

    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'auth.json'
            path.write_text(json.dumps(data))
            return auth.load_auth_config(path)

    def test_shipped_file_loads(self):
        self.assertEqual(auth.load_auth_config(), CFG)

    def test_loader(self):
        self.assertEqual(self.load(self.GOOD), CFG)

    def test_rejects_bad_files(self):
        missing = dict(self.GOOD)
        del missing['max_attempts']
        cases = {'missing key': missing, 'unknown key': {**self.GOOD, 'x': 1},
                 'float': {**self.GOOD, 'code_ttl_seconds': 300.5},
                 'string': {**self.GOOD, 'max_attempts': '5'},
                 'bool': {**self.GOOD, 'max_attempts': True},
                 'zero attempts': {**self.GOOD, 'max_attempts': 0},
                 'zero ttl': {**self.GOOD, 'code_ttl_seconds': 0},
                 'code too short': {**self.GOOD, 'code_length': 3},
                 'code too long': {**self.GOOD, 'code_length': 11},
                 'zero per address': {**self.GOOD, 'max_code_requests_per_address_per_hour': 0},
                 'float per number': {**self.GOOD, 'max_code_requests_per_number_per_hour': 9.5},
                 'null required limit': {**self.GOOD, 'max_code_requests_per_hour': None}}
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.load(data)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class SignInTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=30)
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        type(self).n += 1
        self.phone = f'+2507881{self.n:05d}'
        self.sender = RecordingSender()
        self.svc = AuthService(CFG, SECRET, self.sender)

    # helpers: every call is its own committed transaction, like separate requests
    _DEFAULT = object()

    def request(self, now=NOW, phone=_DEFAULT):
        with self.engine.begin() as c:
            return self.svc.request_code(c, self.phone if phone is self._DEFAULT else phone, now)

    def verify(self, code, now=NOW, phone=_DEFAULT):
        with self.engine.begin() as c:
            return self.svc.verify_code(c, self.phone if phone is self._DEFAULT else phone, code, now)

    def code(self):
        return self.sender.last_code(self.phone)

    def wrong(self):
        return '000000' if self.code() != '000000' else '111111'

    def one(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).one()

    # --- happy path ----------------------------------------------------------
    def test_request_sends_a_code_to_the_normalised_number(self):
        self.request(phone=self.phone.replace('+250', '0'))
        self.assertEqual(len(self.sender.sent), 1)
        self.assertEqual(self.sender.sent[0][0], self.phone)
        self.assertRegex(self.code(), r'^\d{6}$')

    def test_the_code_is_not_stored_in_plain_text(self):
        self.request()
        row = self.one('SELECT code_hash FROM auth_codes WHERE phone=:p', p=self.phone)
        self.assertNotIn(self.code(), row.code_hash)
        self.assertNotEqual(row.code_hash, self.code())

    def test_correct_code_signs_in_and_creates_a_customer(self):
        self.request()
        result = self.verify(self.code())
        self.assertTrue(result.ok)
        user = self.one('SELECT id, role, phone FROM users WHERE phone=:p', p=self.phone)
        self.assertEqual((user.role, result.user_id), ('customer', user.id))
        with self.engine.begin() as c:
            who = self.svc.authenticate(c, result.token, NOW)
        self.assertEqual((who['id'], who['role'], who['phone']), (user.id, 'customer', self.phone))

    def test_signing_in_again_reuses_the_same_user(self):
        self.request()
        first = self.verify(self.code())
        self.request(NOW + secs(60))
        second = self.verify(self.code(), NOW + secs(60))
        self.assertEqual(first.user_id, second.user_id)
        self.assertEqual(self.one('SELECT COUNT(*) FROM users WHERE phone=:p', p=self.phone)[0], 1)

    def test_existing_roles_are_kept(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('shop-1','restaurant',:p)"),
                      {'p': self.phone})
        self.request()
        self.assertEqual(self.verify(self.code()).user_id, 'shop-1')
        self.assertEqual(self.one("SELECT role FROM users WHERE id='shop-1'").role, 'restaurant')

    # --- expiry and single use ----------------------------------------------
    def test_code_expires(self):
        self.request()
        code = self.code()
        late = NOW + secs(CFG.code_ttl_seconds)
        result = self.verify(code, late)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, 'invalid')
        self.assertIsNone(result.token)

    def test_code_still_works_just_before_expiry(self):
        self.request()
        self.assertTrue(self.verify(self.code(), NOW + secs(CFG.code_ttl_seconds - 1)).ok)

    def test_code_works_only_once(self):
        self.request()
        code = self.code()
        self.assertTrue(self.verify(code).ok)
        self.assertFalse(self.verify(code, NOW + secs(5)).ok)

    def test_newest_code_replaces_older_ones(self):
        self.request()
        old = self.code()
        self.request(NOW + secs(10))
        new = self.code()
        if old != new:
            self.assertFalse(self.verify(old, NOW + secs(20)).ok)
        self.assertTrue(self.verify(new, NOW + secs(20)).ok)

    def test_no_code_requested_means_invalid_and_no_user(self):
        result = self.verify('123456')
        self.assertEqual((result.ok, result.reason), (False, 'invalid'))
        self.assertEqual(self.one('SELECT COUNT(*) FROM users WHERE phone=:p', p=self.phone)[0], 0)

    # --- wrong codes are blocked --------------------------------------------
    def test_repeated_wrong_codes_lock_the_number(self):
        self.request()
        for i in range(CFG.max_attempts):
            result = self.verify(self.wrong(), NOW + secs(i))
            self.assertEqual((result.ok, result.reason), (False, 'invalid'), i)
        right = self.verify(self.code(), NOW + secs(10))  # even the right code is refused now
        self.assertEqual((right.ok, right.reason), (False, 'locked'))
        self.assertEqual(self.one('SELECT COUNT(*) FROM users WHERE phone=:p', p=self.phone)[0], 0)

    def test_failed_attempts_are_remembered_across_requests(self):
        self.request()
        for _ in range(CFG.max_attempts - 1):
            self.verify(self.wrong())
        self.assertEqual(self.one('SELECT attempts FROM auth_codes WHERE phone=:p', p=self.phone)[0],
                         CFG.max_attempts - 1)
        self.assertTrue(self.verify(self.code(), NOW + secs(1)).ok)  # one try left, still fine

    def test_locked_number_cannot_ask_for_a_new_code_until_lockout_ends(self):
        self.request()
        for _ in range(CFG.max_attempts):
            self.verify(self.wrong())
        sent_before = len(self.sender.sent)
        with self.assertRaises(PhoneLocked):
            self.request(NOW + secs(CFG.lockout_seconds - 1))
        self.assertEqual(len(self.sender.sent), sent_before)
        self.request(NOW + secs(CFG.lockout_seconds))  # lockout over
        self.assertTrue(self.verify(self.code(), NOW + secs(CFG.lockout_seconds + 1)).ok)

    def test_one_number_being_locked_does_not_affect_another(self):
        self.request()
        for _ in range(CFG.max_attempts):
            self.verify(self.wrong())
        other = self.phone[:-1] + ('0' if self.phone[-1] != '0' else '1')
        self.request(phone=other)
        self.assertTrue(self.verify(self.sender.last_code(other), phone=other).ok)

    def test_simultaneous_wrong_guesses_cannot_beat_the_limit(self):
        self.request()
        wrong, barrier = self.wrong(), threading.Barrier(20)
        results, errors = [], []

        def worker():
            try:
                with self.engine.connect() as conn:
                    barrier.wait(timeout=30)
                    with conn.begin():
                        results.append(self.svc.verify_code(conn, self.phone, wrong, NOW))
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(20)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual(errors, [])
        self.assertFalse(any(r.ok for r in results))
        self.assertEqual(self.one('SELECT attempts FROM auth_codes WHERE phone=:p', p=self.phone)[0],
                         CFG.max_attempts)  # exactly the limit: none lost, none extra

    def test_one_code_cannot_sign_in_twice_at_once(self):
        self.request()
        code, barrier = self.code(), threading.Barrier(10)
        results, errors = [], []

        def worker():
            try:
                with self.engine.connect() as conn:
                    barrier.wait(timeout=30)
                    with conn.begin():
                        results.append(self.svc.verify_code(conn, self.phone, code, NOW))
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(10)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(sum(r.ok for r in results), 1)
        self.assertEqual(self.one('SELECT COUNT(*) FROM users WHERE phone=:p', p=self.phone)[0], 1)

    # --- limits on asking for codes -----------------------------------------
    def test_too_many_code_requests_are_refused(self):
        for i in range(CFG.max_code_requests_per_hour):
            self.request(NOW + secs(i))
        sent = len(self.sender.sent)
        with self.assertRaises(RateLimited):
            self.request(NOW + secs(30))
        self.assertEqual(len(self.sender.sent), sent)
        self.request(NOW + secs(3600 + CFG.max_code_requests_per_hour))  # window has passed

    def test_invalid_phone_sends_nothing(self):
        for bad in ('12345', '', None, '+254788123456'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.request(phone=bad)
        self.assertEqual(self.sender.sent, [])

    def test_failed_send_leaves_no_code_behind(self):
        class Broken:
            def send(self, phone, code):
                raise RuntimeError('SMS gateway down')

        svc = AuthService(CFG, SECRET, Broken())
        with self.assertRaises(RuntimeError), self.engine.begin() as c:
            svc.request_code(c, self.phone, NOW)
        self.assertEqual(self.one('SELECT COUNT(*) FROM auth_codes WHERE phone=:p', p=self.phone)[0], 0)

    # --- sessions -------------------------------------------------------------
    def test_role_is_read_from_the_database_not_the_token(self):
        self.request()
        result = self.verify(self.code())
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE users SET role='admin' WHERE id=:i"), {'i': result.user_id})
            self.assertEqual(self.svc.authenticate(c, result.token, NOW)['role'], 'admin')

    def test_authenticate_rejects_bad_tokens_and_unknown_users(self):
        with self.engine.begin() as c:
            with self.assertRaises(AuthError):
                self.svc.authenticate(c, 'nonsense', NOW)
            ghost = self.svc.create_token('no-such-user', NOW)
            with self.assertRaises(AuthError):
                self.svc.authenticate(c, ghost, NOW)

    def test_expired_session_is_rejected(self):
        self.request()
        result = self.verify(self.code())
        with self.engine.begin() as c, self.assertRaises(AuthError):
            self.svc.authenticate(c, result.token, NOW + secs(CFG.session_ttl_seconds))

    # --- ending a session ------------------------------------------------------
    def sign_in(self):
        self.request()
        return self.verify(self.code())

    def revoke(self, token, now=NOW):
        with self.engine.begin() as c:
            return self.svc.revoke_token(c, token, now)

    def test_a_revoked_token_no_longer_signs_anyone_in(self):
        result = self.sign_in()
        with self.engine.begin() as c:
            self.assertEqual(self.svc.authenticate(c, result.token, NOW)['id'], result.user_id)
        self.revoke(result.token)
        with self.engine.begin() as c, self.assertRaises(AuthError):
            self.svc.authenticate(c, result.token, NOW)

    def test_revoking_one_session_leaves_the_same_persons_other_sessions(self):
        first = self.sign_in()
        other = self.svc.create_token(first.user_id, NOW)  # e.g. their phone, while the laptop signs out
        self.revoke(first.token)
        with self.engine.begin() as c:
            self.assertEqual(self.svc.authenticate(c, other, NOW)['id'], first.user_id)

    def test_signing_in_again_after_signing_out_works(self):
        first = self.sign_in()
        self.revoke(first.token)
        second = self.sign_in()
        self.assertNotEqual(first.token, second.token)
        with self.engine.begin() as c:
            self.assertEqual(self.svc.authenticate(c, second.token, NOW)['id'], first.user_id)

    def test_revoking_twice_or_revoking_rubbish_is_quietly_fine(self):
        result = self.sign_in()
        before = self.one('SELECT COUNT(*) FROM revoked_tokens')[0]
        self.assertTrue(self.revoke(result.token))  # a session really ended
        self.assertFalse(self.revoke(result.token))  # nothing left to end
        self.assertEqual(self.one('SELECT COUNT(*) FROM revoked_tokens')[0], before + 1)
        for bad in ('nonsense', '', 'a.b', None, 5, self.svc.create_token('u', NOW)[:-3] + 'xyz'):
            with self.subTest(bad):
                self.assertFalse(self.revoke(bad))
        self.assertEqual(self.one('SELECT COUNT(*) FROM revoked_tokens')[0], before + 1)

    def test_a_token_from_another_secret_cannot_revoke_anything(self):
        result = self.sign_in()
        foreign = AuthService(CFG, b'z' * 32, RecordingSender())
        forged = foreign.create_token(result.user_id, NOW)
        before = self.one('SELECT COUNT(*) FROM revoked_tokens')[0]
        self.revoke(forged)
        self.assertEqual(self.one('SELECT COUNT(*) FROM revoked_tokens')[0], before)

    def test_the_record_keeps_who_when_and_until_when(self):
        result = self.sign_in()
        self.revoke(result.token, NOW + secs(60))
        row = self.one('SELECT user_id, revoked_at, expires_at FROM revoked_tokens WHERE jti=:j',
                       j=self.svc.token_id(result.token))
        self.assertEqual(tuple(row), (result.user_id, NOW + secs(60), NOW + secs(CFG.session_ttl_seconds)))

    def test_a_token_that_has_expired_anyway_is_not_recorded(self):
        result = self.sign_in()
        self.assertFalse(self.revoke(result.token, NOW + secs(CFG.session_ttl_seconds + 1)))
        self.assertEqual(self.one('SELECT COUNT(*) FROM revoked_tokens WHERE jti=:j', j=self.svc.token_id(result.token))[0], 0)

    def test_records_of_expired_sessions_are_tidied_away(self):
        old = self.sign_in()
        self.revoke(old.token)
        later = NOW + secs(CFG.session_ttl_seconds + 5)
        fresh = self.svc.create_token(old.user_id, later)
        self.revoke(fresh, later)
        ids = self.one('SELECT COALESCE(array_agg(jti), ARRAY[]::text[]) FROM revoked_tokens')[0]
        self.assertNotIn(self.svc.token_id(old.token), ids)
        self.assertIn(self.svc.token_id(fresh), ids)

    def test_the_database_refuses_a_malformed_record(self):
        result = self.sign_in()
        for label, args in {'blank id': dict(j='', u=result.user_id), 'unknown user': dict(j='a' * 32, u='nobody')}.items():
            with self.subTest(label), self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
                c.execute(sa.text("INSERT INTO revoked_tokens (jti, user_id, revoked_at, expires_at) "
                                  "VALUES (:j, :u, now(), now())"), args)

    # --- signing out everywhere --------------------------------------------------
    def everywhere(self, user_id, now=NOW):
        with self.engine.begin() as c:
            return self.svc.sign_out_everywhere(c, user_id, now)

    def alive(self, token, now=NOW):
        with self.engine.begin() as c:
            try:
                self.svc.authenticate(c, token, now)
                return True
            except AuthError:
                return False

    def generation(self, user_id):
        return self.one('SELECT session_generation FROM users WHERE id=:u', u=user_id)[0]

    def test_signing_out_everywhere_ends_every_session_of_that_person(self):
        laptop = self.sign_in()
        phone = self.sign_in()  # a second device
        self.assertTrue(self.alive(laptop.token) and self.alive(phone.token))
        before = self.one('SELECT COUNT(*) FROM revoked_tokens')[0]
        self.assertTrue(self.everywhere(laptop.user_id))
        self.assertFalse(self.alive(laptop.token))
        self.assertFalse(self.alive(phone.token))
        self.assertEqual(self.one('SELECT COUNT(*) FROM revoked_tokens')[0], before)  # no list of sessions is kept

    def test_other_people_stay_signed_in(self):
        mine = self.sign_in()
        theirs_phone = f'+2507883{self.n:05d}'
        self.request(phone=theirs_phone)
        theirs = self.verify(self.sender.last_code(theirs_phone), phone=theirs_phone)
        self.everywhere(mine.user_id)
        self.assertFalse(self.alive(mine.token))
        self.assertTrue(self.alive(theirs.token))
        self.assertEqual(self.generation(theirs.user_id), 0)

    def test_signing_in_again_works_straight_away_even_at_the_same_second(self):
        old = self.sign_in()
        self.everywhere(old.user_id)
        fresh = self.sign_in()  # same clock reading as the sign-out
        self.assertEqual(fresh.user_id, old.user_id)
        self.assertTrue(self.alive(fresh.token))
        self.assertFalse(self.alive(old.token))

    def test_each_time_it_ends_whatever_was_signed_in_before(self):
        first = self.sign_in()
        self.everywhere(first.user_id)
        second = self.sign_in()
        self.everywhere(second.user_id)
        third = self.sign_in()
        self.assertEqual([self.alive(t.token) for t in (first, second, third)], [False, False, True])
        self.assertEqual(self.generation(first.user_id), 2)

    def test_it_says_whether_there_was_a_person_to_sign_out(self):
        self.assertFalse(self.everywhere('no-such-user'))
        self.assertEqual(self.one("SELECT COUNT(*) FROM users WHERE id='no-such-user'")[0], 0)
        self.assertTrue(self.everywhere(self.sign_in().user_id))

    def test_a_token_must_belong_to_the_current_generation(self):
        result = self.sign_in()
        self.assertTrue(self.alive(self.svc.create_token(result.user_id, NOW, generation=0)))
        self.assertFalse(self.alive(self.svc.create_token(result.user_id, NOW, generation=1)))  # not issued yet
        self.everywhere(result.user_id)
        self.assertFalse(self.alive(self.svc.create_token(result.user_id, NOW, generation=0)))
        self.assertTrue(self.alive(self.svc.create_token(result.user_id, NOW, generation=1)))

    def test_the_signed_in_user_still_looks_the_same(self):
        result = self.sign_in()
        with self.engine.begin() as c:
            self.assertEqual(sorted(self.svc.authenticate(c, result.token, NOW)), ['id', 'phone', 'role'])

    def test_the_database_refuses_a_negative_generation(self):
        result = self.sign_in()
        with self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
            c.execute(sa.text('UPDATE users SET session_generation = -1 WHERE id = :u'), {'u': result.user_id})

    # --- schema ---------------------------------------------------------------
    def test_schema_refuses_bad_phone_numbers(self):
        for bad in ('0788123456', '+254788123456', '+25068812345', 'x'):
            with self.subTest(bad=bad), self.assertRaises(sa.exc.IntegrityError):
                with self.engine.begin() as c:
                    c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i,'customer',:p)"),
                              {'i': 'bad-' + bad, 'p': bad})

    def test_phone_numbers_are_unique(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('dup-1','customer',:p)"),
                      {'p': self.phone})
        with self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('dup-2','customer',:p)"),
                      {'p': self.phone})

    def test_users_without_phones_are_still_allowed(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES ('nophone-1','customer'),"
                              "('nophone-2','customer')"))


if __name__ == '__main__':
    unittest.main()
