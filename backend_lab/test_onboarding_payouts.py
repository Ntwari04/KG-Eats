"""Restaurants applying to join (app/onboarding.py, migration 0025). Pure checks always run; the rest need Postgres like the page tests.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import onboarding  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app.api import create_app
except ImportError:
    sa = None


class PureTests(unittest.TestCase):
    def test_the_commission_suggestion_and_ceiling_come_from_config(self):
        cfg = onboarding.load_onboarding_config()
        self.assertEqual((cfg.default_commission_bps, cfg.max_commission_bps), (1500, 5000))
        with self.assertRaises(ValueError):
            onboarding.OnboardingConfig(default_commission_bps=6000, max_commission_bps=5000)

    def test_a_commission_is_typed_as_a_percentage(self):
        cfg = onboarding.load_onboarding_config()
        for raw, bps in (('15', 1500), ('12.5', 1250), ('0', 0), ('7.25', 725), (' 20 ', 2000), ('50', 5000)):
            self.assertEqual(onboarding.parse_percent(raw, cfg), bps, raw)
        for bad in ('', 'abc', '-5', '15%', '1.234', '50.01', '1e3', '١٥'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                onboarding.parse_percent(bad, cfg)
        self.assertEqual(onboarding.percent_text(1250), '12.5%')

@unittest.skipUnless(READY, SKIP)
class OnboardingTests(PageHarness, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sites = {s: create_app(cls.engine, cls.auth, lambda: NOW, provider=cls.provider, simulated_payments=True,
                                   surface=s, restaurant_site_url='https://restaurants.example')
                     for s in ('customer', 'restaurant', 'admin')}

    def signed_in(self, app, phone):
        b = client(app)
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual(r.status_code, 303, r.text)
        b.landed = r.headers['location']
        return b

    def admin_browser(self, app=None):
        b = client(app or self.app)
        b.cookies.set('ke_session' if app is None else 'ke_session_admin', self.known_token('+250788300001'))
        return b

    def apply_form(self, **change):
        form = {'restaurant_name': 'Chez Lando', 'owner_name': 'Aline Uwase', 'payout_phone': '0788 555 111',
                'area': '0', 'lat': '', 'lng': ''}
        form.update(change)
        return form

    def application(self, user_id):
        with self.engine.connect() as c:
            row = c.execute(sa.text('SELECT * FROM restaurant_applications WHERE user_id = :u'),
                            {'u': user_id}).mappings().first()
        return dict(row) if row else None

    def user_id(self, phone):
        return self.one('SELECT id FROM users WHERE phone = :p', p=phone)[0]

    def test_a_stranger_signs_in_on_the_restaurant_site_and_lands_on_the_application(self):
        phone = self.phone()
        b = self.signed_in(self.sites['restaurant'], phone)
        self.assertEqual(b.landed, '/app/restaurant/apply')
        html = b.get('/app/restaurant/apply').text
        form = re.search(r'(?s)<form[^>]*action="/app/restaurant/apply".*?</form>', html).group(0)
        for name in ('restaurant_name', 'owner_name', 'payout_phone'):
            self.assertRegex(form, rf'<input[^>]*name="{name}"[^>]*required')
        self.assertRegex(form, r'<select[^>]*name="area"')
        self.assertIn('Use my current location', form)
        self.assertEqual(self.one('SELECT role FROM users WHERE phone = :p', p=phone)[0], 'customer')
        # an applicant reaches none of the restaurant screens
        self.assertEqual(b.get('/app/restaurant/dashboard').status_code, 403)

    def test_the_application_is_sent_and_shows_as_being_reviewed(self):
        phone = self.phone()
        b = self.signed_in(self.sites['restaurant'], phone)
        r = b.post('/app/restaurant/apply', data=self.apply_form())
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/restaurant/apply'))
        row = self.application(self.user_id(phone))
        self.assertEqual((row['restaurant_name'], row['owner_name'], row['payout_phone'], row['status']),
                         ('Chez Lando', 'Aline Uwase', '+250788555111', 'pending'))
        self.assertIsNotNone(row['lat'])
        self.assertIn('being reviewed', b.get('/app/restaurant/apply').text)
        again = b.post('/app/restaurant/apply', data=self.apply_form(restaurant_name='Another'))
        self.assertEqual(again.status_code, 409)
        self.assertEqual(self.application(self.user_id(phone))['restaurant_name'], 'Chez Lando')

    def test_a_shared_pin_is_used_when_the_owner_picks_their_current_location(self):
        phone = self.phone()
        b = self.signed_in(self.sites['restaurant'], phone)
        r = b.post('/app/restaurant/apply', data=self.apply_form(area='here', lat='-1.95', lng='30.06'))
        self.assertEqual(r.status_code, 303, r.text)
        row = self.application(self.user_id(phone))
        self.assertEqual((row['lat'], row['lng']), (-1.95, 30.06))

    def test_a_bad_application_shows_the_error_keeps_what_was_typed_and_stores_nothing(self):
        phone = self.phone()
        b = self.signed_in(self.sites['restaurant'], phone)
        for label, change in {'short name': {'restaurant_name': 'x'}, 'no owner': {'owner_name': ' '},
                              'bad phone': {'payout_phone': '12345'}, 'no place': {'area': 'here'},
                              'made-up area': {'area': '999'}, 'long name': {'restaurant_name': 'x' * 61}}.items():
            with self.subTest(label):
                r = b.post('/app/restaurant/apply', data=self.apply_form(**change))
                self.assertEqual(r.status_code, 400, label)
                self.assertIn('class="error"', r.text)
                self.assertIn('Aline Uwase' if label != 'no owner' else 'Chez Lando', r.text)
                self.assertIsNone(self.application(self.user_id(phone)))

    def submitted(self):
        phone = self.phone()
        b = self.signed_in(self.sites['restaurant'], phone)
        self.assertEqual(b.post('/app/restaurant/apply', data=self.apply_form()).status_code, 303)
        return b, self.user_id(phone)

    def test_the_admin_sees_the_application_with_a_commission_field_starting_at_the_config_value(self):
        _, uid = self.submitted()
        html = self.admin_browser().get('/app/admin/restaurants').text
        self.assertIn('Chez Lando', html)
        self.assertIn('Aline Uwase', html)
        form = re.search(rf'(?s)<form[^>]*action="/app/admin/restaurants/{uid}/approve".*?</form>', html).group(0)
        self.assertRegex(form, r'<input[^>]*name="commission"[^>]*value="15"')
        self.assertRegex(html, r'side-link" href="/app/admin/restaurants"')

    def test_approval_creates_the_restaurant_with_the_chosen_commission_and_makes_an_owner(self):
        applicant, uid = self.submitted()
        r = self.admin_browser().post(f'/app/admin/restaurants/{uid}/approve', data={'commission': '12.5'})
        self.assertEqual(r.status_code, 303, r.text)
        row = self.application(uid)
        self.assertEqual(row['status'], 'approved')
        shop = self.one('SELECT owner_id, name, commission_bps, payout_phone, lat FROM restaurants WHERE id = :i',
                        i=row['restaurant_id'])
        self.assertEqual(tuple(shop[:4]), (uid, 'Chez Lando', 1250, '+250788555111'))
        self.assertIsNotNone(shop[4])
        self.assertEqual(self.one('SELECT role FROM users WHERE id = :i', i=uid)[0], 'restaurant')
        event = self.one("SELECT actor_id, event FROM catalog_events WHERE subject_type = 'restaurant' "
                         'AND subject_id = :i', i=row['restaurant_id'])
        self.assertEqual(tuple(event), ('admin-1', 'restaurant_approved'))
        # the owner's same sign-in now opens their dashboard, and the new restaurant has an empty menu to fill
        self.assertEqual(applicant.get('/app/restaurant/dashboard').status_code, 200)
        self.assertIn('Chez Lando', applicant.get('/app/restaurant/menu').text)

    def test_a_commission_above_the_ceiling_or_nonsense_is_refused(self):
        _, uid = self.submitted()
        for bad in ('51', 'abc', ''):
            with self.subTest(bad=bad):
                r = self.admin_browser().post(f'/app/admin/restaurants/{uid}/approve', data={'commission': bad})
                self.assertEqual(r.status_code, 400)
                self.assertIn('class="error"', r.text)
        self.assertEqual(self.application(uid)['status'], 'pending')

    def test_a_rejection_needs_a_reason_and_the_owner_can_fix_it_and_apply_again(self):
        applicant, uid = self.submitted()
        admin = self.admin_browser()
        self.assertEqual(admin.post(f'/app/admin/restaurants/{uid}/reject', data={'reason': ' '}).status_code, 400)
        r = admin.post(f'/app/admin/restaurants/{uid}/reject', data={'reason': 'We could not find this address.'})
        self.assertEqual(r.status_code, 303)
        html = applicant.get('/app/restaurant/apply').text
        self.assertIn('was not approved', html)
        self.assertIn('We could not find this address.', html)
        self.assertEqual(applicant.post('/app/restaurant/apply', data=self.apply_form(area='1')).status_code, 303)
        self.assertEqual(self.application(uid)['status'], 'pending')
        self.assertIsNone(self.application(uid)['decision_reason'])
        # deciding twice is refused
        admin.post(f'/app/admin/restaurants/{uid}/approve', data={'commission': '15'})
        self.assertEqual(admin.post(f'/app/admin/restaurants/{uid}/approve', data={'commission': '15'}).status_code, 409)

    def test_only_an_admin_decides(self):
        applicant, uid = self.submitted()
        owner = client(self.app)
        owner.cookies.set('ke_session', self.known_token('+250788300002'))
        for b in (owner, self.browser()):
            self.assertEqual(b.post(f'/app/admin/restaurants/{uid}/approve', data={'commission': '15'}).status_code, 403)
        self.assertEqual(self.admin_browser().post('/app/admin/restaurants/nobody/approve',
                                                   data={'commission': '15'}).status_code, 404)
        self.assertEqual(self.application(uid)['status'], 'pending')

    def test_the_customer_site_has_an_add_your_restaurant_door(self):
        html = client(self.sites['customer']).get('/app/sign-in').text
        self.assertIn('href="https://restaurants.example/app/sign-in"', html)
        self.assertIn('Add your restaurant', html)
        self.assertIn('href="/app/restaurant/apply"', client(self.app).get('/app/welcome').text)
        bare = create_app(self.engine, self.auth, lambda: NOW, surface='customer')
        self.assertNotIn('Add your restaurant', client(bare).get('/app/sign-in').text)  # no address, no door

    def test_the_admin_site_still_makes_no_accounts(self):
        phone = self.phone()
        r = client(self.sites['admin']).post('/auth/request-code', json={'phone': phone})
        self.assertNotIn(phone, [p for p, _ in self.sender.sent])
        self.assertIsNone(self.known_token(phone), r.text)


if __name__ == '__main__':
    unittest.main()
