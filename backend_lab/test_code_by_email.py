"""A sign-in code sent by SMS also goes to the account's email address, when the customer has confirmed it.

Never to an address that is only typed (anyone could claim a number with their own mailbox), never for restaurant,
courier or admin accounts, and never for the codes that guard changes to an account.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None


class Mailbox:
    def __init__(self):
        self.sent = []

    def send(self, to, subject, body):
        self.sent.append((to, subject, body))


@unittest.skipUnless(READY, SKIP)
class CodeByEmailTests(PageHarness, unittest.TestCase):
    def setUp(self):
        self.mail = Mailbox()
        self.app.state.mail = self.mail
        self.addCleanup(setattr, self.app.state, 'mail', None)

    def account(self, role='customer', confirmed=True):
        phone = self.phone()
        email = f'{phone[1:]}@example.test'
        with self.engine.begin() as c:
            c.execute(sa.text('INSERT INTO users (id, role, phone, email, email_verified_at) VALUES (:i, :r, :p, :e, :v)'),
                      {'i': 'u-' + phone[1:], 'r': role, 'p': phone, 'e': email, 'v': NOW if confirmed else None})
        return phone, email

    def by_api(self, phone):
        self.assertEqual(client(self.app).post('/auth/request-code', json={'phone': phone}).status_code, 202)

    def by_web(self, phone):
        self.assertEqual(client(self.app).post('/app/sign-in', data={'phone': phone}).status_code, 200)

    def test_the_same_code_goes_to_a_confirmed_address(self):
        for ask in (self.by_api, self.by_web):
            with self.subTest(ask.__name__):
                phone, email = self.account()
                self.mail.sent.clear()
                ask(phone)
                [(to, _, body)] = self.mail.sent
                self.assertEqual(to, email)
                self.assertIn(self.sender.last(phone), body)  # the SMS still goes, with this code

    def test_nothing_is_emailed_to_anyone_else(self):
        cases = {'not confirmed': self.account(confirmed=False)[0], 'restaurant': self.account('restaurant')[0],
                 'courier': self.account('courier')[0], 'admin': self.account('admin')[0], 'no account': self.phone()}
        for name, phone in cases.items():
            with self.subTest(name):
                self.by_api(phone)
                self.assertTrue(self.sender.last(phone))
                self.assertEqual(self.mail.sent, [])

    def test_a_failing_mail_server_does_not_stop_the_sms(self):
        from app import mail

        def fail(*_):
            raise mail.MailError('The email could not be sent.')

        self.mail.send = fail
        phone, _ = self.account()
        self.by_api(phone)
        self.assertTrue(self.sender.last(phone))

    def test_codes_that_guard_account_changes_stay_on_the_phone(self):
        # whoever only holds the mailbox can sign in, but must not be able to move the account to another number
        phone, _ = self.account()
        b = client(self.app)
        b.post('/app/sign-in', data={'phone': phone})
        b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        self.mail.sent.clear()
        before = self.sender.last(phone)
        self.assertEqual(b.post('/app/more/personal/verify/send').status_code, 200)
        self.assertNotEqual(self.sender.last(phone), before)
        self.assertEqual(self.mail.sent, [])


if __name__ == '__main__':
    unittest.main()
