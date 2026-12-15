"""Menu editing: a restaurant changes a dish's price or marks it sold out.

Rules (docs/build-plan.md): prices move in steps of 100 RWF with a 500 RWF
minimum (both from config/menu.json, both open for the team to confirm). Only
the owner may edit; a sold-out dish is refused by quotes and orders on the
server; orders already placed keep the price they were made at.
The pure tests always run; the database tests need Postgres (see pg_testdb.py).
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import menu  # noqa: E402
from app.menu import MenuConfig  # noqa: E402

CFG = MenuConfig(price_step_rwf=100, min_price_rwf=500)

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app import quoting
    from app.delivery import DeliveryConfig
    from app.placement import ItemUnavailable, place_order
    from app.pricing import load_pricing_config


class PriceRuleTests(unittest.TestCase):
    def test_good_prices(self):
        for price in (500, 600, 4500, 12_300, 1_000_000):
            with self.subTest(price=price):
                self.assertEqual(menu.check_price(price, CFG), price)

    def test_bad_prices(self):
        for price in (400, 100, 0, -100, 550, 4501, 1.5, 600.0, True, None, '600', [600]):
            with self.subTest(price=price), self.assertRaises(ValueError):
                menu.check_price(price, CFG)

    def test_rules_follow_the_config(self):
        other = MenuConfig(price_step_rwf=50, min_price_rwf=200)
        self.assertEqual(menu.check_price(250, other), 250)
        with self.assertRaises(ValueError):
            menu.check_price(225, other)
        with self.assertRaises(ValueError):
            menu.check_price(150, other)


class ConfigTests(unittest.TestCase):
    GOOD = {'price_step_rwf': 100, 'min_price_rwf': 500}

    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'menu.json'
            path.write_text(json.dumps(data))
            return menu.load_menu_config(path)

    def test_shipped_file(self):
        self.assertEqual(menu.load_menu_config(), CFG)

    def test_rejects_bad_files(self):
        cases = {'missing': {'price_step_rwf': 100}, 'unknown key': {**self.GOOD, 'x': 1},
                 'float': {**self.GOOD, 'min_price_rwf': 500.5}, 'string': {**self.GOOD, 'price_step_rwf': '100'},
                 'bool': {**self.GOOD, 'price_step_rwf': True}, 'zero step': {**self.GOOD, 'price_step_rwf': 0},
                 'negative minimum': {**self.GOOD, 'min_price_rwf': -1}}
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.load(data)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class MenuEditTests(unittest.TestCase):
    CITY = (-1.9441, 30.0619)

    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        cls.pricing = load_pricing_config()
        cls.delivery = DeliveryConfig(3000, 8000, 0, 50_000)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES ('c1','customer'),('o1','restaurant'),"
                              "('o2','restaurant')"))
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) VALUES "
                              "('r1','o1','Imizi Kitchen',1500,:a,:b),('r2','o2','Other Place',1500,:a,:b)"),
                      {'a': cls.CITY[0], 'b': cls.CITY[1]})

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM order_items'))
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))  # audit rows are append-only
            c.execute(sa.text('DELETE FROM order_events'))
            c.execute(sa.text('DELETE FROM orders'))
            c.execute(sa.text('DELETE FROM menu_items'))
            c.execute(sa.text("INSERT INTO menu_items (id, restaurant_id, name, price_rwf, available) VALUES "
                              "('m1','r1','Isombe',4500,true),('m2','r2','Burger',6500,true)"))

    def edit(self, owner='o1', item='m1', **kw):
        with self.engine.begin() as c:
            return menu.update_item(c, owner, item, CFG, **kw)

    def row(self, item='m1'):
        with self.engine.connect() as c:
            return tuple(c.execute(sa.text('SELECT price_rwf, available FROM menu_items WHERE id=:i'),
                                   {'i': item}).one())

    def quote(self, item='m1'):
        with self.engine.begin() as c:
            return quoting.quote(c, 'r1', [{'item_id': item, 'quantity': 1}], self.CITY[0] + 0.009, self.CITY[1],
                                 0, self.pricing, self.delivery)

    def test_change_price(self):
        self.assertEqual(self.edit(price_rwf=5000), {'id': 'm1', 'name': 'Isombe', 'price_rwf': 5000, 'available': True})
        self.assertEqual(self.row(), (5000, True))
        self.assertEqual(self.quote()['food_rwf'], 5000)  # quotes use the new price at once

    def test_sold_out_and_back(self):
        self.assertFalse(self.edit(available=False)['available'])
        with self.assertRaises(ItemUnavailable):
            self.quote()
        with self.assertRaises(ItemUnavailable), self.engine.begin() as c:
            place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 1300, 0,
                        'sold-out-edit-1', self.pricing)
        self.assertTrue(self.edit(available=True)['available'])
        self.assertEqual(self.quote()['food_rwf'], 4500)

    def test_a_price_edit_does_not_relist_a_sold_out_dish_and_a_flag_edit_keeps_the_price(self):
        self.edit(available=False)
        self.assertEqual(self.edit(price_rwf=5000)['available'], False)
        self.assertEqual(self.row(), (5000, False))
        self.assertEqual(self.edit(available=True)['price_rwf'], 5000)

    def test_price_and_availability_together(self):
        self.assertEqual(self.edit(price_rwf=5500, available=False)['price_rwf'], 5500)
        self.assertEqual(self.row(), (5500, False))

    def test_a_bad_price_changes_nothing_even_with_a_valid_availability(self):
        for bad in (450, 400, 0, 4501, 1.5, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.edit(price_rwf=bad, available=False)
        self.assertEqual(self.row(), (4500, True))

    def test_availability_must_be_a_real_boolean(self):
        for bad in ('yes', 1, 0, 'false'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.edit(available=bad)
        self.assertEqual(self.row(), (4500, True))

    def test_something_must_change(self):
        with self.assertRaises(ValueError):
            self.edit()

    def test_only_the_owner_may_edit(self):
        with self.assertRaises(menu.MenuItemNotFound):
            self.edit(owner='o2', item='m1', price_rwf=5000)  # another restaurant's dish
        with self.assertRaises(menu.MenuItemNotFound):
            self.edit(item='nope', price_rwf=5000)      # unknown looks the same
        with self.assertRaises(PermissionError):
            self.edit(owner='c1', price_rwf=5000)       # a customer
        with self.assertRaises(PermissionError):
            self.edit(owner='nobody', price_rwf=5000)   # not a user at all
        self.assertEqual(self.row(), (4500, True))
        self.assertEqual(self.row('m2'), (6500, True))

    def test_existing_orders_keep_the_price_they_were_made_at(self):
        with self.engine.begin() as c:
            order = place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 2}], 'Kimironko market', 1300, 0,
                                'snapshot-edit-1', self.pricing)
        self.edit(price_rwf=9000, available=False)
        with self.engine.connect() as c:
            stored = c.execute(sa.text('SELECT subtotal_rwf, total_rwf FROM orders WHERE id=:i'),
                               {'i': order['id']}).one()
            line = c.execute(sa.text('SELECT unit_price_rwf, name_snapshot FROM order_items WHERE order_id=:i'),
                             {'i': order['id']}).one()
        self.assertEqual((stored[0], stored[1]), (order['subtotal_rwf'], order['total_rwf']))
        self.assertEqual(tuple(line), (4500, 'Isombe'))

    def test_owner_sees_their_own_dishes_including_sold_out_with_ids(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps) "
                              "VALUES ('r1b','o1','Second Branch',1500)"))
            c.execute(sa.text("INSERT INTO menu_items (id, restaurant_id, name, price_rwf, available) VALUES "
                              "('m0','r1','Fish',8000,false),('m9','r1b','Tea',500,true)"))
        try:
            with self.engine.begin() as c:
                rows = menu.list_owner_menu(c, 'o1')
            self.assertEqual([(r['restaurant_id'], r['id'], r['price_rwf'], r['available']) for r in rows],
                             [('r1', 'm0', 8000, False), ('r1', 'm1', 4500, True), ('r1b', 'm9', 500, True)])
            self.assertEqual(set(rows[0]), {'restaurant_id', 'restaurant_name', 'id', 'name', 'price_rwf',
                                            'available'})
            self.assertEqual(rows[0]['restaurant_name'], 'Imizi Kitchen')
            with self.engine.begin() as c:
                self.assertEqual([r['id'] for r in menu.list_owner_menu(c, 'o2')], ['m2'])  # never o1's dishes
        finally:
            with self.engine.begin() as c:
                c.execute(sa.text("DELETE FROM menu_items WHERE id IN ('m0','m9')"))
                c.execute(sa.text("DELETE FROM restaurants WHERE id = 'r1b'"))

    def test_owner_list_is_for_restaurant_owners_only(self):
        for who in ('c1', 'nobody'):
            with self.subTest(who=who), self.assertRaises(PermissionError), self.engine.begin() as c:
                menu.list_owner_menu(c, who)

    def test_owner_list_shows_edits(self):
        self.edit(price_rwf=5000, available=False)
        with self.engine.begin() as c:
            row = menu.list_owner_menu(c, 'o1')[0]
        self.assertEqual((row['price_rwf'], row['available']), (5000, False))

    def test_the_customer_menu_shows_the_edit(self):
        self.edit(price_rwf=5000, available=False)
        with self.engine.begin() as c:
            self.assertEqual(quoting.menu(c, 'r1'),
                             [{'id': 'm1', 'name': 'Isombe', 'price_rwf': 5000, 'available': False}])


if __name__ == '__main__':
    unittest.main()
