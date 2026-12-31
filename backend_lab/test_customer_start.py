"""A new customer's one-time step: name, email, date of birth and gender, all optional, or skip."""
import html
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

PAGE = '/app/start'


@unittest.skipUnless(READY, SKIP)
class CustomerStartTests(PageHarness, unittest.TestCase):
    def sql(self, sql, **kw):
        with self.engine.begin() as c:
            c.execute(sa.text(sql), kw)

    def sign_in(self, phone):
        b = client(self.app)
        b.post('/app/sign-in', data={'phone': phone})
        return b, b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})

    def new(self):
        phone = self.phone()
        b, r = self.sign_in(phone)
        return b, r, phone

    def saved(self, phone):
        return tuple(self.one('SELECT full_name, email, date_of_birth, gender FROM users WHERE phone = :p', p=phone))

    def test_a_new_customer_is_asked_once(self):
        b, r, phone = self.new()
        self.assertEqual((r.status_code, r.headers['location']), (303, PAGE))
        page = html.unescape(b.get(PAGE).text)
        for words in ('Tell us about you', 'name="full_name"', 'name="email"', 'name="date_of_birth"',
                      'name="gender"', 'Skip for now'):
            self.assertIn(words, page)
        _, again = self.sign_in(phone)
        self.assertEqual(again.headers['location'], '/app/')

    def test_what_they_type_is_saved_and_everything_is_optional(self):
        b, _, phone = self.new()
        r = b.post(PAGE, data={'full_name': ' Aline Uwase ', 'email': 'aline@example.test'})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/'))
        self.assertEqual(self.saved(phone), ('Aline Uwase', 'aline@example.test', None, None))
        b, _, phone = self.new()
        self.assertEqual(b.post(PAGE, data={}).headers['location'], '/app/')
        self.assertEqual(self.saved(phone), (None, None, None, None))

    def test_a_bad_answer_is_explained_and_saves_nothing(self):
        b, _, phone = self.new()
        r = b.post(PAGE, data={'full_name': 'Aline', 'email': 'nope', 'date_of_birth': '2025-01-01'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('name@example.com', r.text)
        self.assertIn('value="Aline"', r.text)
        self.assertEqual(self.saved(phone), (None, None, None, None))

    def test_only_right_after_a_first_sign_in_because_it_skips_the_edit_code(self):
        phone = self.phone()
        first, _ = self.sign_in(phone)
        first.post(PAGE, data={})
        self.assertEqual(first.post(PAGE, data={'full_name': 'Someone Else'}).status_code, 303)
        later, _ = self.sign_in(phone)  # an existing account, however it got its session
        for r in (later.get(PAGE), later.post(PAGE, data={'email': 'thief@example.test'})):
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/'))
        self.assertEqual(self.saved(phone), (None, None, None, None))

    def api_sign_in(self, phone):
        api = client(self.app)
        api.post('/auth/request-code', json={'phone': phone})
        return api.post('/auth/verify', json={'phone': phone, 'code': self.sender.last(phone)}).json()

    def test_the_customer_app_can_open_the_same_screen_after_a_first_sign_in(self):
        phone = self.phone()
        first = self.api_sign_in(phone)
        page = client(self.app)
        page.cookies.set('ke_session', first['token'])  # what the app's web view is given
        page.cookies.set('ke_start', first['start'])
        r = page.get(PAGE)
        self.assertEqual(r.status_code, 200)
        self.assertIn('name="full_name"', r.text)
        self.assertNotIn('start', self.api_sign_in(phone))  # asked once only

    def test_the_privacy_notice_names_the_cookie_it_uses(self):
        self.assertIn('<code>ke_start</code>', client(self.app).get('/app/privacy').text)

    def test_with_email_on_they_go_on_to_confirm_it(self):
        self.app.state.mail = type('M', (), {'send': lambda *a: None})()
        self.addCleanup(setattr, self.app.state, 'mail', None)
        b, _, _ = self.new()
        r = b.post(PAGE, data={'email': 'new.one@example.test'})
        self.assertEqual(r.headers['location'], '/app/more/personal/email')
        self.assertEqual(b.get(r.headers['location']).status_code, 200)


if __name__ == '__main__':
    unittest.main()
