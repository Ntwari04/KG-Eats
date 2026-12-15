"""Placing an order on Postgres, and the price snapshot.

Done when changing configuration, commission or menu prices does not change an
order that already exists. Needs Postgres (see pg_testdb.py).
"""
import sys
import threading
import unittest
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app.placement import place_order
    from app.pricing import PricingConfig, load_pricing_config

ITEMS = [{'item_id': 'm1', 'quantity': 2}]  # 2 x 4,500 = 9,000


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class PlacementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=20)
        cls.cfg = load_pricing_config()
        cls.keys = 0
        with cls.engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO users VALUES ('c1','customer'),('c2','customer'),"
                "('o1','restaurant'),('o2','restaurant'),('d1','courier'),('a1','admin')"))
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','o1','One',1500),"
                              "('r2','o2','Two',1500)"))
            c.execute(sa.text(
                "INSERT INTO menu_items (id,restaurant_id,name,price_rwf) VALUES "
                "('m1','r1','Isombe',4500),('m2','r1','Brochettes',6500),('m3','r2','Burger',6500)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        # Each test starts from the same prices and commission.
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE menu_items SET price_rwf=4500, name='Isombe', available=true WHERE id='m1'"))
            c.execute(sa.text("UPDATE restaurants SET commission_bps=1500"))

    def key(self):
        type(self).keys += 1
        return f'test-key-{self.keys:05d}'

    def place(self, **overrides):
        args = dict(customer_id='c1', restaurant_id='r1', items=ITEMS,
                    address='Demo Kigali address', distance_m=3000, tip_rwf=0,
                    key=self.key(), cfg=self.cfg)
        args.update(overrides)
        with self.engine.begin() as c:
            return place_order(c, **args)

    def fetch(self, order_id):
        with self.engine.connect() as c:
            row = c.execute(sa.text('SELECT * FROM orders WHERE id=:i'), {'i': order_id}).mappings().one()
            lines = c.execute(sa.text(
                'SELECT item_id,name_snapshot,unit_price_rwf,quantity FROM order_items '
                'WHERE order_id=:i ORDER BY item_id'), {'i': order_id}).all()
        return dict(row), [tuple(x) for x in lines]

    def count(self, table='orders'):
        with self.engine.connect() as c:
            return c.execute(sa.text(f'SELECT COUNT(*) FROM {table}')).scalar()

    # --- money -------------------------------------------------------------
    def test_money_comes_from_pricing(self):
        o = self.place()  # 9,000 food, 3 km, no tip
        self.assertEqual(
            (o['subtotal_rwf'], o['delivery_rwf'], o['tip_rwf'], o['total_rwf'], o['commission_rwf'],
             o['courier_pay_rwf'], o['platform_take_rwf'], o['distance_m']),
            (9000, 1400, 0, 10400, 1350, 1150, 1600, 3000))

    def test_tip_goes_to_courier_not_platform(self):
        o = self.place(tip_rwf=500)
        self.assertEqual((o['total_rwf'], o['tip_rwf'], o['courier_pay_rwf'], o['platform_take_rwf']),
                         (10900, 500, 1150, 1600))

    def test_rates_are_read_from_the_config_passed_in(self):
        other = PricingConfig(delivery_base_rwf=1000, delivery_per_km_rwf=100,
                              courier_base_rwf=200, courier_per_km_rwf=50)
        o = self.place(cfg=other)
        self.assertEqual((o['delivery_rwf'], o['courier_pay_rwf'], o['platform_take_rwf']),
                         (1300, 350, 1350 + 950))

    def test_commission_uses_the_restaurants_rate(self):
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE restaurants SET commission_bps=2000 WHERE id='r1'"))
        self.assertEqual(self.place()['commission_rwf'], 1800)

    # --- the snapshot ------------------------------------------------------
    def test_changing_config_commission_or_prices_does_not_change_an_order(self):
        order = self.place(tip_rwf=300)
        before = self.fetch(order['id'])

        with self.engine.begin() as c:  # restaurant raises price and commission, dish renamed
            c.execute(sa.text("UPDATE menu_items SET price_rwf=9999, name='Renamed' WHERE id='m1'"))
            c.execute(sa.text("UPDATE restaurants SET commission_bps=3000 WHERE id='r1'"))
        new_cfg = PricingConfig(2000, 900, 100, 100)  # rates change too

        self.assertEqual(self.fetch(order['id']), before)

        later = self.place(cfg=new_cfg)  # a new order picks up the new numbers
        self.assertNotEqual(later['delivery_rwf'], order['delivery_rwf'])
        self.assertNotEqual(later['commission_rwf'], order['commission_rwf'])
        self.assertNotEqual(later['subtotal_rwf'], order['subtotal_rwf'])
        self.assertEqual(self.fetch(order['id']), before)  # and the old one is still untouched

    def test_items_are_snapshotted(self):
        o = self.place()
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE menu_items SET price_rwf=1 WHERE id='m1'"))
        self.assertEqual(self.fetch(o['id'])[1], [('m1', 'Isombe', 4500, 2)])
        self.assertEqual(self.fetch(o['id'])[0]['subtotal_rwf'], 9000)

    def test_placed_event_recorded(self):
        o = self.place()
        with self.engine.connect() as c:
            events = c.execute(sa.text('SELECT actor_id,event FROM order_events WHERE order_id=:i'),
                               {'i': o['id']}).all()
        self.assertEqual([tuple(e) for e in events], [('c1', 'placed')])

    # --- idempotency (ported from the lab) ---------------------------------
    def test_idempotent_retry_returns_same_order(self):
        key = self.key()
        n = self.count()
        a, b = self.place(key=key), self.place(key=key)
        self.assertEqual(a['id'], b['id'])
        self.assertEqual(self.count(), n + 1)

    def test_retry_with_changed_request_rejected(self):
        key = self.key()
        self.place(key=key)
        for change in ({'address': 'Different test address'}, {'tip_rwf': 100},
                       {'items': [{'item_id': 'm2', 'quantity': 1}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.place(key=key, **change)

    def test_same_key_for_different_customers_is_allowed(self):
        key = self.key()
        self.assertNotEqual(self.place(key=key)['id'], self.place(key=key, customer_id='c2')['id'])

    def test_simultaneous_retries_create_one_order(self):
        key, n = self.key(), self.count()
        barrier, ids, errors = threading.Barrier(10), [], []

        def worker():
            try:
                with self.engine.connect() as conn:
                    barrier.wait(timeout=30)
                    with conn.begin():
                        ids.append(place_order(conn, 'c1', 'r1', ITEMS, 'Demo Kigali address',
                                               3000, 0, key, self.cfg)['id'])
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(10)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(len(set(ids)), 1, ids)
        self.assertEqual(len(ids), 10)
        self.assertEqual(self.count(), n + 1)

    # --- validation (ported from the lab) ----------------------------------
    def assert_rejected(self, exc=ValueError, **overrides):
        n, ni = self.count(), self.count('order_items')
        with self.assertRaises(exc):
            self.place(**overrides)
        self.assertEqual((self.count(), self.count('order_items')), (n, ni))

    def test_invalid_input_rejected_and_nothing_saved(self):
        for qty in (0, -1, 21, 1.5, True):
            with self.subTest(qty=qty):
                self.assert_rejected(items=[{'item_id': 'm1', 'quantity': qty}])
        cases = {
            'client price': dict(items=[{'item_id': 'm1', 'quantity': 1, 'price': 1}]),
            'duplicate item': dict(items=[{'item_id': 'm1', 'quantity': 1}, {'item_id': 'm1', 'quantity': 1}]),
            'mixed restaurants': dict(items=[{'item_id': 'm3', 'quantity': 1}]),
            'unknown restaurant': dict(restaurant_id='nope'),
            'unknown item': dict(items=[{'item_id': 'm1', 'quantity': 1}, {'item_id': 'missing', 'quantity': 1}]),
            'short address': dict(address='abc'),
            'short key': dict(key='short'),
            'negative tip': dict(tip_rwf=-1),
            'float tip': dict(tip_rwf=1.5),
            'bool tip': dict(tip_rwf=True),
            'negative distance': dict(distance_m=-1),
            'float distance': dict(distance_m=100.5),
            'no items': dict(items=[]),
        }
        for label, kw in cases.items():
            with self.subTest(label):
                self.assert_rejected(**kw)

    def test_sold_out_item_rejected(self):
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE menu_items SET available=false WHERE id='m1'"))
        self.assert_rejected()

    def test_only_customers_can_place_orders(self):
        for who in ('o1', 'd1', 'a1', 'nobody'):
            with self.subTest(who=who):
                self.assert_rejected(PermissionError, customer_id=who)


if __name__ == '__main__':
    unittest.main()
