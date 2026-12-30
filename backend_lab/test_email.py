"""Email: the SMTP sender, confirming an address, receipts and refund notes, staff alerts and sign-in by email."""
import html
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

from app import mail  # noqa: E402

try:
    import sqlalchemy as sa
    from app import mail_jobs
except ImportError:
    sa = mail_jobs = None

PAGE = '/app/more/personal/email'
SIGN_IN = '/app/sign-in/email'


class Mailbox:
    def __init__(self):
        self.sent, self.broken = [], False

    def send(self, to, subject, body):
        if self.broken:
            raise mail.MailError('The email could not be sent.')
        self.sent.append((to, subject, body))

    def to(self, address):
        return [(s, b) for t, s, b in self.sent if t == address]

    def code(self, address):
        return re.search(r'\b[0-9]{6}\b', self.to(address)[-1][1]).group()


class Server:
    """Stands in for smtplib.SMTP."""
    log = []

    def __init__(self, host, port, timeout=None, context=None):
        self.log.append(('connect', host, port))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.log.append(('starttls', context.check_hostname))

    def login(self, user, password):
        self.log.append(('login', user))

    def send_message(self, message):
        self.log.append(('send', message['To'], message['Subject']))


class SenderTests(unittest.TestCase):
    ENV = {'KE_SMTP_HOST': 'smtp.example.test', 'KE_EMAIL_FROM': 'eats@example.test'}

    def test_unset_means_off_and_a_half_set_one_stops_the_server(self):
        self.assertIsNone(mail.from_env({}))
        for env in ({'KE_EMAIL_FROM': 'a@b.co'}, {'KE_SMTP_HOST': 'h'}, {**self.ENV, 'KE_SMTP_USER': 'u'},
                    {**self.ENV, 'KE_SMTP_SECURITY': 'none'}, {**self.ENV, 'KE_SMTP_PORT': 'x'},
                    {**self.ENV, 'KE_ALERT_EMAIL': 'nobody'}):
            with self.subTest(env), self.assertRaises(ValueError):
                mail.from_env(env)

    def test_it_encrypts_before_logging_in_and_hides_the_password(self):
        Server.log = []
        sender = mail.SmtpSender('h', 587, 'eats@example.test', 'u', 's3cret', factory=Server)
        sender.send('a@example.test', 'Hello', 'Body')
        self.assertEqual([x[0] for x in Server.log], ['connect', 'starttls', 'login', 'send'])
        self.assertTrue(Server.log[1][1])
        self.assertNotIn('s3cret', repr(sender))

    def test_bad_addresses_and_header_injection_are_refused(self):
        sender = mail.SmtpSender('h', 587, 'eats@example.test', factory=Server)
        for to in ('a@b', 'a@example.test\nBcc: x@y.co', 'a@example.test,x@y.co', '', None):
            with self.subTest(to=to), self.assertRaises(ValueError):
                sender.send(to, 'Hello', 'Body')
        with self.assertRaises(ValueError):
            sender.send('a@example.test', 'Hello\nBcc: x@y.co', 'Body')

    def test_a_failure_says_nothing_about_the_address(self):
        def boom(*a, **k):
            raise OSError('cannot reach a@example.test')
        sender = mail.SmtpSender('h', 587, 'eats@example.test', factory=boom)
        with self.assertLogs('kigali_eats') as logs, self.assertRaises(mail.MailError) as caught:
            sender.send('a@example.test', 'Hello', 'Body')
        self.assertNotIn('example.test', str(caught.exception) + ''.join(logs.output))


@unittest.skipUnless(READY, SKIP)
class EmailTests(PageHarness, unittest.TestCase):
    def setUp(self):
        self.box = Mailbox()
        self.app.state.mail = self.box
        self.addCleanup(setattr, self.app.state, 'mail', None)
        self.sql('DELETE FROM email_sent')

    def sql(self, sql, **kw):
        with self.engine.begin() as c:
            r = c.execute(sa.text(sql), kw)
            return r.fetchall() if r.returns_rows else None

    def user(self, b):
        return self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]

    def address(self, b):
        return f'c{b.phone[-6:]}@example.test'

    def with_email(self):
        b = self.browser()
        self.sql('UPDATE users SET email = :e WHERE phone = :p', e=self.address(b), p=b.phone)
        return b

    def step_up(self, b):
        b.post('/app/more/personal/verify/send')
        b.post('/app/more/personal/verify', data={'code': self.sender.last(b.phone)})

    def confirmed(self):
        b = self.with_email()
        self.step_up(b)
        self.assertEqual(b.post(PAGE + '/send').status_code, 200)
        self.assertEqual(b.post(PAGE, data={'code': self.box.code(self.address(b))}).status_code, 303)
        return b

    def verified_at(self, b):
        return self.one('SELECT email_verified_at FROM users WHERE phone = :p', p=b.phone)[0]

    def run_jobs(self, **kw):
        return mail_jobs.run(self.engine, self.box, NOW, **kw)

    # --- confirming ---
    def test_confirming_takes_a_fresh_sms_code_first(self):
        b = self.with_email()
        for r in (b.get(PAGE), b.post(PAGE + '/send'), b.post(PAGE, data={'code': '123456'})):
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/more/personal/verify'))
        self.assertEqual(self.box.sent, [])

    def test_the_code_confirms_and_a_wrong_one_is_counted(self):
        b = self.with_email()
        self.step_up(b)
        b.post(PAGE + '/send')
        right = self.box.code(self.address(b))
        wrong = '000000' if right != '000000' else '111111'
        for _ in range(self.cfg.max_attempts):
            self.assertEqual(b.post(PAGE, data={'code': wrong}).status_code, 401)
        self.assertEqual(b.post(PAGE, data={'code': right}).status_code, 401)  # used up
        self.assertIsNone(self.verified_at(b))

    def test_changing_the_address_unconfirms_it(self):
        b = self.confirmed()
        b.post('/app/more/personal/edit', data={'email': self.address(b).upper(), 'phone': b.phone})
        self.assertIsNotNone(self.verified_at(b))  # only the letter case changed
        b.post('/app/more/personal/edit', data={'email': 'other@example.test', 'phone': b.phone})
        self.assertIsNone(self.verified_at(b))

    def test_an_address_belongs_to_one_account(self):
        first, second = self.confirmed(), self.browser()
        self.sql('UPDATE users SET email = :e WHERE phone = :p', e=self.address(first), p=second.phone)
        self.step_up(second)
        second.post(PAGE + '/send')
        r = second.post(PAGE, data={'code': self.box.code(self.address(first))})
        self.assertEqual(r.status_code, 409)
        self.assertIsNone(self.verified_at(second))

    def test_a_mail_failure_keeps_no_code(self):
        b = self.with_email()
        self.step_up(b)
        self.box.broken = True
        self.assertEqual(b.post(PAGE + '/send').status_code, 503)
        self.assertEqual(self.one('SELECT count(*) FROM email_codes WHERE user_id = :u', u=self.user(b))[0], 0)

    # --- receipts and refunds ---
    def test_a_paid_order_gets_one_receipt_and_only_for_a_confirmed_address(self):
        yes, no = self.confirmed(), self.with_email()
        for b in (yes, no):
            self.pay(b, self.placed_order_id(b))
        before = len(self.box.to(self.address(yes)))
        self.box.broken = True
        self.assertEqual(self.run_jobs(), 0)
        self.box.broken = False
        self.run_jobs()
        self.run_jobs()
        got = self.box.to(self.address(yes))[before:]
        self.assertEqual(len(got), 1)
        self.assertIn('receipt', got[0][0])
        self.assertIn('Total paid', got[0][1])
        self.assertEqual(self.box.to(self.address(no)), [])

    def test_a_recorded_refund_is_emailed_once(self):
        b = self.confirmed()
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        pid = self.one('SELECT id FROM payments WHERE order_id = :o', o=oid)[0]
        self.sql("INSERT INTO refunds (payment_id, order_id, amount_rwf, reason, reference, recorded_by, created_at) "
                 "VALUES (:p, :o, 5000, 'cancelled order', 'REF-1', 'admin-1', :t)", p=pid, o=oid, t=NOW)
        self.run_jobs()
        self.run_jobs()
        self.assertEqual(sum('refund' in s for s, _ in self.box.to(self.address(b))), 1)

    # --- staff alerts ---
    def test_staff_are_told_once_about_a_stopped_sweep_and_a_waiting_refund(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        self.sql("UPDATE orders SET status = 'cancelled', payment_status = 'refund_pending' WHERE id = :o", o=oid)
        self.sql("INSERT INTO job_heartbeats (name, last_run_at, last_error) VALUES ('payment_sweep', :t, NULL) "
                 "ON CONFLICT (name) DO UPDATE SET last_run_at = :t, last_error = NULL", t=NOW - timedelta(hours=1))
        self.run_jobs(alert_to='ops@example.test', stale_minutes=10)
        first = [s for s, _ in self.box.to('ops@example.test')]
        self.run_jobs(alert_to='ops@example.test', stale_minutes=10)
        self.assertEqual(len(self.box.to('ops@example.test')), len(first))
        self.assertTrue(any('sweep has stopped' in s for s in first), first)
        self.assertTrue(any('refund is waiting' in s for s in first), first)
        self.sql('DELETE FROM job_heartbeats')

    # --- signing in by email ---
    def sign_in(self, address, code=None):
        visitor = client(self.app)
        first = visitor.post(SIGN_IN, data={'email': address})
        self.assertEqual(first.status_code, 200)
        return visitor, first

    def test_a_confirmed_customer_signs_in_with_the_emailed_code(self):
        b = self.confirmed()
        visitor, page = self.sign_in(self.address(b))
        self.assertNotIn(b.phone[-6:], page.text.replace(self.address(b), ''))  # the number is not given away
        r = visitor.post('/app/verify', data={'email': self.address(b), 'code': self.box.code(self.address(b))})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(visitor.get('/app/orders').status_code, 200)

    def test_strangers_staff_and_unconfirmed_addresses_look_the_same_and_get_nothing(self):
        unconfirmed = self.with_email()
        self.sql("UPDATE users SET email = 'boss@example.test', email_verified_at = now() WHERE id = 'admin-1'")
        self.addCleanup(self.sql, "UPDATE users SET email = NULL, email_verified_at = NULL WHERE id = 'admin-1'")
        for address in ('nobody@example.test', 'boss@example.test', self.address(unconfirmed)):
            with self.subTest(address):
                visitor, page = self.sign_in(address)
                self.assertIn('a code is on its way', html.unescape(page.text))
                self.assertEqual(self.box.to(address), [])
                r = visitor.post('/app/verify', data={'email': address, 'code': '123456'})
                self.assertEqual(r.status_code, 401)

    def test_too_many_requests_say_nothing_different(self):
        b = self.confirmed()
        for _ in range(self.cfg.max_code_requests_per_hour + 2):
            self.sign_in(self.address(b))

    def test_the_door_is_shut_without_a_mail_server(self):
        self.app.state.mail = None
        visitor = client(self.app)
        self.assertNotIn(SIGN_IN, visitor.get('/app/sign-in').text)
        self.assertEqual(visitor.get(SIGN_IN).status_code, 303)
        self.assertEqual(visitor.post(SIGN_IN, data={'email': 'a@example.test'}).status_code, 303)

    def test_deleting_the_account_removes_the_confirmed_address(self):
        b = self.confirmed()
        uid = self.user(b)
        b.post('/app/more/delete/send')
        self.assertEqual(b.post('/app/more/delete', data={'code': self.sender.last(b.phone)}).status_code, 303)
        self.assertEqual(tuple(self.one('SELECT email, email_verified_at FROM users WHERE id = :u', u=uid)),
                         (None, None))


if __name__ == '__main__':
    unittest.main()
