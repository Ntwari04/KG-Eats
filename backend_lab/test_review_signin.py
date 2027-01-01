"""Sign-in for app store reviewers (app/auth.py): one or two chosen numbers get a fixed code and no SMS.

Off unless both KE_REVIEW_PHONES and KE_REVIEW_CODE are set. Only for customer and courier accounts, and a day's
wrong tries are capped, because the code never changes. The config checks always run; the rest need Postgres.
"""
import sys
import unittest
import uuid
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import auth  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

CODE = '730519'
ENV = {'KE_REVIEW_PHONES': '0788000900, +250 788 000 901', 'KE_REVIEW_CODE': CODE}


class ConfigTests(unittest.TestCase):
    def test_off_unless_both_are_set(self):
        self.assertIsNone(auth.load_review_access({}))
        for half in ('KE_REVIEW_PHONES', 'KE_REVIEW_CODE'):
            with self.subTest(only=half), self.assertRaises(ValueError):
                auth.load_review_access({half: ENV[half]})
        access = auth.load_review_access(ENV)
        self.assertEqual(access.phones, frozenset({'+250788000900', '+250788000901'}))

    def test_bad_numbers_and_guessable_codes_are_refused_without_repeating_them(self):
        bad = [('0788000900', c) for c in ('12345', '1234567', 'abcdef', '000000', '777777', '123456', '654321')]
        bad += [('12345', CODE), ('0788000900,0788000901,0788000902', CODE), (' , ', CODE)]
        for phones, code in bad:
            with self.subTest(phones=phones, code=code), self.assertRaises(ValueError) as caught:
                auth.load_review_access({'KE_REVIEW_PHONES': phones, 'KE_REVIEW_CODE': code})
            self.assertNotIn(code, str(caught.exception))
        self.assertNotIn(CODE, repr(auth.load_review_access(ENV)))


@unittest.skipUnless(READY, SKIP)
class ReviewSignInTests(PageHarness, unittest.TestCase):
    def setUp(self):
        self.a, self.b = self.phone(), self.phone()  # the two review numbers: new ones, as the trail is append-only
        self.sms = auth.SimulatedCodeSender()
        self.secret = b'review-test-secret-32-bytes-long!!'
        review = auth.load_review_access({'KE_REVIEW_PHONES': f'{self.a},{self.b}', 'KE_REVIEW_CODE': CODE})
        self.service = auth.AuthService(auth.load_auth_config(), self.secret, self.sms, review=review)

    def ask(self, phone, now=NOW, service=None):
        with self.engine.begin() as c:
            (service or self.service).request_code(c, phone, now)

    def try_code(self, phone, code, now=NOW, service=None):
        with self.engine.begin() as c:
            return (service or self.service).verify_code(c, phone, code, now)

    def account(self, phone, role):
        with self.engine.begin() as c:
            c.execute(sa.text('INSERT INTO users (id, role, phone) VALUES (:i, :r, :p)'),
                      {'i': 'u-' + uuid.uuid4().hex, 'r': role, 'p': phone})

    def test_a_review_number_signs_in_with_the_fixed_code_and_no_sms(self):
        self.ask(self.a)
        self.assertEqual(self.sms.sent, [])
        self.assertFalse(self.try_code(self.a, '000111').ok)
        self.assertTrue(self.try_code(self.a, CODE).ok)
        self.ask(self.a, NOW + timedelta(hours=2))  # and again next time
        self.assertTrue(self.try_code(self.a, CODE, NOW + timedelta(hours=2)).ok)

    def test_the_code_works_for_no_other_number_and_only_after_asking_for_it(self):
        self.assertFalse(self.try_code(self.a, CODE).ok)
        other = self.phone()
        self.ask(other)
        [(phone, sent)] = self.sms.sent
        self.assertEqual(phone, other)
        if sent != CODE:
            self.assertFalse(self.try_code(other, CODE).ok)

    def test_admin_and_restaurant_accounts_never_get_it(self):
        for phone, role in ((self.a, 'admin'), (self.b, 'restaurant')):
            with self.subTest(role=role):
                self.account(phone, role)
                self.sms.sent.clear()
                self.ask(phone)
                self.assertEqual([p for p, _ in self.sms.sent], [phone])  # a random code by SMS, as for anyone
                if self.sms.sent[0][1] != CODE:
                    self.assertFalse(self.try_code(phone, CODE).ok)

    def test_a_courier_account_does(self):
        self.account(self.b, 'courier')
        self.ask(self.b)
        self.assertEqual(self.sms.sent, [])
        self.assertTrue(self.try_code(self.b, CODE).ok)

    def test_guessing_stops_for_the_day_after_twenty_wrong_codes(self):
        wrong = 0
        for hour in range(4):
            now = NOW + timedelta(hours=2 * hour)
            self.ask(self.a, now)
            for _ in range(5):
                wrong += not self.try_code(self.a, '000111', now).ok
        self.assertEqual(wrong, 20)
        with self.assertRaises(auth.RateLimited):
            self.ask(self.a, NOW + timedelta(hours=9))
        self.ask(self.a, NOW + timedelta(hours=31))  # the next day it works again
        self.assertTrue(self.try_code(self.a, CODE, NOW + timedelta(hours=31)).ok)

    def test_the_apps_sign_in_through_the_api_the_same_way(self):
        from app.api import create_app
        api = client(create_app(self.engine, self.service, lambda: NOW))
        self.assertEqual(api.post('/auth/request-code', json={'phone': self.a}).status_code, 202)
        r = api.post('/auth/verify', json={'phone': self.a, 'code': CODE})
        self.assertEqual((r.status_code, r.json()['role']), (200, 'customer'))

    def test_without_the_setting_the_number_is_like_any_other(self):
        plain = auth.AuthService(auth.load_auth_config(), self.secret, self.sms)
        self.ask(self.a, service=plain)
        [(_, sent)] = self.sms.sent
        if sent != CODE:
            self.assertFalse(self.try_code(self.a, CODE, service=plain).ok)


if __name__ == '__main__':
    unittest.main()
