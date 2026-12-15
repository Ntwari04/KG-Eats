"""Seed data and the scripted demo: one order from placement to delivery.

The pure checks need no database. The rest need Postgres (see pg_testdb.py).
"""
import copy
import io
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import demo, seed  # noqa: E402
from app.auth import normalize_phone  # noqa: E402
from app.menu import check_price, load_menu_config  # noqa: E402
from app.web.config import load_web_config  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app import kyc
    from app.pricing import courier_pay_rwf, delivery_fee_rwf, load_pricing_config
    from app.reconciliation import reconciliation_report
    from app.payments.service import PaymentsConfig

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


class DemoDataTests(unittest.TestCase):
    def setUp(self):
        self.data = seed.load_demo_data()

    def test_the_shipped_file_is_valid_and_complete(self):
        data = self.data
        self.assertEqual(set(data), {'admin', 'customers', 'couriers', 'restaurants', 'demo_order'})
        self.assertGreaterEqual(len(data['restaurants']), 2)
        self.assertTrue(data['customers'] and data['couriers'])

    def test_every_demo_dish_has_a_description_and_ingredients_so_its_details_screen_is_full(self):
        from app import dish_details
        dishes = [m for r in self.data['restaurants'] for m in r['menu']]
        self.assertGreaterEqual(len(dishes), 5)
        for dish in dishes:
            with self.subTest(dish['name']):
                self.assertGreaterEqual(len(dish_details.check_description(dish['description'])), 40)
                self.assertGreaterEqual(len(dish_details.parse_ingredients(dish['ingredients'])), 4)

    def test_prices_and_commissions_follow_the_rules(self):
        cfg = load_menu_config()
        for r in self.data['restaurants']:
            self.assertTrue(0 <= r['commission_bps'] <= 10_000)
            for item in r['menu']:
                check_price(item['price_rwf'], cfg)

    def test_areas_and_phones_exist_and_ids_are_unique(self):
        areas = {a.name for a in load_web_config().areas}
        for r in self.data['restaurants']:
            self.assertIn(r['area'], areas)
        self.assertIn(self.data['demo_order']['customer_area'], areas)
        phones = [self.data['admin']['phone']] + [c['phone'] for c in self.data['customers']] \
            + [c['phone'] for c in self.data['couriers']] + [r['owner']['phone'] for r in self.data['restaurants']]
        for p in phones:
            normalize_phone(p)
        self.assertEqual(len(set(phones)), len(phones))
        ids = [self.data['admin']['id']] + [c['id'] for c in self.data['customers']] \
            + [c['id'] for c in self.data['couriers']] + [r['owner']['id'] for r in self.data['restaurants']] \
            + [r['id'] for r in self.data['restaurants']] + [i['id'] for r in self.data['restaurants'] for i in r['menu']]
        self.assertEqual(len(set(ids)), len(ids))

    def test_the_demo_order_points_at_seeded_things(self):
        order = self.data['demo_order']
        restaurant = next(r for r in self.data['restaurants'] if r['id'] == order['restaurant_id'])
        self.assertIn(order['customer_id'], [c['id'] for c in self.data['customers']])
        self.assertIn(order['courier_id'], [c['id'] for c in self.data['couriers']])
        for item in order['items']:
            self.assertIn(item['item_id'], [m['id'] for m in restaurant['menu']])
        normalize_phone(order['payer_phone'])

    def test_bad_files_are_refused(self):
        good = self.data

        def mutate(fn):
            data = copy.deepcopy(good)
            fn(data)
            return data

        cases = {
            'unknown key': mutate(lambda d: d.update(extra=1)),
            'missing key': {k: v for k, v in good.items() if k != 'admin'},
            'float price': mutate(lambda d: d['restaurants'][0]['menu'][0].update(price_rwf=4500.5)),
            'price off the step': mutate(lambda d: d['restaurants'][0]['menu'][0].update(price_rwf=4550)),
            'unknown area': mutate(lambda d: d['restaurants'][0].update(area='Mars')),
            'bad phone': mutate(lambda d: d['admin'].update(phone='123')),
            'duplicate phone': mutate(lambda d: d['customers'][0].update(phone=d['admin']['phone'])),
            'duplicate id': mutate(lambda d: d['customers'][0].update(id=d['admin']['id'])),
            'commission over 100%': mutate(lambda d: d['restaurants'][0].update(commission_bps=10_001)),
            'bool commission': mutate(lambda d: d['restaurants'][0].update(commission_bps=True)),
            'unknown vehicle': mutate(lambda d: d['couriers'][0].update(vehicle='car')),
            'order item not on the menu': mutate(lambda d: d['demo_order']['items'][0].update(item_id='nope')),
            'order courier not seeded': mutate(lambda d: d['demo_order'].update(courier_id='nope')),
            'zero quantity': mutate(lambda d: d['demo_order']['items'][0].update(quantity=0)),
            'dish without a description': mutate(lambda d: d['restaurants'][0]['menu'][0].pop('description')),
            'blank description': mutate(lambda d: d['restaurants'][0]['menu'][0].update(description='  ')),
            'description too long': mutate(lambda d: d['restaurants'][0]['menu'][0].update(description='x' * 401)),
            'dish without ingredients': mutate(lambda d: d['restaurants'][0]['menu'][0].pop('ingredients')),
            'blank ingredients': mutate(lambda d: d['restaurants'][0]['menu'][0].update(ingredients=' , ')),
            'too many ingredients': mutate(lambda d: d['restaurants'][0]['menu'][0].update(
                ingredients=', '.join(f'item {i}' for i in range(13)))),
        }
        for label, data in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'demo.json'
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    seed.load_demo_data(path)

    def test_the_money_check_refuses_numbers_that_do_not_add_up(self):
        good = {'food_rwf': 12_500, 'delivery_fee_rwf': 1_000, 'tip_rwf': 500, 'customer_pays_rwf': 14_000,
                'restaurant_receives_rwf': 10_625, 'courier_gets_rwf': 1_000, 'platform_keeps_rwf': 2_375}
        demo.check_money(good)
        for label, change in {'total too high': {'customer_pays_rwf': 14_001},
                              'platform keeps too much': {'platform_keeps_rwf': 2_376},
                              'restaurant paid too little': {'restaurant_receives_rwf': 10_624},
                              'parts differ from the total': {'food_rwf': 12_499}}.items():
            with self.subTest(label), self.assertRaises(demo.DemoError):
                demo.check_money({**good, **change})

    def test_no_float_arithmetic_in_the_seed_and_demo_code(self):
        for name in ('seed.py', 'demo.py'):
            source = (ROOT / 'app' / name).read_text(encoding='utf-8')
            self.assertNotRegex(source, r'\bfloat\(|\bDecimal\b|\*\s*0\.\d', name)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class DemoDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.url, self.drop = pg_testdb.create_migrated_database()
        self.addCleanup(self.drop)
        self.engine = sa.create_engine(self.url, poolclass=sa.pool.NullPool)
        self.addCleanup(self.engine.dispose)
        self.data = seed.load_demo_data()

    def count(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).scalar()

    def seeded(self):
        with self.engine.begin() as c:
            return seed.seed_demo(c, NOW)

    # --- seed ------------------------------------------------------------------------------------
    def test_seed_creates_the_accounts_restaurants_and_menus(self):
        created = self.seeded()
        self.assertEqual(self.count("SELECT count(*) FROM users WHERE role='admin'"), 1)
        self.assertEqual(self.count("SELECT count(*) FROM users WHERE role='customer'"), 1)
        self.assertEqual(self.count("SELECT count(*) FROM users WHERE role='courier'"), 1)
        self.assertEqual(self.count("SELECT count(*) FROM users WHERE role='restaurant'"), 2)
        self.assertEqual(self.count('SELECT count(*) FROM restaurants'), 2)
        self.assertEqual(self.count('SELECT count(*) FROM menu_items WHERE available'), 5)
        self.assertEqual(self.count('SELECT count(*) FROM restaurants WHERE lat IS NOT NULL AND lng IS NOT NULL'), 2)
        self.assertEqual(self.count("SELECT commission_bps FROM restaurants WHERE id='demo-r1'"), 1500)
        self.assertEqual(self.count("SELECT price_rwf FROM menu_items WHERE id='demo-r1-m1'"), 4500)
        self.assertEqual(self.count("SELECT status FROM couriers WHERE user_id='demo-courier-1'"), 'approved')
        self.assertTrue(self.count("SELECT online FROM couriers WHERE user_id='demo-courier-1'"))  # ready for orders
        self.assertEqual(created, {'users': 5, 'restaurants': 2, 'menu_items': 5, 'couriers': 1})
        self.assertEqual(self.count("SELECT count(*) FROM menu_items WHERE description <> '' AND ingredients <> ''"), 5)

    def test_seeding_twice_changes_nothing_the_second_time(self):
        self.seeded()
        again = self.seeded()
        self.assertEqual(again, {'users': 0, 'restaurants': 0, 'menu_items': 0, 'couriers': 0})
        self.assertEqual(self.count('SELECT count(*) FROM users'), 5)
        self.assertEqual(self.count('SELECT count(*) FROM menu_items'), 5)

    def test_seeding_does_not_overwrite_what_an_owner_changed(self):
        self.seeded()
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE menu_items SET price_rwf = 5000, available = false, description = 'Mine' "
                              "WHERE id = 'demo-r1-m1'"))
        self.seeded()
        self.assertEqual(self.count("SELECT description FROM menu_items WHERE id='demo-r1-m1'"), 'Mine')
        self.assertEqual(self.count("SELECT price_rwf FROM menu_items WHERE id='demo-r1-m1'"), 5000)
        self.assertEqual(self.count("SELECT available FROM menu_items WHERE id='demo-r1-m1'"), False)

    def test_the_seeded_courier_is_really_approved(self):
        self.seeded()
        with self.engine.begin() as c:
            self.assertEqual(kyc.list_offers(c, 'demo-courier-1'), [])
            self.assertEqual(kyc.get_application(c, 'demo-courier-1')['status'], 'approved')
            self.assertEqual(self.count("SELECT count(*) FROM courier_events WHERE courier_id='demo-courier-1' "
                                        "AND event='approved'"), 1)

    # --- the scripted order ---------------------------------------------------------------------------
    def run_once(self, **kw):
        with self.engine.begin() as c:
            return demo.run_demo(c, NOW, **kw)

    def test_the_demo_takes_one_order_from_placement_to_delivery(self):
        result = self.run_once()
        order = result['order']
        self.assertEqual((order['status'], order['payment_status']), ('delivered', 'paid'))
        self.assertEqual([s['actor'] for s in result['steps']],
                         ['customer', 'customer', 'restaurant', 'restaurant', 'restaurant', 'courier', 'courier', 'courier'])
        self.assertEqual([s['status'] for s in result['steps']],
                         ['placed', 'paid', 'accepted', 'preparing', 'ready', 'claimed', 'picked_up', 'delivered'])
        with self.engine.connect() as c:
            events = [e for (e,) in c.execute(sa.text(
                'SELECT event FROM order_events WHERE order_id = :o ORDER BY id'), {'o': order['id']})]
        for needed in ('accepted', 'preparing', 'ready', 'courier_assigned', 'picked_up', 'delivered'):
            self.assertIn(needed, events)

    def test_the_money_lines_add_up(self):
        m = self.run_once()['money']
        for key in ('food_rwf', 'delivery_fee_rwf', 'tip_rwf', 'customer_pays_rwf', 'commission_rwf',
                    'restaurant_receives_rwf', 'courier_pay_rwf', 'courier_gets_rwf', 'platform_keeps_rwf'):
            self.assertIs(type(m[key]), int, key)
        self.assertEqual(m['food_rwf'], 2 * 4500 + 3500)
        self.assertEqual(m['customer_pays_rwf'], m['food_rwf'] + m['delivery_fee_rwf'] + m['tip_rwf'])
        self.assertEqual(m['restaurant_receives_rwf'], m['food_rwf'] - m['commission_rwf'])
        self.assertEqual(m['commission_rwf'], m['food_rwf'] * 1500 // 10_000)
        self.assertEqual(m['courier_gets_rwf'], m['courier_pay_rwf'] + m['tip_rwf'])
        self.assertEqual(m['platform_keeps_rwf'], m['commission_rwf'] + m['delivery_fee_rwf'] - m['courier_pay_rwf'])
        # Everything the customer paid goes to exactly one of the three parties.
        self.assertEqual(m['restaurant_receives_rwf'] + m['courier_gets_rwf'] + m['platform_keeps_rwf'],
                         m['customer_pays_rwf'])
        self.assertEqual(m['tip_rwf'], 500)

    def test_the_demo_uses_the_configured_rates_and_the_simulated_provider(self):
        result = self.run_once()
        pricing = load_pricing_config()
        order = result['order']
        self.assertEqual(order['courier_pay_rwf'], courier_pay_rwf(order['distance_m'], pricing))
        self.assertEqual(order['delivery_rwf'], delivery_fee_rwf(order['distance_m'], pricing))
        self.assertGreater(order['distance_m'], 0)
        self.assertEqual(self.count("SELECT count(*) FROM payments WHERE status='succeeded'"), 1)
        self.assertEqual(self.count("SELECT provider FROM payments LIMIT 1"), 'simulated')

    def test_the_demo_leaves_the_books_clean(self):
        self.run_once()
        with self.engine.begin() as c:
            report = reconciliation_report(c, NOW, PaymentsConfig(payment_timeout_seconds=120))
        for section in ('paid_not_delivered', 'delivered_not_paid', 'cancelled_needing_refund', 'refund_due_payments',
                        'stuck_pending_payments', 'mismatches'):
            self.assertEqual(report[section], [], section)

    def test_the_demo_can_run_again_and_makes_a_new_order_each_time(self):
        first, second = self.run_once()['order'], self.run_once()['order']
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(self.count("SELECT count(*) FROM orders WHERE status='delivered'"), 2)
        self.assertEqual(self.count('SELECT count(*) FROM users'), 5)

    def test_the_same_key_gives_the_same_order_not_a_second_charge(self):
        self.run_once(key='fixed-key-0001')
        with self.assertRaises(demo.DemoError):
            self.run_once(key='fixed-key-0001')  # that key already made an order: no second one, no second charge
        self.assertEqual(self.count("SELECT count(*) FROM orders"), 1)
        self.assertEqual(self.count("SELECT count(*) FROM payments"), 1)

    # --- command line ------------------------------------------------------------------------------------
    def cli(self, argv, env=None):
        out = io.StringIO()
        env = {'KE_DATABASE_URL': self.url} if env is None else env
        code = demo.main(argv, env=env, out=out)
        return code, out.getvalue()

    def test_the_command_refuses_to_write_without_yes(self):
        code, text = self.cli([])
        self.assertNotEqual(code, 0)
        self.assertIn('--yes', text)
        self.assertEqual(self.count('SELECT count(*) FROM users'), 0)

    def test_the_command_needs_a_database_url(self):
        code, text = self.cli(['--yes'], env={})
        self.assertNotEqual(code, 0)
        self.assertIn('KE_DATABASE_URL', text)

    def test_the_command_prints_each_step_and_the_money(self):
        code, text = self.cli(['--yes'])
        self.assertEqual(code, 0, text)
        for needle in ('Imizi Kitchen', 'accepted', 'ready', 'picked_up', 'delivered', 'You pay', 'Platform keeps',
                       'Courier gets', 'Restaurant receives', '12,500 RWF', 'Demo accounts'):
            self.assertIn(needle, text)
        self.assertNotIn(self.url, text)  # the database password is never printed
        self.assertEqual(self.count("SELECT count(*) FROM orders WHERE status='delivered'"), 1)


if __name__ == '__main__':
    unittest.main()
