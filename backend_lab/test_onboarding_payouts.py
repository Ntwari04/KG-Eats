"""Restaurants applying to join (app/onboarding.py, migration 0025) and payouts to restaurants and couriers
(app/payouts.py, migration 0026). Pure checks always run; the rest need Postgres like the page tests.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import onboarding  # noqa: E402
from app.payments.provider import ProviderError, SimulatedProvider  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app import payouts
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

    def test_the_simulated_provider_records_a_payout_and_refuses_nonsense(self):
        p = SimulatedProvider()
        ref = p.disburse('+250788123456', 5000, 'payout-1')
        self.assertTrue(ref.startswith('SIMPAY-'))
        self.assertEqual(p.disbursements, [('+250788123456', 5000, 'payout-1')])
        for phone, amount, reference in (('12', 5000, 'x'), ('+250788123456', 0, 'x'), ('+250788123456', 1.5, 'x'),
                                         ('+250788123456', 100, '')):
            with self.assertRaises(ProviderError):
                p.disburse(phone, amount, reference)


class RefusingProvider(SimulatedProvider):
    def disburse(self, payee_phone, amount_rwf, reference):
        raise ProviderError('The payee number is not registered for mobile money')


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


@unittest.skipUnless(READY, SKIP)
class PayoutTests(PageHarness, unittest.TestCase):
    def delivered_order(self, tip='0'):
        b = self.browser()
        oid = self.placed_order_id(b, tip=tip) if tip != '0' else self.placed_order_id(b)
        self.pay(b, oid)
        owner = self.known_token('+250788300002')
        for step in ('accept', 'preparing', 'ready'):
            self.assertEqual(self.api(owner, 'POST', f'/restaurant/orders/{oid}/{step}').status_code, 200)
        courier = self.courier_token()
        for path in (f'/courier/offers/{oid}/accept', f'/courier/orders/{oid}/picked-up',
                     f'/courier/orders/{oid}/delivered'):
            self.assertEqual(self.api(courier, 'POST', path).status_code, 200, path)
        courier_id = self.api(courier, 'GET', '/me').json()['id']
        return oid, courier_id, courier

    def admin_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        return b

    def owed(self, kind, payee):
        with self.engine.connect() as c:
            return payouts.balance(c, kind, payee)

    def test_what_is_owed_is_the_share_of_delivered_paid_orders(self):
        oid, courier_id, _ = self.delivered_order()
        sub, commission, pay, tip = self.one('SELECT subtotal_rwf, commission_rwf, courier_pay_rwf, tip_rwf '
                                             'FROM orders WHERE id = :i', i=oid)
        before = self.owed('restaurant', 'r1')
        self.assertGreaterEqual(before['owed_rwf'], sub - commission)
        self.assertEqual(self.owed('courier', courier_id),
                         {'earned_rwf': pay + tip, 'paid_rwf': 0, 'pending_rwf': 0, 'owed_rwf': pay + tip})

    def test_paying_sends_everything_owed_once_and_settles_on_the_providers_answer(self):
        _, courier_id, _ = self.delivered_order()
        owed = self.owed('courier', courier_id)['owed_rwf']
        with self.engine.begin() as c:
            p = payouts.pay(c, self.provider, 'admin-1', 'courier', courier_id, NOW)
        self.assertEqual((p['status'], p['amount_rwf'], p['payee_phone']), ('pending', owed, '+250788123456'))
        self.assertIn(('+250788123456', owed, p['id']), self.provider.disbursements)
        self.assertEqual(self.owed('courier', courier_id)['owed_rwf'], 0)
        with self.engine.begin() as c, self.assertRaisesRegex(payouts.PayoutStateError, 'already on its way'):
            payouts.pay(c, self.provider, 'admin-1', 'courier', courier_id, NOW)
        with self.engine.begin() as c:
            payouts.apply_outcome(c, p['id'], 'paid', NOW)
            payouts.apply_outcome(c, p['id'], 'paid', NOW)  # the same answer twice changes nothing
        self.assertEqual(self.owed('courier', courier_id)['paid_rwf'], owed)
        with self.engine.begin() as c, self.assertRaises(payouts.PayoutStateError):
            payouts.apply_outcome(c, p['id'], 'failed', NOW)
        with self.engine.begin() as c, self.assertRaisesRegex(payouts.PayoutStateError, 'Nothing is owed'):
            payouts.pay(c, self.provider, 'admin-1', 'courier', courier_id, NOW)

    def test_a_failed_payout_is_owed_again(self):
        _, courier_id, _ = self.delivered_order()
        owed = self.owed('courier', courier_id)['owed_rwf']
        with self.engine.begin() as c:
            p = payouts.pay(c, self.provider, 'admin-1', 'courier', courier_id, NOW)
            payouts.apply_outcome(c, p['id'], 'failed', NOW, 'Number not registered')
        self.assertEqual(self.owed('courier', courier_id)['owed_rwf'], owed)
        with self.engine.begin() as c:  # and it can be paid again
            self.assertEqual(payouts.pay(c, self.provider, 'admin-1', 'courier', courier_id, NOW)['status'], 'pending')

    def test_a_provider_refusal_is_recorded_as_failed_and_nothing_is_lost(self):
        _, courier_id, _ = self.delivered_order()
        owed = self.owed('courier', courier_id)['owed_rwf']
        with self.engine.begin() as c:
            p = payouts.pay(c, RefusingProvider(), 'admin-1', 'courier', courier_id, NOW)
        self.assertEqual(p['status'], 'failed')
        self.assertIn('not registered', p['failure_reason'])
        self.assertEqual(self.owed('courier', courier_id)['owed_rwf'], owed)

    def test_only_an_admin_pays(self):
        _, courier_id, _ = self.delivered_order()
        with self.engine.begin() as c, self.assertRaises(PermissionError):
            payouts.pay(c, self.provider, 'owner-1', 'courier', courier_id, NOW)
        owner = client(self.app)
        owner.cookies.set('ke_session', self.known_token('+250788300002'))
        self.assertEqual(owner.post('/app/admin/payouts/restaurant/r1').status_code, 403)
        self.assertEqual(self.admin_browser().post('/app/admin/payouts/restaurant/nope').status_code, 404)
        self.assertEqual(self.admin_browser().post('/app/admin/payouts/elephant/r1').status_code, 404)

    def test_the_admin_payouts_page_pays_and_the_demo_confirms(self):
        self.delivered_order()
        admin = self.admin_browser()
        html = admin.get('/app/admin/payouts').text
        self.assertIn('Imizi Kitchen', html)
        self.assertRegex(html, r'side-link" href="/app/admin/payouts"')
        self.assertIn('action="/app/admin/payouts/restaurant/r1"', html)
        owed = self.owed('restaurant', 'r1')['owed_rwf']
        r = admin.post('/app/admin/payouts/restaurant/r1')
        self.assertEqual(r.status_code, 303, r.text)
        html = admin.get('/app/admin/payouts').text
        self.assertIn('On its way', html)
        pid = self.one("SELECT id FROM payouts WHERE restaurant_id = 'r1' AND status = 'pending'")[0]
        self.assertEqual(admin.post(f'/app/admin/payouts/{pid}/demo-paid').status_code, 303)
        self.assertEqual(self.owed('restaurant', 'r1')['owed_rwf'], 0)
        self.assertEqual(self.owed('restaurant', 'r1')['paid_rwf'] >= owed, True)
        self.assertEqual(admin.post('/app/admin/payouts/restaurant/r1').status_code, 409)  # nothing left to pay

    def test_the_restaurant_sees_what_is_owed_and_what_was_paid(self):
        self.delivered_order()
        owner = client(self.app)
        owner.cookies.set('ke_session', self.known_token('+250788300002'))
        html = owner.get('/app/restaurant/payouts').text
        self.assertNotIn('not set up yet', html)
        self.assertIn('Owed to you', html)
        with self.engine.begin() as c:
            p = payouts.pay(c, self.provider, 'admin-1', 'restaurant', 'r1', NOW)
            payouts.apply_outcome(c, p['id'], 'paid', NOW)
        html = owner.get('/app/restaurant/payouts').text
        self.assertIn('Paid out', html)
        self.assertRegex(html, r'(?s)<h3>Payouts</h3>.*Paid')

    def test_the_courier_sees_what_is_owed_and_what_was_paid(self):
        _, courier_id, token = self.delivered_order()
        b = client(self.app)
        b.cookies.set('ke_session', token)
        html = b.get('/app/courier/earnings').text
        self.assertNotIn('not set up yet', html)
        self.assertIn('Owed to you', html)
        with self.engine.begin() as c:
            payouts.pay(c, self.provider, 'admin-1', 'courier', courier_id, NOW)
        self.assertIn('On its way', b.get('/app/courier/earnings').text)

    def test_the_api_lists_balances_and_pays(self):
        _, courier_id, token = self.delivered_order()
        admin = self.api_token('+250788300001')
        listed = self.api(admin, 'GET', '/admin/payouts').json()
        self.assertIn(courier_id, [r['id'] for r in listed['courier']])
        r = self.api(admin, 'POST', f'/admin/payouts/courier/{courier_id}')
        self.assertEqual((r.status_code, r.json()['status']), (201, 'pending'))
        self.assertEqual(self.api(admin, 'POST', f'/admin/payouts/courier/{courier_id}').status_code, 409)
        mine = self.api(token, 'GET', '/courier/payouts').json()
        self.assertEqual(mine['pending_rwf'], r.json()['amount_rwf'])
        owner = self.known_token('+250788300002')
        self.assertIn('restaurants', self.api(owner, 'GET', '/restaurant/payouts').json())


if __name__ == '__main__':
    unittest.main()
