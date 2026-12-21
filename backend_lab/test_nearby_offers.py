"""Offers go to couriers near the restaurant first: an online courier sees a ready order when their last shared
position (from the last 30 minutes) is within the offer radius of the restaurant, nearest first, with how far away
it is. An order nobody near has taken after the "no courier" alert time (operations no_courier_minutes) is offered to
every online courier, so it never waits for want of someone close. The radius is a Settings value (offer_radius_m).
Page tests; they need Postgres like the other page tests.
"""
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import CITY, NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app import kyc, stats
except ImportError:
    sa = None

KM_EAST = 0.009  # about a kilometre of longitude in Kigali


@unittest.skipUnless(READY, SKIP)
class NearbyOfferTests(PageHarness, unittest.TestCase):
    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM courier_positions'))
            c.execute(sa.text('DELETE FROM settings'))
        self.app.state.settings.invalidate()
        self.cfg = stats.load_operations_config()

    def owner_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300002'))
        return b

    def ready_order(self):
        customer = self.browser()
        self.add(customer, 'm1')
        r, _ = self.place(customer)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.pay(customer, oid)
        owner = self.owner_browser()
        for action in ('accept', 'preparing', 'ready'):
            self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/{action}').status_code, 303)
        with self.engine.begin() as c:  # ready just now, on the app's clock
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text("UPDATE order_events SET created_at = :t WHERE order_id = :o AND event = 'ready'"),
                      {'t': NOW, 'o': oid})
        return oid

    def courier(self, km_east=None, minutes_ago=0):
        token = self.courier_token()
        uid = self.api(token, 'GET', '/me').json()['id']
        with self.engine.begin() as c:  # courier_token reports a spot at the restaurant; start from none
            c.execute(sa.text('DELETE FROM courier_positions WHERE courier_id = :c'), {'c': uid})
        if km_east is not None:
            with self.engine.begin() as c:
                c.execute(sa.text(
                    'INSERT INTO courier_positions (courier_id, lat, lng, accuracy_m, recorded_at) '
                    'VALUES (:c, :lat, :lng, 10, :t) ON CONFLICT (courier_id) DO UPDATE SET lat = EXCLUDED.lat, '
                    'lng = EXCLUDED.lng, recorded_at = EXCLUDED.recorded_at'),
                    {'c': uid, 'lat': CITY[0], 'lng': CITY[1] + km_east * KM_EAST,
                     't': NOW - timedelta(minutes=minutes_ago)})
        b = client(self.app)
        b.cookies.set('ke_session', token)
        b.uid = uid
        return b

    def offers(self, courier, cfg=None):
        cfg = cfg or self.cfg
        with self.engine.connect() as c:
            return kyc.list_offers(c, courier.uid, NOW, cfg.offer_radius_m, cfg.no_courier_minutes)

    def waited(self, oid, minutes):
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text("UPDATE order_events SET created_at = :t WHERE order_id = :o AND event = 'ready'"),
                      {'t': NOW - timedelta(minutes=minutes), 'o': oid})

    # --- the window holds at the claim itself, not only on the offers list -----------------------------------
    def owner_of(self, oid):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT courier_id FROM orders WHERE id = :o'), {'o': oid}).scalar()

    def test_a_far_courier_cannot_claim_an_order_that_is_not_offered_to_them_yet(self):
        oid = self.ready_order()
        far, unknown = self.courier(km_east=12), self.courier()
        for who in (far, unknown):
            with self.subTest(who=who.uid):
                r = who.post(f'/app/courier/offers/{oid}/accept')
                self.assertEqual(r.status_code, 409)
                self.assertIsNone(self.owner_of(oid))
                token = who.cookies.get('ke_session')
                self.assertEqual(self.api(token, 'POST', f'/courier/offers/{oid}/accept').status_code, 409)
                self.assertIsNone(self.owner_of(oid))

    def test_a_near_courier_claims_it_and_exactly_one_wins(self):
        oid = self.ready_order()
        near, second = self.courier(km_east=2), self.courier(km_east=1)
        self.assertEqual(near.post(f'/app/courier/offers/{oid}/accept').status_code, 303)
        self.assertEqual(self.owner_of(oid), near.uid)
        self.assertEqual(second.post(f'/app/courier/offers/{oid}/accept').status_code, 409)
        self.assertEqual(self.owner_of(oid), near.uid)

    def test_once_the_order_has_waited_any_online_courier_may_claim_it(self):
        oid = self.ready_order()
        far, unknown = self.courier(km_east=12), self.courier()
        self.waited(oid, self.cfg.no_courier_minutes - 1)
        self.assertEqual(far.post(f'/app/courier/offers/{oid}/accept').status_code, 409)  # one minute short
        self.waited(oid, self.cfg.no_courier_minutes)
        self.assertEqual(unknown.post(f'/app/courier/offers/{oid}/accept').status_code, 303)
        self.assertEqual(self.owner_of(oid), unknown.uid)

    def test_a_widened_order_can_be_claimed_by_a_far_courier_too(self):
        oid = self.ready_order()
        far = self.courier(km_east=12)
        self.waited(oid, self.cfg.no_courier_minutes)
        self.assertEqual(far.post(f'/app/courier/offers/{oid}/accept').status_code, 303)

    def test_the_refusal_says_the_order_is_not_offered_to_them_yet_not_that_it_was_taken(self):
        oid = self.ready_order()
        far = self.courier(km_east=12)
        words = re.sub(r'<[^>]+>', ' ', far.post(f'/app/courier/offers/{oid}/accept').text)
        self.assertIn('not offered to you yet', words)

    def test_the_radius_is_five_km_and_a_setting(self):
        self.assertEqual(self.cfg.offer_radius_m, 5000)
        from app import settings
        self.assertEqual((settings.BY_KEY['operations.offer_radius_m'].lo, settings.BY_KEY['operations.offer_radius_m'].hi),
                         (500, 30000))

    def test_a_courier_near_the_restaurant_sees_the_order_and_how_far_it_is(self):
        oid = self.ready_order()
        near, far = self.courier(km_east=2), self.courier(km_east=12)
        mine = [o for o in self.offers(near) if o['order_id'] == oid]
        self.assertEqual(len(mine), 1)
        self.assertTrue(1800 <= mine[0]['pickup_distance_m'] <= 2200)
        self.assertNotIn(oid, [o['order_id'] for o in self.offers(far)])

    def test_a_courier_with_no_recent_position_waits_for_the_wider_offer(self):
        oid = self.ready_order()
        unknown, old = self.courier(), self.courier(km_east=1, minutes_ago=31)
        for who in (unknown, old):
            self.assertNotIn(oid, [o['order_id'] for o in self.offers(who)])
        self.waited(oid, self.cfg.no_courier_minutes)
        far = self.courier(km_east=12)
        for who in (unknown, old, far):
            with self.subTest(who=who.uid):
                found = [o for o in self.offers(who) if o['order_id'] == oid]
                self.assertEqual(len(found), 1)
                self.assertTrue(found[0]['widened'])

    def test_nearest_restaurant_first(self):
        first, second = self.ready_order(), self.ready_order()
        with self.engine.begin() as c:  # move the second order's pickup closer by giving it its own restaurant spot
            c.execute(sa.text("UPDATE restaurants SET lat = :a, lng = :b WHERE id = 'r9'"),
                      {'a': CITY[0], 'b': CITY[1] + 3 * KM_EAST})
            c.execute(sa.text("UPDATE orders SET restaurant_id = 'r9' WHERE id = :o"), {'o': second})
        try:
            courier = self.courier(km_east=3)
            ids = [o['order_id'] for o in self.offers(courier) if o['order_id'] in (first, second)]
            self.assertEqual(ids, [second, first])
        finally:
            with self.engine.begin() as c:
                c.execute(sa.text("UPDATE orders SET restaurant_id = 'r1' WHERE id = :o"), {'o': second})
                c.execute(sa.text("UPDATE restaurants SET lat = NULL, lng = NULL WHERE id = 'r9'"))

    def test_the_offers_page_says_how_far_and_asks_for_the_location_when_unknown(self):
        oid = self.ready_order()
        near = self.courier(km_east=2)
        page = near.get('/app/courier/offers').text
        self.assertIn(f'/app/courier/offers/{oid}/accept', page)
        self.assertRegex(page, r'[12](\.\d)? km from you')
        unknown = self.courier()
        page = unknown.get('/app/courier/offers').text
        self.assertNotIn(f'/app/courier/offers/{oid}/accept', page)
        self.assertIn('Share your location to see orders near you', page)

    def test_a_smaller_radius_saved_on_the_settings_page_applies_at_once(self):
        oid = self.ready_order()
        courier = self.courier(km_east=2)
        admin = client(self.app)
        admin.cookies.set('ke_session', self.known_token('+250788300001'))
        from app import settings
        store, form = self.app.state.settings, {}
        for s in settings.SETTINGS:
            if s.group == 'operations':
                form[s.key] = settings.form_value(s, getattr(store.current(s.config), s.field))
        form['operations.offer_radius_m'] = '1000'
        form['reason'] = ''
        r = admin.post('/app/admin/settings/operations', data=form)
        self.assertEqual(r.status_code, 303, r.text[:500])
        self.assertNotIn(f'/app/courier/offers/{oid}/accept', courier.get('/app/courier/offers').text)


if __name__ == '__main__':
    unittest.main()
