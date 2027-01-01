"""The customer app's Register screen collects the name and email before the code; POST /me/start saves them for a
brand-new account, with the same one-time claim that opens the website's setup screen."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_web import PageHarness, READY, SKIP, client  # noqa: E402


@unittest.skipUnless(READY, SKIP)
class AppRegisterTests(PageHarness, unittest.TestCase):
    def sign_in(self):
        phone = self.phone()
        api = client(self.app)
        api.post('/auth/request-code', json={'phone': phone})
        data = api.post('/auth/verify', json={'phone': phone, 'code': self.sender.last(phone)}).json()
        return phone, data['token'], data.get('start')

    def saved(self, phone):
        return tuple(self.one('SELECT full_name, email FROM users WHERE phone = :p', p=phone))

    def send(self, token, **body):
        return self.api(token, 'POST', '/me/start', json=body)

    def test_a_new_customer_s_name_and_email_are_saved(self):
        phone, token, start = self.sign_in()
        r = self.send(token, start=start, full_name=' Aline Uwase ', email='Aline@example.test')
        self.assertEqual(r.status_code, 204, r.text)
        self.assertEqual(self.saved(phone), ('Aline Uwase', 'aline@example.test'))

    def test_the_email_is_optional(self):
        phone, token, start = self.sign_in()
        self.assertEqual(self.send(token, start=start, full_name='Aline').status_code, 204)
        self.assertEqual(self.saved(phone), ('Aline', None))

    def test_a_bad_email_is_explained_and_saves_nothing(self):
        phone, token, start = self.sign_in()
        r = self.send(token, start=start, full_name='Aline', email='nope')
        self.assertEqual(r.status_code, 400)
        self.assertIn('name@example.com', r.json()['detail'])
        self.assertEqual(self.saved(phone), (None, None))

    def test_only_with_this_account_s_own_claim(self):
        # saving here skips the SMS code that editing a profile asks for
        phone, token, _ = self.sign_in()
        _, _, other = self.sign_in()
        for claim in ('nonsense', other):
            self.assertEqual(self.send(token, start=claim, full_name='Someone Else').status_code, 403)
        self.assertEqual(self.saved(phone), (None, None))


if __name__ == '__main__':
    unittest.main()
