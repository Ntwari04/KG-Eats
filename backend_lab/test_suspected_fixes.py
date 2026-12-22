"""The problems the manual test plan suspected, confirmed and fixed on 22 December 2026. Page tests; they need
Postgres like the other page tests.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import test_web  # noqa: E402  (the module, so its own tests are not collected here again)
from test_documents import PNG  # noqa: E402
from app.payments import service as payments  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

ADMIN, OWNER = '+250788300001', '+250788300002'


@unittest.skipUnless(test_web.READY, test_web.SKIP)
class SuspectedBugTests(test_web.PageHarness, unittest.TestCase):
    courier_browser = test_web.PageTests.courier_browser if test_web.READY else None

    def as_phone(self, phone):
        b = test_web.client(self.app)
        b.cookies.set('ke_session', self.known_token(phone))
        return b

    def sql(self, query, **kw):
        with self.engine.begin() as c:
            result = c.execute(sa.text(query), kw)
            return result.all() if result.returns_rows else None

    def add_address(self, b, label, landmark='', lat='-1.9500', lng='30.0600'):
        r = b.post('/app/more/address/new', data={'label': label, 'landmark': landmark, 'lat': lat, 'lng': lng,
                                                  'area': '', 'make_default': '1'})
        self.assertEqual(r.status_code, 303, r.text)
        return self.sql('SELECT id FROM customer_addresses WHERE label = :l ORDER BY created_at DESC LIMIT 1',
                        l=label)[0][0]

    def photos(self, *kinds, data=PNG):
        return {f'doc_{kind}': ('p.png', data, 'image/png') for kind in kinds}

    def apply(self, b, vehicle='bicycle', kinds=('id', 'selfie'), data=PNG, name='Jean Claude'):
        return b.post('/app/courier/apply', data={'full_name': name, 'vehicle': vehicle, 'payout_phone': '0788123456'},
                      files=self.photos(*kinds, data=data))

    # --- ordering and addresses ------------------------------------------------------------------------------------
    def test_a_short_saved_address_without_a_landmark_can_be_ordered_to(self):
        b = self.browser()
        self.add_address(b, 'Home')
        oid = self.placed_order_id(b, landmark='')
        self.assertEqual(self.sql('SELECT address FROM orders WHERE id = :o', o=oid)[0][0],
                         'Home (pinned location)')

    def test_choosing_an_area_moves_the_map_pin(self):
        b = self.browser()
        page = b.get('/app/more/address/new').text
        self.assertRegex(page, r'<option value="4" data-lat="-?\d+\.\d+" data-lng="\d+\.\d+"[^>]*>Nyamirambo<')
        script = (ROOT / 'app' / 'web' / 'static' / 'address-map.js').read_text(encoding='utf-8')
        self.assertIn('select[name="area"]', script)

    def test_deleting_the_default_address_moves_the_delivery_spot(self):
        b = self.browser()
        self.add_address(b, 'Workplace', lat='-1.9600', lng='30.0900')
        home = self.add_address(b, 'Homeplace')
        b.post(f'/app/more/address/{home}/delete')
        self.assertIn('Workplace', b.cookies.get('ke_loc'))
        self.assertNotIn('Homeplace', b.cookies.get('ke_loc'))

    def test_deleting_the_only_address_forgets_the_delivery_spot(self):
        b = self.browser()
        only = self.add_address(b, 'Onlyplace')
        b.post(f'/app/more/address/{only}/delete')
        self.assertIsNone(b.cookies.get('ke_loc'))

    def test_deleting_another_address_leaves_the_delivery_spot(self):
        b = self.browser()
        other = self.add_address(b, 'Elsewhere', lat='-1.9600', lng='30.0900')
        self.add_address(b, 'Staying')
        b.post(f'/app/more/address/{other}/delete')
        self.assertIn('Staying', b.cookies.get('ke_loc'))

    def test_a_cancelled_order_gets_no_payment_failed_note(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.assertEqual(b.post(f'/app/orders/{oid}/cancel').status_code, 303)
        with self.engine.begin() as conn:
            pid = conn.execute(sa.text('SELECT id FROM payments WHERE order_id = :o'), {'o': oid}).scalar()
            payments.apply_outcome(conn, pid, 'failed', test_web.NOW)
        kinds = self.sql('SELECT n.kind FROM notifications n JOIN orders o ON o.customer_id = n.user_id '
                         'WHERE o.id = :o', o=oid)
        self.assertNotIn(('payment_failed',), kinds)

    def test_the_dish_page_hides_the_rating_until_there_are_enough(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.sql("UPDATE orders SET status = 'delivered' WHERE id = :o", o=oid)
        self.addCleanup(self.sql, "UPDATE restaurants SET rating_tenths = NULL WHERE id = 'r1'")
        self.addCleanup(self.sql, 'DELETE FROM order_reviews WHERE order_id = :o', o=oid)
        self.assertEqual(b.post(f'/app/orders/{oid}/review', data={'stars': '5'}).status_code, 303)
        page = b.get('/app/restaurants/r1/dishes/m1').text
        self.assertNotIn('5.0', page)
        self.assertIn('>New</span>', page)

    # --- courier ---------------------------------------------------------------------------------------------------
    def test_three_large_photos_can_be_sent_together(self):
        b = self.courier_browser(approve=False)
        r = self.apply(b, vehicle='motorbike', kinds=('id', 'selfie', 'licence'), data=PNG + b'\0' * (3 * 1024 * 1024))
        self.assertEqual(r.status_code, 303, r.text[-600:])

    def test_one_photo_over_the_limit_is_still_refused(self):
        b = self.courier_browser(approve=False)
        r = self.apply(b, data=PNG + b'\0' * (9 * 1024 * 1024))
        self.assertEqual(r.status_code, 413)

    def test_the_larger_limit_is_only_for_the_application_form(self):
        b = self.browser()
        r = b.post('/app/cart/add', content=b'x' * (9 * 1024 * 1024),
                   headers={'content-type': 'application/x-www-form-urlencoded'})
        self.assertEqual(r.status_code, 413)

    def test_the_proxy_lets_three_full_size_photos_through(self):
        from app import documents
        limit = re.search(r'max_size (\d+)MB', (ROOT / 'deploy' / 'Caddyfile').read_text(encoding='utf-8'))
        self.assertGreater(int(limit.group(1)) * 1_000_000, 3 * documents.load_documents_config().max_bytes + 64 * 1024)

    def test_a_pending_courier_who_became_an_owner_is_not_approved(self):
        b = self.courier_browser(approve=False)
        self.assertEqual(self.apply(b, name='Two Roles').status_code, 303)
        self.sql("UPDATE users SET role = 'restaurant' WHERE id = :u", u=b.uid)
        r = self.as_phone(ADMIN).post(f'/app/admin/couriers/{b.uid}/approve', data={'reason': ''})
        self.assertEqual(r.status_code, 409)
        self.assertIn('now has a restaurant account', r.text)
        self.assertEqual(self.sql('SELECT status FROM couriers WHERE user_id = :u', u=b.uid)[0][0], 'pending')
        self.assertEqual(self.sql('SELECT count(*) FROM notifications WHERE user_id = :u', u=b.uid)[0][0], 0)

    def test_a_suspended_courier_still_reaches_the_order_they_carry(self):
        b = self.courier_browser()
        customer = self.browser()
        oid = self.placed_order_id(customer)
        self.pay(customer, oid)
        self.sql("UPDATE orders SET status = 'picked_up', courier_id = :c WHERE id = :o", c=b.uid, o=oid)
        self.sql("UPDATE couriers SET status = 'suspended', online = false WHERE user_id = :u", u=b.uid)
        r = b.get('/app/courier/offers')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(f'href="/app/courier/orders/{oid}"', r.text)
        self.assertIn('suspended', r.text)
        self.assertNotIn('action="/app/courier/online"', r.text)
        self.assertNotIn('/accept"', r.text)
        self.sql("UPDATE orders SET status = 'delivered' WHERE id = :o", o=oid)
        self.assertEqual(b.get('/app/courier/offers').status_code, 403)

    def test_the_courier_app_is_told_about_a_delivery_in_hand(self):
        b = self.courier_browser()
        self.assertFalse(self.api(b.token, 'GET', '/courier/online').json()['on_delivery'])
        customer = self.browser()
        oid = self.placed_order_id(customer)
        self.sql("UPDATE orders SET status = 'picked_up', courier_id = :c WHERE id = :o", c=b.uid, o=oid)
        self.assertTrue(self.api(b.token, 'GET', '/courier/online').json()['on_delivery'])

    # --- smaller ---------------------------------------------------------------------------------------------------
    def test_privacy_back_goes_somewhere_that_exists_on_every_site(self):
        from app import surfaces
        template = (ROOT / 'app' / 'web' / 'templates' / 'privacy.html').read_text(encoding='utf-8')
        self.assertIn("'/app/welcome' if surface in ('all', 'customer') else '/app/sign-in'", template)
        for surface in ('restaurant', 'courier', 'admin'):
            self.assertTrue(surfaces.allows(surface, 'GET', '/app/sign-in'))
        self.assertIn('href="/app/welcome">Back</a>', self.browser().get('/app/privacy').text)

    def test_restaurant_order_dates_use_kigali_time(self):
        customer = self.browser()
        oid = self.placed_order_id(customer)
        self.pay(customer, oid)
        self.sql("UPDATE orders SET status = 'delivered', created_at = '2027-03-01 23:30:00+00' WHERE id = :o", o=oid)
        page = self.as_phone(OWNER).get('/app/restaurant/payouts').text
        row = re.search(r'<td>#' + oid[:8] + r'</td>\s*<td>([^<]+)</td>', page)
        self.assertEqual(row.group(1), '02 Mar 2027')

    def test_personal_info_and_addresses_are_in_french_when_french_is_chosen(self):
        b = self.browser()
        self.add_address(b, 'Maison')
        self.add_address(b, 'Bureau')
        self.assertEqual(b.post('/app/more/language', data={'language': 'fr'}).status_code, 303)
        english = ('Overview', 'Edit details', 'Security', 'Full name', 'Phone number', 'Date of birth', 'Not set',
                   'Add new address', 'Make default', '>Delete<', '>Default<', 'Back to addresses', 'Save address',
                   'Search for a place', 'Or choose an area', 'Name this address', 'Landmark or directions',
                   'Use my current location', 'Confirm it', 'Text me a code', 'Sign out everywhere', 'How you sign in')
        for path in ('/app/more/personal', '/app/more/personal/security', '/app/more/personal/verify',
                     '/app/more/address', '/app/more/address/new'):
            page = b.get(path).text
            self.assertEqual([word for word in english if word in page], [], path)
        self.assertIn('Informations personnelles', b.get('/app/more/personal').text)
        # the map's status sentences come from the page, so they follow the language too
        script = (ROOT / 'app' / 'web' / 'static' / 'address-map.js').read_text(encoding='utf-8')
        self.assertNotRegex(script, r"status\.textContent = '")
        for key in re.findall(r'status\.dataset\.(\w+)', script):
            self.assertIn(f' data-{key}="', b.get('/app/more/address/new').text)

    def test_the_date_of_birth_is_written_the_french_way_in_french(self):
        b = self.browser()
        uid = self.sql('SELECT id FROM users WHERE phone = :p', p='+25' + b.phone if b.phone.startswith('0') else b.phone)[0][0]
        self.sql("UPDATE users SET date_of_birth = '1995-03-14' WHERE id = :u", u=uid)
        self.assertIn('14 Mar 1995', b.get('/app/more/personal').text)
        b.post('/app/more/language', data={'language': 'fr'})
        self.assertIn('14/03/1995', b.get('/app/more/personal').text)

    def test_deciding_twice_reads_correctly(self):
        b = self.courier_browser(approve=False)
        self.apply(b, name='Stale Tab')
        admin = self.as_phone(ADMIN)
        admin.post(f'/app/admin/couriers/{b.uid}/approve', data={'reason': ''})
        r = admin.post(f'/app/admin/couriers/{b.uid}/approve', data={'reason': ''})
        self.assertEqual(r.status_code, 409)
        self.assertIn('This application is already approved, so it cannot be changed to approved.', r.text)

    def test_saving_an_empty_price_asks_for_a_price(self):
        r = self.as_phone(OWNER).post('/app/restaurant/menu/m1', data={'price': ''})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Enter a price in RWF.', r.text)
        self.assertNotIn('price_rwf', r.text)


if __name__ == '__main__':
    unittest.main()
