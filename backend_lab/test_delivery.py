"""Delivery distance, quotes, the nearby-restaurants list and the menu.

Distance is straight-line (haversine) with a safety margin, in whole metres.
The server works it out from the restaurant's location and the customer's pin;
no price or distance is ever taken from the client.
The pure tests always run; the database tests need Postgres (see pg_testdb.py).
"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import delivery  # noqa: E402
from app.delivery import DeliveryConfig, OutOfDeliveryRange  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app import quoting, restaurants
    from app.placement import BelowMinimumOrder, ItemUnavailable, place_order
    from app.pricing import PricingConfig, load_pricing_config

CFG = DeliveryConfig(safety_margin_bps=3000, max_delivery_distance_m=8000, min_order_rwf=0, max_tip_rwf=50_000)

# Kigali City Centre and Kigali International Airport, roughly 9 km apart in a straight line.
CITY = (-1.9441, 30.0619)
AIRPORT = (-1.9686, 30.1395)


class HaversineTests(unittest.TestCase):
    def test_same_point_is_zero(self):
        self.assertEqual(delivery.haversine_m(*CITY, *CITY), 0)

    def test_one_degree_of_latitude(self):
        self.assertAlmostEqual(delivery.haversine_m(0, 30, 1, 30), 111_195, delta=10)

    def test_one_degree_of_longitude_shrinks_away_from_the_equator(self):
        self.assertAlmostEqual(delivery.haversine_m(0, 30, 0, 31), 111_195, delta=10)
        self.assertAlmostEqual(delivery.haversine_m(60, 30, 60, 31), 55_597, delta=20)

    def test_a_real_kigali_pair(self):
        metres = delivery.haversine_m(*CITY, *AIRPORT)
        self.assertTrue(8_900 <= metres <= 9_200, metres)

    def test_symmetric_and_whole_metres(self):
        a, b = delivery.haversine_m(*CITY, *AIRPORT), delivery.haversine_m(*AIRPORT, *CITY)
        self.assertEqual(a, b)
        self.assertIs(type(a), int)

    def test_across_the_date_line_and_the_poles(self):
        self.assertAlmostEqual(delivery.haversine_m(0, 179.5, 0, -179.5), 111_195, delta=10)
        self.assertAlmostEqual(delivery.haversine_m(90, 0, 90, 123), 0, delta=1)

    def test_bad_coordinates_are_refused(self):
        bad = [(91, 0), (-91, 0), (0, 181), (0, -181), (math.nan, 0), (0, math.inf), ('1.9', 30.0),
               (None, 30.0), (True, 30.0), ([1], 30.0)]
        for lat, lng in bad:
            with self.subTest(lat=lat, lng=lng), self.assertRaises(ValueError):
                delivery.haversine_m(lat, lng, 0.0, 0.0)
            with self.subTest(second=(lat, lng)), self.assertRaises(ValueError):
                delivery.haversine_m(0.0, 0.0, lat, lng)

    def test_whole_number_coordinates_are_fine(self):
        self.assertEqual(delivery.haversine_m(0, 0, 0, 0), 0)


class MarginTests(unittest.TestCase):
    def test_margin_is_added_in_basis_points(self):
        self.assertEqual(delivery.billed_distance_m(1000, CFG), 1300)
        self.assertEqual(delivery.billed_distance_m(0, CFG), 0)
        self.assertEqual(delivery.billed_distance_m(1000, DeliveryConfig(0, 8000, 0, 50_000)), 1000)

    def test_rounds_half_up_once_in_integers(self):
        self.assertEqual(delivery.billed_distance_m(1, CFG), 1)    # 1.3
        self.assertEqual(delivery.billed_distance_m(5, CFG), 7)    # 6.5
        self.assertEqual(delivery.billed_distance_m(3, CFG), 4)    # 3.9
        self.assertIs(type(delivery.billed_distance_m(777, CFG)), int)

    def test_bad_distances_are_refused(self):
        for bad in (-1, 1.5, True, None, '5'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                delivery.billed_distance_m(bad, CFG)

    def test_the_limit_applies_to_the_billed_distance(self):
        self.assertEqual(delivery.check_range(8000, CFG), 8000)        # exactly at the limit is fine
        with self.assertRaises(OutOfDeliveryRange):
            delivery.check_range(8001, CFG)

    def test_delivery_distance_end_to_end(self):
        near = (CITY[0] + 0.009, CITY[1])  # about 1,000 m north
        billed = delivery.delivery_distance_m(*CITY, *near, CFG)
        self.assertAlmostEqual(billed, 1300, delta=15)
        with self.assertRaises(OutOfDeliveryRange):
            delivery.delivery_distance_m(*CITY, *AIRPORT, CFG)  # 9 km straight, 11.7 km billed


class ConfigTests(unittest.TestCase):
    GOOD = {'safety_margin_bps': 3000, 'max_delivery_distance_m': 8000, 'min_order_rwf': 0, 'max_tip_rwf': 50_000,
            'road_margin_bps': 0}

    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'delivery.json'
            path.write_text(json.dumps(data))
            return delivery.load_delivery_config(path)

    def test_shipped_file(self):
        self.assertEqual(delivery.load_delivery_config(), CFG)

    def test_loader(self):
        self.assertEqual(self.load(self.GOOD), CFG)

    def test_rejects_bad_files(self):
        missing = dict(self.GOOD)
        del missing['min_order_rwf']
        no_tip_limit = dict(self.GOOD)
        del no_tip_limit['max_tip_rwf']
        no_road_margin = dict(self.GOOD)
        del no_road_margin['road_margin_bps']
        cases = {'missing': missing, 'no tip limit': no_tip_limit, 'no road margin': no_road_margin,
                 'negative road margin': {**self.GOOD, 'road_margin_bps': -1},
                 'float tip limit': {**self.GOOD, 'max_tip_rwf': 500.5},
                 'string tip limit': {**self.GOOD, 'max_tip_rwf': '50000'},
                 'bool tip limit': {**self.GOOD, 'max_tip_rwf': True},
                 'negative tip limit': {**self.GOOD, 'max_tip_rwf': -1},
                 'tip limit past the database': {**self.GOOD, 'max_tip_rwf': 10_000_001}, 'unknown key': {**self.GOOD, 'x': 1},
                 'float': {**self.GOOD, 'max_delivery_distance_m': 8000.5},
                 'string': {**self.GOOD, 'safety_margin_bps': '3000'},
                 'bool': {**self.GOOD, 'min_order_rwf': True},
                 'negative margin': {**self.GOOD, 'safety_margin_bps': -1},
                 'huge margin': {**self.GOOD, 'safety_margin_bps': 50_001},
                 'zero max distance': {**self.GOOD, 'max_delivery_distance_m': 0},
                 'negative minimum': {**self.GOOD, 'min_order_rwf': -1}}
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.load(data)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class QuotingTests(unittest.TestCase):
    NEAR = (CITY[0] + 0.009, CITY[1])      # about 1 km from r1 -> 1,300 m billed

    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=10)
        cls.pricing = load_pricing_config()
        cls.n = 0
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES ('c1','customer'),('o1','restaurant'),"
                              "('o2','restaurant'),('o3','restaurant'),('o4','restaurant')"))
            c.execute(sa.text(
                "INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) VALUES "
                "('r1','o1','Imizi Kitchen',1500,:a,:b),('r2','o2','Far Away Grill',1500,:c,:d),"
                "('r3','o3','No Location Cafe',1500,NULL,NULL),('r4','o4','Closer Burger',1500,:e,:f)"),
                {'a': CITY[0], 'b': CITY[1], 'c': AIRPORT[0], 'd': AIRPORT[1],
                 'e': CITY[0] + 0.0045, 'f': CITY[1]})
            c.execute(sa.text(
                "INSERT INTO menu_items (id, restaurant_id, name, price_rwf, available) VALUES "
                "('m1','r1','Isombe',4500,true),('m2','r1','Brochettes',6500,true),"
                "('m3','r1','Fish',8000,false),('m4','r2','Burger',6500,true),('m5','r3','Tea',500,true),"
                "('m6','r4','Chips',2000,true)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def quote(self, items=None, restaurant='r1', where=None, tip=0, delivery_cfg=CFG, pricing=None):
        where = where or self.NEAR
        with self.engine.begin() as c:
            return quoting.quote(c, restaurant, items if items is not None else [{'item_id': 'm1', 'quantity': 2}], where[0], where[1],
                                 tip, pricing or self.pricing, delivery_cfg)

    # --- quotes ---------------------------------------------------------------------
    def test_quote_shows_food_delivery_tip_and_total_from_the_server(self):
        q = self.quote(tip=300)
        self.assertEqual((q['food_rwf'], q['tip_rwf'], q['restaurant_id']), (9000, 300, 'r1'))
        self.assertAlmostEqual(q['distance_m'], 1300, delta=15)
        self.assertEqual(q['delivery_fee_rwf'], 500 + (300 * q['distance_m'] + 500) // 1000)
        self.assertEqual(q['total_rwf'], 9000 + q['delivery_fee_rwf'] + 300)

    def test_quote_never_exposes_commission_or_courier_pay(self):
        self.assertEqual(set(self.quote()), {'restaurant_id', 'food_rwf', 'delivery_fee_rwf', 'tip_rwf',
                                             'total_rwf', 'distance_m', 'discount_rwf', 'promo_code'})

    def test_quote_matches_the_order_that_follows(self):
        q = self.quote(tip=300)
        with self.engine.begin() as c:
            order = place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 2}], 'Kimironko market',
                                q['distance_m'], 300, 'quote-key-0001', self.pricing,
                                dropoff=self.NEAR)
        self.assertEqual((order['subtotal_rwf'], order['delivery_rwf'], order['tip_rwf'], order['total_rwf']),
                         (q['food_rwf'], q['delivery_fee_rwf'], q['tip_rwf'], q['total_rwf']))

    def test_rates_come_from_the_pricing_config(self):
        other = PricingConfig(1000, 100, 200, 50)
        q = self.quote(pricing=other)
        self.assertEqual(q['delivery_fee_rwf'], 1000 + (100 * q['distance_m'] + 500) // 1000)

    def test_a_longer_margin_costs_more(self):
        self.assertGreater(self.quote(delivery_cfg=DeliveryConfig(6000, 8000, 0, 50_000))['delivery_fee_rwf'],
                           self.quote(delivery_cfg=DeliveryConfig(0, 8000, 0, 50_000))['delivery_fee_rwf'])

    def test_sold_out_unknown_and_foreign_items_are_refused_as_unavailable(self):
        for label, items in {'sold out': [{'item_id': 'm3', 'quantity': 1}],
                             'unknown': [{'item_id': 'nope', 'quantity': 1}],
                             'another restaurant': [{'item_id': 'm4', 'quantity': 1}],
                             'one bad among good': [{'item_id': 'm1', 'quantity': 1},
                                                    {'item_id': 'm3', 'quantity': 1}]}.items():
            with self.subTest(label), self.assertRaises(ItemUnavailable):
                self.quote(items)

    def test_bad_input_is_refused(self):
        for label, kw in {'zero quantity': dict(items=[{'item_id': 'm1', 'quantity': 0}]),
                          'client price': dict(items=[{'item_id': 'm1', 'quantity': 1, 'price': 1}]),
                          'no items': dict(items=[]), 'negative tip': dict(tip=-1), 'float tip': dict(tip=1.5),
                          'bad latitude': dict(where=(95.0, 30.0)), 'nan longitude': dict(where=(-1.9, math.nan))}.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.quote(**kw)

    def test_unknown_restaurant(self):
        with self.assertRaises(quoting.RestaurantNotFound):
            self.quote(restaurant='nope')

    def test_too_far_and_no_location(self):
        with self.assertRaises(OutOfDeliveryRange):
            self.quote(where=AIRPORT)
        with self.assertRaises(ValueError):
            self.quote([{'item_id': 'm5', 'quantity': 1}], restaurant='r3')

    def test_a_tip_above_the_limit_is_refused_and_the_limit_itself_is_fine(self):
        self.assertEqual(self.quote(tip=50_000)['tip_rwf'], 50_000)
        for tip in (50_001, 10**12, 10**30):
            with self.subTest(tip=tip), self.assertRaisesRegex(ValueError, '50000'):
                self.quote(tip=tip)
        low = DeliveryConfig(3000, 8000, 0, 1000)
        self.assertEqual(self.quote(tip=1000, delivery_cfg=low)['tip_rwf'], 1000)
        with self.assertRaises(ValueError):
            self.quote(tip=1001, delivery_cfg=low)
        self.assertEqual(self.quote(tip=0, delivery_cfg=DeliveryConfig(3000, 8000, 0, 0))['tip_rwf'], 0)

    def order_count(self):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT count(*) FROM orders')).scalar()

    def test_order_enforces_the_tip_limit_and_writes_nothing(self):
        before = self.order_count()
        for tip in (50_001, 10**12):
            with self.subTest(tip=tip), self.assertRaises(ValueError), self.engine.begin() as c:
                place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 1300, tip,
                            f'tip-limit-{tip % 97:03d}-key', self.pricing, max_tip_rwf=50_000)
        self.assertEqual(self.order_count(), before)
        with self.engine.begin() as c:
            o = place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 1300, 50_000,
                            'tip-limit-ok-key', self.pricing, max_tip_rwf=50_000)
        self.assertEqual(o['tip_rwf'], 50_000)

    def test_minimum_order(self):
        strict = DeliveryConfig(3000, 8000, 10_000, 50_000)
        with self.assertRaises(BelowMinimumOrder):
            self.quote(delivery_cfg=strict)  # 9,000 < 10,000
        self.assertEqual(self.quote([{'item_id': 'm1', 'quantity': 3}], delivery_cfg=strict)['food_rwf'], 13_500)

    # --- orders keep the pin ----------------------------------------------------------------------
    def test_order_stores_the_pin_and_distance(self):
        with self.engine.begin() as c:
            o = place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 1300, 0,
                            'pin-key-00001', self.pricing, dropoff=self.NEAR)
        self.assertEqual((o['dropoff_lat'], o['dropoff_lng'], o['distance_m']), (self.NEAR[0], self.NEAR[1], 1300))

    def test_retry_with_a_different_pin_is_refused(self):
        def place(where):
            with self.engine.begin() as c:
                return place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 1300, 0,
                                   'pin-key-00002', self.pricing, dropoff=where)['id']
        first = place(self.NEAR)
        self.assertEqual(place(self.NEAR), first)
        with self.assertRaises(ValueError):
            place((self.NEAR[0] + 0.001, self.NEAR[1]))

    def test_order_refuses_sold_out_as_unavailable(self):
        with self.assertRaises(ItemUnavailable), self.engine.begin() as c:
            place_order(c, 'c1', 'r1', [{'item_id': 'm3', 'quantity': 1}], 'Kimironko market', 1300, 0,
                        'sold-out-key-1', self.pricing)

    def test_order_enforces_the_minimum(self):
        with self.assertRaises(BelowMinimumOrder), self.engine.begin() as c:
            place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 1300, 0,
                        'minimum-key-01', self.pricing, min_order_rwf=5000)

    def test_a_pin_must_be_valid(self):
        for bad in ((95.0, 30.0), (-1.9, 200.0), (math.nan, 30.0), ('x', 30.0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError), self.engine.begin() as c:
                place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 1300, 0,
                            'bad-pin-key-01', self.pricing, dropoff=bad)

    # --- nearby restaurants -----------------------------------------------------------------------------
    def test_nearby_lists_reachable_restaurants_nearest_first_with_the_fee(self):
        with self.engine.begin() as c:
            rows = quoting.list_nearby(c, self.NEAR[0], self.NEAR[1], self.pricing, CFG)
        ids = [r['id'] for r in rows]
        self.assertEqual(ids, ['r4', 'r1'])           # r2 too far, r3 has no location
        self.assertLess(rows[0]['distance_m'], rows[1]['distance_m'])
        for r in rows:
            self.assertEqual(r['delivery_fee_rwf'], 500 + (300 * r['distance_m'] + 500) // 1000)
            self.assertEqual(set(r), {'id', 'name', 'distance_m', 'delivery_fee_rwf'})  # no commission

    def test_nearby_with_nowhere_in_range_is_empty_and_bad_pins_are_refused(self):
        with self.engine.begin() as c:
            self.assertEqual(quoting.list_nearby(c, 10.0, 10.0, self.pricing, CFG), [])
            with self.assertRaises(ValueError):
                quoting.list_nearby(c, 100.0, 10.0, self.pricing, CFG)

    # --- menu -------------------------------------------------------------------------------------------------
    def test_menu_shows_sold_out_dishes_marked_and_only_this_restaurants_items(self):
        with self.engine.begin() as c:
            menu = quoting.menu(c, 'r1')
        self.assertEqual([(m['id'], m['price_rwf'], m['available']) for m in menu],
                         [('m1', 4500, True), ('m2', 6500, True), ('m3', 8000, False)])
        self.assertEqual(set(menu[0]), {'id', 'name', 'price_rwf', 'available'})

    def test_menu_of_an_unknown_restaurant(self):
        with self.assertRaises(quoting.RestaurantNotFound), self.engine.begin() as c:
            quoting.menu(c, 'nope')

    # --- a restaurant sets its own location ----------------------------------------------------
    def spot(self):
        """A point of its own, about 33 km from every other fixture, so tests cannot see each other."""
        type(self).n += 1
        return (-2.2 - 0.3 * self.n, 30.5)

    def new_restaurant(self, owner_role='restaurant'):
        type(self).n += 1
        owner, rid = f'loc-owner-{self.n}', f'loc-r-{self.n}'
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES (:o, :role)"), {'o': owner, 'role': owner_role})
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps) "
                              "VALUES (:r, :o, 'Located Cafe', 1500)"), {'r': rid, 'o': owner})
            c.execute(sa.text("INSERT INTO menu_items (id, restaurant_id, name, price_rwf) "
                              "VALUES (:m, :r, 'Tea', 500)"), {'m': rid + '-m', 'r': rid})
        return owner, rid

    def set_location(self, owner, rid, lat, lng):
        with self.engine.begin() as c:
            return restaurants.set_location(c, owner, rid, lat, lng)

    def test_owner_sets_location_and_the_restaurant_becomes_listed_and_orderable(self):
        owner, rid = self.new_restaurant()
        far = self.spot()
        with self.engine.begin() as c:
            self.assertEqual(quoting.list_nearby(c, *far, self.pricing, CFG), [])
        self.assertEqual(self.set_location(owner, rid, *far), {'id': rid, 'lat': far[0], 'lng': far[1]})
        with self.engine.begin() as c:
            self.assertEqual([r['id'] for r in quoting.list_nearby(c, *far, self.pricing, CFG)], [rid])
        self.assertEqual(self.quote([{'item_id': rid + '-m', 'quantity': 1}], restaurant=rid,
                                    where=far)['distance_m'], 0)

    def test_location_can_be_moved_and_existing_orders_keep_their_distance(self):
        owner, rid = self.new_restaurant()
        far = self.spot()
        self.set_location(owner, rid, *far)
        item = [{'item_id': rid + '-m', 'quantity': 1}]
        with self.engine.begin() as c:
            order = place_order(c, 'c1', rid, item, 'Kimironko market', 1234, 0, 'moved-key-0001', self.pricing,
                                dropoff=far)
        self.set_location(owner, rid, far[0] + 0.01, far[1])
        with self.engine.begin() as c:
            self.assertEqual(c.execute(sa.text('SELECT distance_m, delivery_rwf FROM orders WHERE id=:i'),
                                       {'i': order['id']}).one(), (1234, order['delivery_rwf']))
            self.assertEqual(c.execute(sa.text('SELECT lat FROM restaurants WHERE id=:r'), {'r': rid}).scalar(),
                             far[0] + 0.01)

    def test_only_the_owner_may_set_it(self):
        owner, rid = self.new_restaurant()
        far = self.spot()
        other, _ = self.new_restaurant()
        with self.assertRaises(restaurants.RestaurantNotYours):
            self.set_location(other, rid, *far)       # someone else's restaurant
        with self.assertRaises(restaurants.RestaurantNotYours):
            self.set_location(owner, 'nope', *far)    # unknown looks the same
        with self.assertRaises(PermissionError):
            self.set_location('c1', rid, *far)        # a customer
        with self.engine.begin() as c:
            self.assertIsNone(c.execute(sa.text('SELECT lat FROM restaurants WHERE id=:r'), {'r': rid}).scalar())

    def test_bad_locations_are_refused_and_change_nothing(self):
        owner, rid = self.new_restaurant()
        far = self.spot()
        self.set_location(owner, rid, *far)
        for bad in ((95.0, 30.0), (-1.9, 181.0), (math.nan, 30.0), (None, 30.0), ('x', 30.0), (True, 30.0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.set_location(owner, rid, *bad)
        with self.engine.begin() as c:
            self.assertEqual(tuple(c.execute(sa.text('SELECT lat, lng FROM restaurants WHERE id=:r'),
                                             {'r': rid}).one()), far)


if __name__ == '__main__':
    unittest.main()
