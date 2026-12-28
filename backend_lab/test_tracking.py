"""Live courier location: the courier's phone sends it; the customer, the restaurant and the admins see it.

Rules these tests pin down:
- One location is kept per courier, the latest, replaced each time. A courier shares it while they are online or
  while they hold a delivery, and not otherwise.
- It goes when the courier goes offline with no delivery, and when the last delivery ends and they are offline.
- The customer sees the courier only once the order is on its way (picked up). The restaurant sees the courier from
  the claim, so the kitchen knows when to hand over. Admins see every online courier and every courier on a delivery.
- Nobody sees a location that belongs to someone else's order, and an old location is shown as old, then dropped.
- Locations are personal data: they are purged after a configured number of hours even if something is left behind.
"""
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import test_web  # noqa: E402  (the module, so its test classes are not collected a second time)
from test_web import NOW, PageHarness, READY, SKIP  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

if READY:
    from app import retention, tracking
    from app.retention import RetentionConfig

KIGALI = (-1.9500, 30.0600)
NEARBY = (-1.9490, 30.0610)
POSITION = '/app/courier/position'


class Fixtures:
    """The fixtures the courier and restaurant page tests use, and a few of our own."""
    courier_browser = test_web.PageTests.courier_browser
    ready_order = test_web.PageTests.ready_order
    owner_browser = test_web.PageTests.owner_browser
    admin_browser = test_web.PageTests.admin_browser
    paid_order = test_web.PageTests.paid_order

    def claimed(self, picked_up=False):
        """(order id, courier browser) with the order claimed, and picked up when asked."""
        oid = self.ready_order()
        courier = self.courier_browser()
        self.assertEqual(courier.post(f'/app/courier/offers/{oid}/accept').status_code, 303)
        if picked_up:
            self.assertEqual(courier.post(f'/app/courier/orders/{oid}/picked-up').status_code, 303)
        return oid, courier

    def send(self, courier, lat=KIGALI[0], lng=KIGALI[1], **extra):
        return courier.post(POSITION, data={'lat': str(lat), 'lng': str(lng), **extra})

    def go_offline(self, courier):
        self.assertEqual(courier.post('/app/courier/online', data={'online': 'off'}).status_code, 303)

    def go_online(self, courier):
        self.assertEqual(courier.post('/app/courier/online', data={'online': 'on'}).status_code, 303)

    def stored(self, courier_id):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT lat, lng, accuracy_m, recorded_at FROM courier_positions '
                                     'WHERE courier_id = :c'), {'c': courier_id}).mappings().first()

    def age(self, courier_id, seconds):
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE courier_positions SET recorded_at = :t WHERE courier_id = :c'),
                      {'t': NOW - timedelta(seconds=seconds), 'c': courier_id})


@unittest.skipUnless(READY, SKIP)
class TrackingTests(Fixtures, PageHarness, unittest.TestCase):
    def customer_of(self, oid):
        """A browser signed in as the customer who placed this order."""
        uid = self.one('SELECT customer_id FROM orders WHERE id=:i', i=oid)[0]
        phone = self.one('SELECT phone FROM users WHERE id=:i', i=uid)[0]
        b = test_web.client(self.app)
        b.cookies.set('ke_session', self.known_token(phone))
        return b

    def feed(self, browser, path):
        r = browser.get(path)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # --- the courier sends a location ------------------------------------------------------------
    def test_an_online_courier_with_no_delivery_can_send_a_location_and_only_the_latest_is_kept(self):
        courier = self.courier_browser()
        r = self.send(courier, accuracy='12')
        self.assertEqual((r.status_code, r.json()), (200, {'ok': True}))
        row = self.stored(courier.uid)
        self.assertEqual((row['lat'], row['lng'], row['accuracy_m']), (KIGALI[0], KIGALI[1], 12))
        self.assertEqual(self.send(courier, lat=NEARBY[0], lng=NEARBY[1]).status_code, 200)
        row = self.stored(courier.uid)
        self.assertEqual((row['lat'], row['lng'], row['accuracy_m']), (NEARBY[0], NEARBY[1], None))
        self.assertEqual(self.one('SELECT COUNT(*) FROM courier_positions WHERE courier_id=:c', c=courier.uid)[0], 1)

    def test_a_courier_on_a_delivery_can_send_even_after_going_offline(self):
        oid, courier = self.claimed()
        self.go_offline(courier)
        self.assertEqual(self.send(courier).status_code, 200)
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        self.assertEqual(self.send(courier).status_code, 200)

    def test_an_offline_courier_with_no_delivery_cannot_send_and_nothing_is_kept(self):
        courier = self.courier_browser()
        self.go_offline(courier)
        r = self.send(courier)
        self.assertEqual(r.status_code, 409)
        self.assertIn('error', r.json())
        self.assertIsNone(self.stored(courier.uid))

    def test_a_suspended_courier_with_no_delivery_cannot_send(self):
        courier = self.courier_browser(located=False)
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE couriers SET online = false, status = 'suspended' WHERE user_id = :u"),
                      {'u': courier.uid})
        self.assertIn(self.send(courier).status_code, (403, 409))
        self.assertIsNone(self.stored(courier.uid))

    def test_someone_who_is_not_an_approved_courier_cannot_send(self):
        applicant = self.courier_browser(approve=False)  # a customer with no approval
        self.assertEqual(self.send(applicant).status_code, 403)
        self.assertIsNone(self.stored(applicant.uid))

    def test_values_that_are_not_a_real_place_are_refused_and_change_nothing(self):
        courier = self.courier_browser()
        self.assertEqual(self.send(courier).status_code, 200)
        bad = [('91', '30'), ('-91', '30'), ('0', '181'), ('0', '-181'), ('nan', '30'), ('30', 'inf'), ('abc', '1'),
               ('', ''), ('1e999', '1'), ('1,5', '2'), (' ', '2'), ('1' * 400, '2')]
        for lat, lng in bad:
            with self.subTest(lat=lat[:12], lng=lng[:12]):
                r = self.send(courier, lat=lat, lng=lng)
                self.assertEqual(r.status_code, 400)
                self.assertIn('error', r.json())
        for accuracy in ('-1', '100001', 'x', '1.5', '9' * 30):
            with self.subTest(accuracy=accuracy):
                self.assertEqual(self.send(courier, accuracy=accuracy).status_code, 400)
        row = self.stored(courier.uid)
        self.assertEqual((row['lat'], row['lng']), KIGALI)

    def test_a_missing_field_is_refused(self):
        courier = self.courier_browser()
        self.assertEqual(courier.post(POSITION, data={'lat': '1'}).status_code, 400)
        self.assertEqual(courier.post(POSITION).status_code, 400)

    def test_a_location_posted_from_another_site_is_refused(self):
        courier = self.courier_browser(located=False)
        r = courier.post(POSITION, data={'lat': '1', 'lng': '2'}, headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(self.stored(courier.uid))

    def test_nobody_but_a_courier_can_send(self):
        oid, courier = self.claimed()
        self.assertEqual(self.send(self.customer_of(oid)).status_code, 403)
        self.assertEqual(self.send(self.owner_browser()).status_code, 403)
        self.assertEqual(self.send(self.admin_browser()).status_code, 403)
        anonymous = test_web.client(self.app)
        self.assertIn(self.send(anonymous).status_code, (303, 401))

    # --- when the location goes ------------------------------------------------------------------
    def test_going_offline_removes_the_location_unless_a_delivery_is_in_progress(self):
        idle = self.courier_browser()
        self.send(idle)
        self.go_offline(idle)
        self.assertIsNone(self.stored(idle.uid))
        oid, busy = self.claimed()
        self.send(busy)
        self.go_offline(busy)
        self.assertIsNotNone(self.stored(busy.uid))  # still carrying an order

    def test_a_delivery_that_ends_removes_the_location_only_if_the_courier_is_offline(self):
        oid, courier = self.claimed(picked_up=True)
        self.send(courier)
        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/delivered').status_code, 303)
        self.assertIsNotNone(self.stored(courier.uid))  # still online: waiting for the next order
        oid2, courier2 = self.claimed(picked_up=True)
        self.send(courier2)
        self.go_offline(courier2)
        courier2.post(f'/app/courier/orders/{oid2}/delivered')
        self.assertIsNone(self.stored(courier2.uid))

    def test_after_the_last_delivery_an_offline_courier_can_no_longer_send(self):
        oid, courier = self.claimed(picked_up=True)
        self.go_offline(courier)
        courier.post(f'/app/courier/orders/{oid}/delivered')
        self.assertEqual(self.send(courier).status_code, 409)
        self.assertIsNone(self.stored(courier.uid))

    # --- who sees the courier --------------------------------------------------------------------
    def test_the_customer_sees_the_courier_only_once_the_order_is_on_its_way(self):
        oid, courier = self.claimed()
        customer = self.customer_of(oid)
        self.send(courier)
        waiting = self.feed(customer, f'/app/orders/{oid}/courier-position')
        self.assertEqual(waiting['status'], 'ready')
        self.assertEqual(waiting['couriers'], [])
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        self.send(courier, lat=NEARBY[0], lng=NEARBY[1])
        on_way = self.feed(customer, f'/app/orders/{oid}/courier-position')
        self.assertEqual(on_way['status'], 'picked_up')
        self.assertEqual(len(on_way['couriers']), 1)
        c = on_way['couriers'][0]
        self.assertEqual((c['lat'], c['lng'], c['stale']), (NEARBY[0], NEARBY[1], False))
        self.assertEqual(c['label'], 'Your courier')
        self.assertLessEqual(c['age_s'], 1)

    def test_the_customer_feed_names_the_courier_by_nothing_but_the_role(self):
        oid, courier = self.claimed(picked_up=True)
        self.send(courier)
        raw = self.customer_of(oid).get(f'/app/orders/{oid}/courier-position').text
        self.assertNotIn('Jean Claude', raw)
        self.assertNotIn(courier.uid, raw)
        self.assertNotIn('courier_id', raw)

    def test_a_customer_never_sees_the_location_of_a_courier_on_someone_elses_order(self):
        oid, courier = self.claimed(picked_up=True)
        other_oid, other_courier = self.claimed(picked_up=True)
        self.send(courier, lat=KIGALI[0], lng=KIGALI[1])
        self.send(other_courier, lat=NEARBY[0], lng=NEARBY[1])
        mine = self.feed(self.customer_of(oid), f'/app/orders/{oid}/courier-position')['couriers']
        self.assertEqual([(c['lat'], c['lng']) for c in mine], [KIGALI])

    def test_the_feed_carries_the_pins_the_map_needs(self):
        oid, courier = self.claimed(picked_up=True)
        pins = self.feed(self.customer_of(oid), f'/app/orders/{oid}/courier-position')['pins']
        kinds = {p['kind']: p for p in pins}
        self.assertEqual(set(kinds), {'shop', 'home'})
        for kind, place in (('shop', test_web.CITY), ('home', test_web.NEAR)):
            self.assertAlmostEqual(kinds[kind]['lat'], place[0], places=5)
            self.assertAlmostEqual(kinds[kind]['lng'], place[1], places=5)
        self.assertEqual(kinds['shop']['label'], 'Imizi Kitchen')

    def test_a_pin_without_a_known_place_is_left_out(self):
        oid, courier = self.claimed(picked_up=True)
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE orders SET dropoff_lat = NULL, dropoff_lng = NULL WHERE id = :o'), {'o': oid})
        pins = self.feed(self.customer_of(oid), f'/app/orders/{oid}/courier-position')['pins']
        self.assertEqual([p['kind'] for p in pins], ['shop'])

    def test_another_customer_cannot_read_the_feed(self):
        oid, courier = self.claimed(picked_up=True)
        self.send(courier)
        stranger = self.browser()
        self.assertEqual(stranger.get(f'/app/orders/{oid}/courier-position').status_code, 404)
        self.assertEqual(stranger.get('/app/orders/no-such-order/courier-position').status_code, 404)

    def test_the_restaurant_sees_the_courier_from_the_claim(self):
        oid = self.ready_order()
        courier = self.courier_browser()
        self.send(courier)  # sent while waiting, before taking the order
        owner = self.owner_browser()
        self.assertEqual(self.feed(owner, f'/app/restaurant/orders/{oid}/courier-position')['couriers'], [])
        courier.post(f'/app/courier/offers/{oid}/accept')
        seen = self.feed(owner, f'/app/restaurant/orders/{oid}/courier-position')
        self.assertEqual(seen['status'], 'ready')
        self.assertEqual([(c['lat'], c['lng']) for c in seen['couriers']], [KIGALI])
        self.assertEqual(seen['couriers'][0]['label'], 'Courier')

    def test_nobody_sees_the_courier_of_an_order_that_is_over_even_if_the_courier_is_still_online(self):
        oid, courier = self.claimed(picked_up=True)
        self.send(courier)
        owner, customer = self.owner_browser(), self.customer_of(oid)
        feed_paths = ((owner, f'/app/restaurant/orders/{oid}/courier-position'),
                      (customer, f'/app/orders/{oid}/courier-position'))
        self.assertEqual(len(self.feed(owner, feed_paths[0][1])['couriers']), 1)
        courier.post(f'/app/courier/orders/{oid}/delivered')
        self.assertIsNotNone(self.stored(courier.uid))  # still online, so the row is still there
        for who, path in feed_paths:
            with self.subTest(path=path):
                seen = self.feed(who, path)
                self.assertEqual(seen['status'], 'delivered')
                self.assertEqual(seen['couriers'], [])

    def test_a_restaurant_cannot_see_another_restaurants_courier(self):
        oid, courier = self.claimed()
        self.send(courier)
        other_owner = test_web.client(self.app)
        other_owner.cookies.set('ke_session', self.known_token('+250788300003'))
        self.assertEqual(other_owner.get(f'/app/restaurant/orders/{oid}/courier-position').status_code, 404)
        self.assertEqual(other_owner.get(f'/app/restaurant/orders/{oid}/courier').status_code, 404)

    def test_the_restaurant_board_links_to_the_courier_once_one_has_claimed_the_order(self):
        oid = self.ready_order()
        owner = self.owner_browser()
        self.assertNotIn(f'/app/restaurant/orders/{oid}/courier"', owner.get('/app/restaurant/orders').text)
        courier = self.courier_browser()
        courier.post(f'/app/courier/offers/{oid}/accept')
        board = owner.get('/app/restaurant/orders').text
        self.assertIn(f'href="/app/restaurant/orders/{oid}/courier"', board)
        self.assertIn('Track courier', board)

    def test_the_restaurant_courier_page_has_a_map_that_reads_its_own_feed(self):
        oid, courier = self.claimed()
        page = self.owner_browser().get(f'/app/restaurant/orders/{oid}/courier')
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'data-feed="/app/restaurant/orders/{oid}/courier-position"', page.text)
        self.assertIn('/app/static/vendor/leaflet/leaflet.js', page.text)
        self.assertIn('/app/static/tracking-map.js', page.text)
        self.assertIn(f'Courier for order #{oid[:8]}', page.text)

    def courier_entry(self, feed, courier):
        (mine,) = [c for c in feed['couriers'] if c['id'] == courier.uid[:8]]
        return mine

    def test_admins_see_every_online_courier_and_every_courier_on_a_delivery(self):
        idle = self.courier_browser()
        self.send(idle, lat=NEARBY[0], lng=NEARBY[1])
        first, on_way = self.claimed(picked_up=True)
        self.send(on_way, lat=KIGALI[0], lng=KIGALI[1])
        feed = self.feed(self.admin_browser(), '/app/admin/map/positions')
        waiting = self.courier_entry(feed, idle)
        self.assertEqual((waiting['lat'], waiting['status'], waiting['order']), (NEARBY[0], 'available', None))
        self.assertEqual(waiting['label'], 'Jean Claude')
        self.assertIsNone(waiting['restaurant'])
        busy = self.courier_entry(feed, on_way)
        self.assertEqual((busy['lat'], busy['status'], busy['order']), (KIGALI[0], 'picked_up', first[:8]))
        self.assertEqual(busy['label'], f'Jean Claude · order #{first[:8]}')
        self.assertEqual(busy['restaurant'], 'Imizi Kitchen')
        self.assertTrue({p['kind'] for p in feed['pins']} >= {'shop', 'home'})

    def test_a_courier_on_a_delivery_stays_on_the_admin_map_after_going_offline(self):
        oid, courier = self.claimed(picked_up=True)
        self.send(courier)
        self.go_offline(courier)
        feed = self.feed(self.admin_browser(), '/app/admin/map/positions')
        self.assertEqual(self.courier_entry(feed, courier)['order'], oid[:8])
        courier.post(f'/app/courier/orders/{oid}/delivered')  # offline and finished: gone
        feed = self.feed(self.admin_browser(), '/app/admin/map/positions')
        self.assertNotIn(courier.uid[:8], [c['id'] for c in feed['couriers']])

    def test_an_offline_courier_with_no_delivery_is_not_on_the_admin_map(self):
        courier = self.courier_browser()
        self.send(courier)
        with self.engine.begin() as c:  # a row left behind, as if the courier had gone offline some other way
            c.execute(sa.text('UPDATE couriers SET online = false WHERE user_id = :u'), {'u': courier.uid})
        feed = self.feed(self.admin_browser(), '/app/admin/map/positions')
        self.assertNotIn(courier.uid[:8], [c['id'] for c in feed['couriers']])

    def test_a_courier_who_has_claimed_an_order_shows_as_going_to_the_restaurant(self):
        oid, courier = self.claimed()
        self.send(courier)
        feed = self.feed(self.admin_browser(), '/app/admin/map/positions')
        self.assertEqual(self.courier_entry(feed, courier)['status'], 'ready')

    def test_the_admin_feed_is_not_cached_and_refuses_everyone_but_admins(self):
        courier = self.courier_browser()
        self.send(courier)
        r = self.admin_browser().get('/app/admin/map/positions')
        self.assertEqual(r.headers['cache-control'], 'no-store')
        self.assertEqual(self.browser().get('/app/admin/map/positions').status_code, 403)

    def test_the_admin_map_page_and_its_tab(self):
        admin = self.admin_browser()
        page = admin.get('/app/admin/map')
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-feed="/app/admin/map/positions"', page.text)
        self.assertIn('/app/static/tracking-map.js', page.text)
        self.assertIn('href="/app/admin/map"', page.text)
        self.assertIn('Courier map', page.text)
        self.assertIn('Active couriers', page.text)
        self.assertIn('aria-current="page"', page.text)
        self.assertIn('href="/app/admin/map"', admin.get('/app/admin/operations').text)  # the tab is on every admin page

    def test_only_admins_see_the_admin_map_and_only_signed_in_people_the_feeds(self):
        oid, courier = self.claimed()
        for who in (self.browser(), courier, self.owner_browser()):
            for path in ('/app/admin/map', '/app/admin/map/positions'):
                with self.subTest(path=path):
                    self.assertEqual(who.get(path).status_code, 403)
        anonymous = test_web.client(self.app)
        for path in (f'/app/orders/{oid}/courier-position', f'/app/restaurant/orders/{oid}/courier-position',
                     '/app/admin/map/positions'):
            with self.subTest(path=path):
                self.assertIn(anonymous.get(path).status_code, (303, 401), path)

    def test_suspending_a_courier_removes_their_location_unless_they_hold_a_delivery(self):
        admin = self.api_token('+250788300001')
        idle = self.courier_browser()
        self.send(idle)
        self.assertEqual(self.api(admin, 'POST', f'/admin/couriers/{idle.uid}/suspend', json={'reason': 'checking'}).status_code, 200)
        self.assertIsNone(self.stored(idle.uid))
        oid, busy = self.claimed(picked_up=True)
        self.send(busy)
        self.assertEqual(self.api(admin, 'POST', f'/admin/couriers/{busy.uid}/suspend', json={'reason': 'checking'}).status_code, 200)
        self.assertIsNotNone(self.stored(busy.uid))  # the picked-up order is still in their hands

    # --- age -------------------------------------------------------------------------------------
    def test_an_old_location_is_shown_as_old_and_a_very_old_one_is_dropped(self):
        oid, courier = self.claimed(picked_up=True)
        customer = self.customer_of(oid)
        self.send(courier)
        feed = f'/app/orders/{oid}/courier-position'
        self.age(courier.uid, 30)
        c = self.feed(customer, feed)['couriers'][0]
        self.assertEqual((c['age_s'], c['stale']), (30, False))
        self.age(courier.uid, tracking.FRESH_SECONDS + 1)
        c = self.feed(customer, feed)['couriers'][0]
        self.assertEqual((c['age_s'], c['stale']), (tracking.FRESH_SECONDS + 1, True))
        self.age(courier.uid, tracking.GIVE_UP_SECONDS + 1)
        self.assertEqual(self.feed(customer, feed)['couriers'], [])
        admin_feed = self.feed(self.admin_browser(), '/app/admin/map/positions')
        self.assertNotIn(courier.uid[:8], [x['id'] for x in admin_feed['couriers']])
        self.age(courier.uid, 0)
        self.assertEqual(len(self.feed(customer, feed)['couriers']), 1)

    def test_a_location_from_the_future_is_treated_as_brand_new(self):
        oid, courier = self.claimed(picked_up=True)
        self.send(courier)
        self.age(courier.uid, -90)  # a clock that ran ahead
        c = self.feed(self.customer_of(oid), f'/app/orders/{oid}/courier-position')['couriers'][0]
        self.assertEqual((c['age_s'], c['stale']), (0, False))

    # --- the customer's tracking page ------------------------------------------------------------
    def test_the_tracking_page_shows_a_map_that_does_not_reload_the_whole_page(self):
        oid, courier = self.claimed(picked_up=True)
        page = self.customer_of(oid).get(f'/app/orders/{oid}').text
        self.assertIn('id="track-map"', page)
        self.assertIn(f'data-feed="/app/orders/{oid}/courier-position"', page)
        self.assertIn('data-status="picked_up"', page)
        self.assertIn('/app/static/vendor/leaflet/leaflet.css', page)
        self.assertIn('/app/static/vendor/leaflet/leaflet.js', page)
        self.assertIn('/app/static/tracking-map.js', page)
        # a reload every 10 seconds would reset the map, so only a browser without scripts gets it
        self.assertRegex(page, r'<noscript>\s*<meta http-equiv="refresh" content="10">\s*</noscript>')
        self.assertNotRegex(page, r'(?<!<noscript>)\s<meta http-equiv="refresh"')
        self.assertIn('Your courier', page)

    def test_the_tracking_page_without_a_map_still_reloads_itself(self):
        oid = self.paid_order()
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE orders SET dropoff_lat = NULL, dropoff_lng = NULL WHERE id = :o'), {'o': oid})
            c.execute(sa.text('UPDATE restaurants SET lat = NULL, lng = NULL WHERE id = :r'), {'r': 'r1'})
        try:
            page = self.customer_of(oid).get(f'/app/orders/{oid}').text
        finally:
            with self.engine.begin() as c:
                c.execute(sa.text('UPDATE restaurants SET lat = :a, lng = :b WHERE id = :r'),
                          {'a': test_web.CITY[0], 'b': test_web.CITY[1], 'r': 'r1'})
        self.assertNotIn('id="track-map"', page)
        self.assertIn('<meta http-equiv="refresh" content="10">', page)
        self.assertNotIn('<noscript><meta', page)

    def test_a_finished_order_has_no_map_and_stops_reloading(self):
        oid, courier = self.claimed(picked_up=True)
        courier.post(f'/app/courier/orders/{oid}/delivered')
        page = self.customer_of(oid).get(f'/app/orders/{oid}').text
        self.assertNotIn('id="track-map"', page)
        self.assertNotIn('tracking-map.js', page)
        self.assertNotIn('http-equiv="refresh"', page)

    def test_before_pickup_the_map_says_where_the_courier_will_appear(self):
        oid, courier = self.claimed()
        page = self.customer_of(oid).get(f'/app/orders/{oid}').text
        self.assertIn('id="track-map"', page)
        self.assertIn('appears here once they pick up your order', page)

    def test_the_map_card_has_a_text_fallback_for_screen_readers_and_no_scripts(self):
        oid, courier = self.claimed(picked_up=True)
        page = self.customer_of(oid).get(f'/app/orders/{oid}').text
        self.assertIn('id="track-note"', page)
        self.assertIn('aria-live="polite"', page)
        self.assertIn('<noscript>', page)
        self.assertIn('needs JavaScript', page)

    # --- the courier's pages ---------------------------------------------------------------------
    def test_the_delivery_page_starts_sharing_and_says_who_sees_the_location(self):
        for picked_up in (False, True):
            oid, courier = self.claimed(picked_up=picked_up)
            page = courier.get(f'/app/courier/orders/{oid}').text
            with self.subTest(picked_up=picked_up):
                self.assertIn('/app/static/courier-share.js', page)
                self.assertIn(f'data-post="{POSITION}"', page)
                self.assertIn('id="share-location"', page)
                self.assertIn('the customer', page)
                self.assertIn('the restaurant', page)
                self.assertIn('Kigali Eats staff', page)
                self.assertIn('until you mark the order delivered', page)

    def test_the_delivery_page_does_not_share_once_the_order_is_delivered(self):
        oid, courier = self.claimed(picked_up=True)
        courier.post(f'/app/courier/orders/{oid}/delivered')
        page = courier.get(f'/app/courier/orders/{oid}').text
        self.assertNotIn('courier-share.js', page)
        self.assertNotIn('share-location', page)

    def test_the_offers_page_shares_only_while_the_courier_is_online_and_says_so(self):
        courier = self.courier_browser()
        online = courier.get('/app/courier/offers').text
        self.assertIn('/app/static/courier-share.js', online)
        self.assertIn(f'data-post="{POSITION}"', online)
        self.assertIn('id="share-location"', online)
        self.assertIn('Kigali Eats staff', online)
        self.assertIn('while you are online', online)
        self.assertIn('go offline', online)
        self.go_offline(courier)
        offline = courier.get('/app/courier/offers').text
        self.assertNotIn('courier-share.js', offline)
        self.assertNotIn('share-location', offline)

    def test_every_courier_tab_shares_while_the_courier_is_online(self):
        courier = self.courier_browser()
        pages = ('/app/courier/earnings', '/app/courier/profile', '/app/courier/notifications')
        for path in pages:
            with self.subTest(path=path, online=True):
                page = courier.get(path).text
                self.assertEqual(page.count('id="share-location"'), 1)
                self.assertEqual(page.count('courier-share.js'), 1)
        self.go_offline(courier)
        for path in pages:
            with self.subTest(path=path, online=False):
                self.assertNotIn('share-location', courier.get(path).text)

    def test_the_offers_page_does_not_share_twice_when_a_delivery_is_in_progress(self):
        oid, courier = self.claimed()
        page = courier.get('/app/courier/offers').text
        self.assertEqual(page.count('id="share-location"'), 1)
        self.assertEqual(page.count('courier-share.js'), 1)

    def test_the_sharing_script_stops_when_the_server_says_the_courier_is_offline(self):
        script = (Path(__file__).resolve().parent.parent / 'app' / 'web' / 'static' / 'courier-share.js').read_text('utf-8')
        self.assertIn('r.status === 409', script)
        self.assertIn('stopped = true', script)

    # --- the courier's own map of where the order goes --------------------------------------------
    def test_after_pickup_the_delivery_page_maps_the_customer(self):
        oid, courier = self.claimed(picked_up=True)
        page = courier.get(f'/app/courier/orders/{oid}').text
        self.assertIn(f'data-feed="/app/courier/orders/{oid}/map"', page)
        self.assertIn('/app/static/vendor/leaflet/leaflet.js', page)
        self.assertIn('/app/static/tracking-map.js', page)
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM courier_positions'))
        data = courier.get(f'/app/courier/orders/{oid}/map').json()
        self.assertEqual(data['status'], 'picked_up')
        self.assertIn('home', [p['kind'] for p in data['pins']])  # there before any GPS fix
        self.assertEqual(data['couriers'], [])

    def test_the_courier_sees_their_own_position_on_that_map(self):
        oid, courier = self.claimed(picked_up=True)
        with self.engine.begin() as c:
            tracking.record_position(c, courier.uid, *KIGALI, None, NOW)
        (me,) = courier.get(f'/app/courier/orders/{oid}/map').json()['couriers']
        self.assertEqual(me['label'], 'Your position')

    def test_before_pickup_and_after_delivery_the_customer_is_not_on_the_courier_map(self):
        oid, courier = self.claimed()
        self.assertNotIn('tracking-map.js', courier.get(f'/app/courier/orders/{oid}').text)
        self.assertEqual(courier.get(f'/app/courier/orders/{oid}/map').json()['pins'], [])
        oid, courier = self.claimed(picked_up=True)
        courier.post(f'/app/courier/orders/{oid}/delivered')
        self.assertNotIn('tracking-map.js', courier.get(f'/app/courier/orders/{oid}').text)
        self.assertEqual(courier.get(f'/app/courier/orders/{oid}/map').json()['pins'], [])

    def test_only_the_courier_carrying_the_order_gets_its_map(self):
        oid, courier = self.claimed(picked_up=True)
        other = self.courier_browser()
        self.assertEqual(other.get(f'/app/courier/orders/{oid}/map').status_code, 404)

    # --- the privacy notice ----------------------------------------------------------------------
    def test_the_privacy_notice_covers_courier_locations(self):
        text = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', self.browser().get('/app/privacy').text))
        lower = text.lower()
        self.assertIn('courier location', lower)
        self.assertIn('while you are online', lower)
        self.assertIn('admins see it while you are online', lower)
        self.assertIn('only the latest position', lower)
        self.assertIn(f'{retention.load_retention_config().courier_positions_hours} hours', text)
        self.assertIn('OpenStreetMap', text)


@unittest.skipUnless(READY, SKIP)
class ServiceTests(Fixtures, PageHarness, unittest.TestCase):
    """The service on its own, without the pages."""

    def record(self, courier_id, lat=KIGALI[0], lng=KIGALI[1], accuracy=None, now=NOW):
        with self.engine.begin() as c:
            tracking.record_position(c, courier_id, lat, lng, accuracy, now)

    def test_record_and_read_back(self):
        oid, courier = self.claimed()
        self.record(courier.uid, accuracy=8)
        with self.engine.connect() as c:
            seen = tracking.order_map(c, oid, NOW + timedelta(seconds=5), show_courier=True)
        (only,) = seen['couriers']
        self.assertEqual((only['lat'], only['lng'], only['age_s'], only['accuracy_m'], only['stale']),
                         (KIGALI[0], KIGALI[1], 5, 8, False))

    def test_coordinates_are_rounded_to_about_a_metre_in_the_feed(self):
        oid, courier = self.claimed()
        self.record(courier.uid, lat=-1.95000049, lng=30.06000049)
        with self.engine.connect() as c:
            (only,) = tracking.order_map(c, oid, NOW, show_courier=True)['couriers']
        self.assertEqual((only['lat'], only['lng']), (-1.95, 30.06))

    def test_show_courier_false_hides_the_courier_but_keeps_the_pins(self):
        oid, courier = self.claimed()
        self.record(courier.uid)
        with self.engine.connect() as c:
            seen = tracking.order_map(c, oid, NOW, show_courier=False)
        self.assertEqual(seen['couriers'], [])
        self.assertTrue(seen['pins'])

    def test_an_order_nobody_has_claimed_has_no_courier_to_show(self):
        oid = self.ready_order()
        idle = self.courier_browser()
        self.record(idle.uid)
        with self.engine.connect() as c:
            self.assertEqual(tracking.order_map(c, oid, NOW, show_courier=True)['couriers'], [])
            with self.assertRaises(tracking.NotYourDelivery):
                tracking.order_map(c, 'missing', NOW, show_courier=True)

    def test_refusals_are_told_apart(self):
        courier = self.courier_browser()
        self.go_offline(courier)
        with self.assertRaises(tracking.NotSharing):
            self.record(courier.uid)
        with self.assertRaises(tracking.NotSharing):
            self.record('no-such-courier')
        self.go_online(courier)
        self.record(courier.uid)

    def test_types_are_checked_strictly(self):
        courier = self.courier_browser()
        for lat, lng in ((True, 1), (1, False), ('1', '2'), (None, 1), (float('nan'), 1), (1, float('inf')),
                         (90.0001, 0), (0, -180.0001), ([1], 1)):
            with self.subTest(lat=lat, lng=lng):
                with self.assertRaises(ValueError):
                    self.record(courier.uid, lat=lat, lng=lng)
        for accuracy in (True, -1, 100_001, 1.5, '3'):
            with self.subTest(accuracy=accuracy):
                with self.assertRaises(ValueError):
                    self.record(courier.uid, accuracy=accuracy)
        for lat, lng in ((90, 180), (-90, -180), (0, 0)):
            self.record(courier.uid, lat=lat, lng=lng, accuracy=0)

    def test_the_database_itself_refuses_a_location_outside_the_world(self):
        courier = self.courier_browser()
        for lat, lng in ((91, 0), (0, 181)):
            with self.subTest(lat=lat):
                with self.assertRaises(sa.exc.IntegrityError):
                    with self.engine.begin() as c:
                        c.execute(sa.text('INSERT INTO courier_positions (courier_id, lat, lng) VALUES (:c, :a, :b)'),
                                  {'c': courier.uid, 'a': lat, 'b': lng})

    def test_the_table_is_locked_and_a_location_goes_with_its_courier(self):
        rls, cascade = self.one(
            "SELECT c.relrowsecurity, (SELECT bool_and(k.confdeltype = 'c') FROM pg_constraint k "
            " WHERE k.conrelid = c.oid AND k.contype = 'f' AND k.confrelid = 'couriers'::regclass) "
            "FROM pg_class c WHERE c.relname = 'courier_positions'")
        self.assertTrue(rls)
        self.assertTrue(cascade)

    def test_release_removes_a_location_only_when_nothing_keeps_it(self):
        online = self.courier_browser()
        self.record(online.uid)
        with self.engine.begin() as c:
            tracking.release(c, online.uid)
        self.assertIsNotNone(self.stored(online.uid))  # still online
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE couriers SET online = false WHERE user_id = :u'), {'u': online.uid})
            tracking.release(c, online.uid)
        self.assertIsNone(self.stored(online.uid))
        with self.engine.begin() as c:
            tracking.release(c, None)  # an order nobody had claimed: nothing to do
            tracking.release(c, 'no-such-courier')

    def test_live_map_lists_online_couriers_and_couriers_on_a_delivery_that_are_recent_enough(self):
        oid, courier = self.claimed()
        idle = self.courier_browser()
        self.record(courier.uid)
        self.record(idle.uid, lat=NEARBY[0], lng=NEARBY[1])
        with self.engine.connect() as c:
            live = tracking.live_map(c, NOW)
            ids = {x['id']: x for x in live['couriers']}
            self.assertEqual(ids[courier.uid[:8]]['status'], 'ready')
            self.assertEqual(ids[idle.uid[:8]]['status'], 'available')
            gone = tracking.live_map(c, NOW + timedelta(seconds=tracking.GIVE_UP_SECONDS + 5))
            self.assertNotIn(idle.uid[:8], [x['id'] for x in gone['couriers']])

    # --- retention -------------------------------------------------------------------------------
    def test_locations_older_than_the_window_are_purged_and_newer_ones_stay(self):
        old, new = self.courier_browser(), self.courier_browser()
        self.record(old.uid, now=NOW - timedelta(hours=30))
        self.record(new.uid, now=NOW - timedelta(hours=2))
        cfg = RetentionConfig(180, 30, 7, courier_positions_hours=24)
        removed = retention.purge_courier_positions(self.engine, NOW, cfg)
        self.assertGreaterEqual(removed, 1)
        self.assertIsNone(self.stored(old.uid))
        self.assertIsNotNone(self.stored(new.uid))

    def test_the_purge_works_in_small_batches_and_checks_its_input(self):
        couriers = [self.courier_browser() for _ in range(3)]
        for courier in couriers:
            self.record(courier.uid, now=NOW - timedelta(hours=48))
        cfg = RetentionConfig(180, 30, 7, courier_positions_hours=24)
        self.assertGreaterEqual(retention.purge_courier_positions(self.engine, NOW, cfg, batch=1), 3)
        for bad in (0, -1, 1.5, True, None):
            with self.subTest(batch=bad):
                with self.assertRaises(ValueError):
                    retention.purge_courier_positions(self.engine, NOW, cfg, batch=bad)

    def test_the_window_is_checked_like_the_others(self):
        for bad in (0, -5, 169, 1.5, True, '24', None):
            with self.subTest(hours=bad):
                with self.assertRaises(ValueError):
                    RetentionConfig(180, 30, 7, courier_positions_hours=bad)
        RetentionConfig(180, 30, 7, courier_positions_hours=1)
        RetentionConfig(180, 30, 7, courier_positions_hours=168)
        self.assertEqual(RetentionConfig(180, 30, 7).courier_positions_hours, 24)  # three numbers still work

    def test_the_shipped_file_has_the_new_key_and_run_all_reports_it(self):
        cfg = retention.load_retention_config()
        self.assertEqual(cfg.courier_positions_hours, 24)
        result = retention.run_all(self.engine, NOW, cfg)
        self.assertEqual(set(result), {'auth_events', 'rejected_photos', 'unused_photos', 'courier_positions',
                                       'notifications'})

    def test_an_unknown_or_missing_key_in_the_file_is_still_refused(self):
        import json
        import tempfile
        base = json.loads((Path(__file__).resolve().parent.parent / 'config' / 'retention.json').read_text('utf-8'))
        for broken in ({k: v for k, v in base.items() if k != 'courier_positions_hours'}, {**base, 'extra': 1}):
            with self.subTest(keys=sorted(broken)):
                with tempfile.TemporaryDirectory() as d:
                    path = Path(d) / 'r.json'
                    path.write_text(json.dumps(broken), encoding='utf-8')
                    with self.assertRaises(ValueError):
                        retention.load_retention_config(path)


if __name__ == '__main__':
    unittest.main()
