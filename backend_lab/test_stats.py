"""Admin stats and live operations (app/stats.py, config/operations.json).

Totals come from delivered, paid orders only and match the money split; the live board shows
what is happening now, with alerts for orders that have waited too long. The pure tests always
run; the database tests need Postgres (see pg_testdb.py).
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import stats  # noqa: E402
from app.stats import OperationsConfig  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app import availability, earnings
    from app.payments.service import load_payments_config
    from app.placement import place_order
    from app.pricing import load_pricing_config, order_split

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
CFG = OperationsConfig(no_courier_minutes=5, restaurant_slow_minutes=10, late_order_minutes=60, live_orders_limit=6,
                       sweep_stale_minutes=5)


def mins(n):
    return timedelta(minutes=n)


class ConfigTests(unittest.TestCase):
    GOOD = {'no_courier_minutes': 5, 'restaurant_slow_minutes': 10, 'late_order_minutes': 60, 'live_orders_limit': 20,
            'sweep_stale_minutes': 5}

    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'operations.json'
            path.write_text(json.dumps(data))
            return stats.load_operations_config(path)

    def test_the_shipped_file_loads(self):
        cfg = stats.load_operations_config()
        self.assertGreater(cfg.no_courier_minutes, 0)
        self.assertGreater(cfg.live_orders_limit, 0)

    def test_loader_reads_the_values(self):
        self.assertEqual(self.load(self.GOOD), OperationsConfig(5, 10, 60, 20, 5))

    def test_bad_files_are_refused(self):
        missing = dict(self.GOOD)
        del missing['late_order_minutes']
        cases = {'missing': missing, 'unknown key': {**self.GOOD, 'x': 1},
                 'float': {**self.GOOD, 'no_courier_minutes': 5.5}, 'string': {**self.GOOD, 'no_courier_minutes': '5'},
                 'bool': {**self.GOOD, 'live_orders_limit': True}, 'zero minutes': {**self.GOOD, 'no_courier_minutes': 0},
                 'negative': {**self.GOOD, 'restaurant_slow_minutes': -1}, 'zero limit': {**self.GOOD, 'live_orders_limit': 0},
                 'huge limit': {**self.GOOD, 'live_orders_limit': 501},
                 'late before slow': {**self.GOOD, 'late_order_minutes': 9},
                 'zero stale': {**self.GOOD, 'sweep_stale_minutes': 0}, 'text stale': {**self.GOOD, 'sweep_stale_minutes': '5'},
                 'huge stale': {**self.GOOD, 'sweep_stale_minutes': 7 * 24 * 60 + 1}}
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.load(data)

    def test_alert_rules_by_themselves(self):
        a = stats.alert_for
        self.assertIsNone(a('placed', 3, 3, CFG))
        self.assertEqual(a('placed', 10, 10, CFG), 'restaurant_slow')  # exactly the threshold counts
        self.assertIsNone(a('placed', 9, 9, CFG))
        self.assertEqual(a('ready', 5, 5, CFG), 'no_courier')
        self.assertIsNone(a('ready', 4, 4, CFG))
        self.assertEqual(a('preparing', 20, 60, CFG), 'late')
        self.assertIsNone(a('preparing', 20, 59, CFG))
        self.assertEqual(a('ready', 6, 70, CFG), 'no_courier')  # the more specific alert wins over "late"
        self.assertEqual(a('picked_up', 3, 61, CFG), 'late')
        self.assertIsNone(a('delivered', 500, 500, CFG))
        self.assertIsNone(a('cancelled', 500, 500, CFG))


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class StatsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url)
        cls.pricing = load_pricing_config()
        cls.payments_cfg = load_payments_config()
        cls.n = 0
        with cls.engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO users (id, role, phone) VALUES ('admin','admin','+250788500001'),"
                "('cust','customer','+250788500002'),('owner','restaurant','+250788500003'),"
                "('owner2','restaurant','+250788500006'),"
                "('cour','courier','+250788500004'),('cour2','courier','+250788500005')"))
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps) VALUES "
                              "('r1','owner','Imizi Kitchen',1500),('r2','owner2','Moto Burger',1000)"))
            c.execute(sa.text("INSERT INTO menu_items (id, restaurant_id, name, price_rwf) VALUES "
                              "('m1','r1','Isombe',4500),('m2','r2','Burger',6500)"))
            for uid, name in (('cour', 'Eric Mugisha'), ('cour2', 'Claudine Uwase')):
                c.execute(sa.text(
                    "INSERT INTO couriers (user_id, full_name, vehicle, payout_phone, status, submitted_at) "
                    "VALUES (:i,:n,'motorbike','+250788123456','approved',now())"), {'i': uid, 'n': name})

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):  # every test starts from an empty set of orders (event tables only grow, so they are bypassed)
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            for table in ('order_reviews', 'order_events', 'payment_events', 'payments', 'order_items', 'orders'):
                c.execute(sa.text(f'DELETE FROM {table}'))
            c.execute(sa.text('UPDATE couriers SET online = false'))

    def make(self, status='placed', payment='paid', courier=None, restaurant='r1', food=9000, delivery=1400,
             tip=300, pay=1150, take=1600, since=0, created=None):
        """One order straight into the table. `since` = minutes ago it entered its current status.

        The database insists that take = commission + delivery - courier pay, so the commission follows from `take`.
        An order marked paid also gets its succeeded payment, as a real one would have."""
        commission = take - delivery + pay
        type(self).n += 1
        oid = f'o-{self.n:04d}'
        entered = NOW - mins(since)
        with self.engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO orders (id,customer_id,restaurant_id,courier_id,address,subtotal_rwf,delivery_rwf,"
                "commission_rwf,total_rwf,status,payment_status,idempotency_key,request_hash,tip_rwf,"
                "courier_pay_rwf,platform_take_rwf,distance_m,created_at) VALUES "
                "(:o,'cust',:r,:c,'Secret street 1',:f,:d,:m,:t,:s,:p,:k,'h',:tip,:pay,:take,3000,:ca)"),
                {'o': oid, 'r': restaurant, 'c': courier, 'f': food, 'd': delivery, 'm': commission,
                 't': food + delivery + tip, 's': status, 'p': payment, 'k': f'k-{self.n}', 'tip': tip, 'pay': pay,
                 'take': take, 'ca': created or entered})
            c.execute(sa.text("INSERT INTO order_events (order_id, actor_id, event, created_at) "
                              "VALUES (:o,'cust',:e,:t)"), {'o': oid, 'e': status, 't': entered})
            if payment == 'paid':
                c.execute(sa.text(
                    "INSERT INTO payments (id, order_id, provider, provider_ref, payer_phone, amount_rwf, status, "
                    "created_at, updated_at) VALUES (:p,:o,'simulated',:p,'+250788123456',:a,'succeeded',:t,:t)"),
                    {'p': f'pay-{oid}', 'o': oid, 'a': food + delivery + tip, 't': entered})
        return oid

    def get(self, cfg=CFG, who='admin'):
        with self.engine.connect() as c:
            return stats.admin_stats(c, who, NOW, cfg, self.payments_cfg)

    # --- totals -----------------------------------------------------------------------------------
    def test_an_empty_platform_reports_zeros(self):
        s = self.get()
        self.assertEqual(s['delivered'], {'orders': 0, 'food_sales_rwf': 0, 'platform_earnings_rwf': 0})
        self.assertEqual(s['now'], {'orders_in_progress': 0, 'waiting_for_courier': 0, 'payments_to_reconcile': 0,
                                    'couriers_online': 0})
        self.assertEqual(s['live_orders'], [])
        self.assertEqual(s['generated_at'], NOW)

    def test_totals_count_delivered_and_paid_orders_only(self):
        self.make('delivered', food=9000, take=1600)
        self.make('delivered', food=4500, take=900, restaurant='r2')
        for status in ('placed', 'accepted', 'preparing', 'ready', 'picked_up', 'cancelled'):
            self.make(status, food=7777, take=7777)  # not delivered: never counted
        self.make('delivered', payment='unpaid', food=5555, take=5555)  # delivered without payment: money to chase
        self.make('delivered', payment='refunded', food=6666, take=6666)
        self.assertEqual(self.get()['delivered'], {'orders': 2, 'food_sales_rwf': 13_500, 'platform_earnings_rwf': 2500})

    def test_totals_are_whole_integers_and_leave_out_tips_and_courier_pay(self):
        self.make('delivered', food=9000, take=1600, tip=999_000, pay=888_000)
        s = self.get()['delivered']
        self.assertTrue(all(type(v) is int for v in s.values()))
        self.assertEqual((s['food_sales_rwf'], s['platform_earnings_rwf']), (9000, 1600))

    def test_totals_match_the_money_split_of_real_orders(self):
        picks = [(1300, 'r1', 300), (4100, 'r2', 0), (8000, 'r1', 1000)]
        expected_food = expected_take = 0
        for n, (distance, restaurant, tip) in enumerate(picks):
            item = 'm1' if restaurant == 'r1' else 'm2'
            with self.engine.begin() as c:
                order = place_order(c, 'cust', restaurant, [{'item_id': item, 'quantity': 2}], 'Kimironko market',
                                    distance, tip, f'stats-vector-{n:03d}', self.pricing)
                c.execute(sa.text("UPDATE orders SET status='delivered', payment_status='paid' WHERE id=:o"),
                          {'o': order['id']})
                bps = c.execute(sa.text('SELECT commission_bps FROM restaurants WHERE id=:r'), {'r': restaurant}).scalar()
            split = order_split(order['subtotal_rwf'], distance, tip, bps, self.pricing)
            expected_food += order['subtotal_rwf']
            expected_take += split.platform_take_rwf
        s = self.get()['delivered']
        self.assertEqual((s['orders'], s['food_sales_rwf'], s['platform_earnings_rwf']), (3, expected_food, expected_take))

    # --- numbers for now --------------------------------------------------------------------------
    def test_orders_in_progress_are_paid_and_not_finished(self):
        for status in ('placed', 'accepted', 'preparing', 'ready', 'picked_up'):
            self.make(status)
        self.make('placed', payment='unpaid')  # not real yet
        self.make('placed', payment='pending')
        self.make('delivered')
        self.make('cancelled')
        self.assertEqual(self.get()['now']['orders_in_progress'], 5)

    def test_waiting_for_courier_is_paid_ready_and_unclaimed(self):
        self.make('ready')
        self.make('ready')
        self.make('ready', courier='cour')  # taken
        self.make('ready', payment='unpaid')
        self.make('preparing')
        self.assertEqual(self.get()['now']['waiting_for_courier'], 2)

    def test_payments_to_reconcile_counts_the_problems_not_the_normal_in_flight_orders(self):
        self.make('picked_up')  # paid and on the way: normal
        self.assertEqual(self.get()['now']['payments_to_reconcile'], 0)
        self.make('delivered', payment='unpaid')  # money to chase
        self.make('cancelled', payment='paid')  # refund owed
        self.assertEqual(self.get()['now']['payments_to_reconcile'], 2)

    def test_couriers_online_counts_the_couriers_who_switched_themselves_on(self):
        self.make('ready', courier='cour')  # having a job does not make a courier "online"
        self.assertEqual(self.get()['now']['couriers_online'], 0)
        self.switch('cour', True)
        self.assertEqual(self.get()['now']['couriers_online'], 1)
        self.switch('cour2', True)
        self.assertEqual(self.get()['now']['couriers_online'], 2)
        self.switch('cour', False)
        self.assertEqual(self.get()['now']['couriers_online'], 1)

    def switch(self, who, online):
        with self.engine.begin() as c:
            availability.set_online(c, who, online, NOW)

    # --- the live board ---------------------------------------------------------------------------
    def test_live_orders_show_who_what_and_how_long_with_nothing_private(self):
        oid = self.make('picked_up', courier='cour', since=12)
        row = self.get()['live_orders'][0]
        self.assertEqual(row, {'order_id': oid, 'restaurant_name': 'Imizi Kitchen', 'courier_name': 'Eric Mugisha',
                               'status': 'picked_up', 'minutes_in_status': 12, 'alert': None})
        shown = json.dumps(row, default=str)
        for private in ('Secret street', 'cust', '+2507885', 'tip', '9000'):
            self.assertNotIn(private, shown)

    def test_an_order_with_no_courier_has_none_and_unpaid_orders_are_not_listed(self):
        waiting = self.make('placed')
        self.make('placed', payment='unpaid')
        rows = self.get()['live_orders']
        self.assertEqual([(r['order_id'], r['courier_name']) for r in rows], [(waiting, None)])

    def test_in_progress_orders_come_first_newest_first_then_the_latest_finished_ones(self):
        old_done = self.make('delivered', since=300)
        new_done = self.make('delivered', since=100)
        cancelled = self.make('cancelled', since=200)
        first = self.make('preparing', since=30)
        second = self.make('ready', since=3)
        self.assertEqual([r['order_id'] for r in self.get()['live_orders']],
                         [second, first, new_done, cancelled, old_done])

    def test_the_board_is_limited(self):
        for _ in range(CFG.live_orders_limit + 4):
            self.make('accepted', since=1)
        for _ in range(3):
            self.make('delivered', since=1)
        self.assertEqual(len(self.get()['live_orders']), CFG.live_orders_limit)
        self.assertTrue(all(r['status'] == 'accepted' for r in self.get()['live_orders']))
        self.assertEqual(self.get()['now']['orders_in_progress'], CFG.live_orders_limit + 4)  # the count is not limited

    def test_alerts_follow_how_long_an_order_has_waited_in_its_current_step(self):
        slow = self.make('placed', since=10)
        fine = self.make('placed', since=9)
        nobody = self.make('ready', since=5)
        late = self.make('preparing', since=3, created=NOW - mins(61))
        alert = {r['order_id']: r['alert'] for r in self.get()['live_orders']}
        self.assertEqual(alert[slow], 'restaurant_slow')
        self.assertIsNone(alert[fine])
        self.assertEqual(alert[nobody], 'no_courier')
        self.assertEqual(alert[late], 'late')

    def test_a_released_job_counts_its_wait_from_the_release(self):
        oid = self.make('ready', since=30)  # ready for 30 minutes, but a courier had it until a minute ago
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO order_events (order_id, actor_id, event, created_at) "
                              "VALUES (:o,'admin','courier_released',:t)"), {'o': oid, 't': NOW - mins(1)})
        row = self.get()['live_orders'][0]
        self.assertEqual((row['minutes_in_status'], row['alert']), (1, None))

    def test_alert_thresholds_come_from_the_config(self):
        self.make('placed', since=10)
        strict = OperationsConfig(1, 2, 3, 20, 5)
        relaxed = OperationsConfig(50, 60, 90, 20, 5)
        self.assertEqual(self.get(strict)['live_orders'][0]['alert'], 'restaurant_slow')
        self.assertIsNone(self.get(relaxed)['live_orders'][0]['alert'])

    # --- who may look -----------------------------------------------------------------------------
    def test_only_an_admin_may_ask(self):
        for who in ('cust', 'owner', 'cour', 'nobody'):
            with self.subTest(who=who), self.assertRaises(PermissionError):
                self.get(who=who)
        with self.engine.connect() as c:
            for who in ('cust', 'owner', 'cour'):
                with self.subTest(who=who), self.assertRaises(PermissionError):
                    stats.trend(c, who, NOW, 120)
                with self.subTest(who=who), self.assertRaises(PermissionError):
                    stats.top_restaurants(c, who)

    # --- the overview's charts and leader board ---------------------------------------------------
    def review(self, order_id, restaurant, stars):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM order_reviews WHERE order_id = :o'), {'o': order_id})
            c.execute(sa.text("INSERT INTO order_reviews (order_id, restaurant_id, user_id, stars) VALUES (:o,:r,'cust',:s)"),
                      {'o': order_id, 'r': restaurant, 's': stars})

    def test_the_week_counts_real_orders_by_local_day_and_platform_take_of_delivered_ones(self):
        today = (NOW + timedelta(minutes=120)).date()
        self.make('delivered', take=1600, created=NOW - timedelta(days=1))
        self.make('delivered', take=900, created=NOW - timedelta(days=1))
        self.make('placed', created=NOW)  # an order today, not yet delivered: counted as an order, earns nothing yet
        self.make('placed', payment='unpaid', created=NOW)  # never paid: not a real order
        self.make('delivered', take=5000, created=NOW - timedelta(days=30))  # outside the week
        with self.engine.connect() as c:
            t = stats.trend(c, 'admin', NOW, 120)
        yesterday = today - timedelta(days=1)
        self.assertEqual(t['orders'], {yesterday: 2, today: 1})
        self.assertEqual(t['revenue'], {yesterday: 2500})
        self.assertTrue(all(type(v) is int for v in list(t['orders'].values()) + list(t['revenue'].values())))

    def test_top_restaurants_rank_by_delivered_orders_with_sales_and_rating(self):
        a = self.make('delivered', food=9000, restaurant='r1')
        self.make('delivered', food=4000, restaurant='r1')
        b = self.make('delivered', food=6500, restaurant='r2')
        self.make('cancelled', food=99999, restaurant='r2')  # never counts
        self.review(a, 'r1', 5)
        self.review(b, 'r2', 3)
        with self.engine.connect() as c:
            top = stats.top_restaurants(c, 'admin')
        self.assertEqual([(r['name'], r['orders'], r['food_sales_rwf']) for r in top],
                         [('Imizi Kitchen', 2, 13000), ('Moto Burger', 1, 6500)])
        self.assertEqual((top[0]['rating_tenths'], top[0]['reviews']), (50, 1))

    def test_a_restaurant_summary_is_its_own_and_counts_like_the_payouts_page(self):
        today = (NOW + timedelta(minutes=120)).date()
        a = self.make('delivered', food=9000, restaurant='r1', created=NOW - timedelta(days=2))
        self.make('delivered', food=4000, restaurant='r1', created=NOW)
        self.make('preparing', food=3000, restaurant='r1')  # live now
        self.make('placed', food=3000, restaurant='r1', payment='unpaid')  # not real yet: not live
        self.make('delivered', food=6500, restaurant='r2')  # someone else's
        self.review(a, 'r1', 4)
        with self.engine.connect() as c:
            s = earnings.restaurant_summary(c, 'owner', NOW, 120)
            with self.assertRaises(PermissionError):
                earnings.restaurant_summary(c, 'cust', NOW, 120)
        self.assertEqual((s['delivered'], s['live'], s['rating_tenths'], s['reviews']), (2, 1, 40, 1))
        self.assertEqual(s['sales_by_day'], {today - timedelta(days=2): 9000, today: 4000})
        self.assertEqual(s['orders_by_day'], {today - timedelta(days=2): 1, today: 1})


    def test_on_time_counts_deliveries_within_the_late_limit_of_being_placed(self):
        # delivered 40 min after placing: on time; exactly 60: on time; 61: late (CFG.late_order_minutes = 60)
        self.make('delivered', restaurant='r1', created=NOW - mins(50), since=10)
        self.make('delivered', restaurant='r1', created=NOW - mins(70), since=10)
        self.make('delivered', restaurant='r2', created=NOW - mins(71), since=10)
        self.make('delivered', restaurant='r1', created=NOW - timedelta(days=40), since=40 * 24 * 60 - 30)  # too old
        self.make('preparing', restaurant='r1', created=NOW - mins(200))  # not delivered: not counted
        self.make('cancelled', restaurant='r1', created=NOW - mins(200))
        with self.engine.connect() as c:
            every = stats.on_time(c, NOW, 60)
            mine = stats.on_time(c, NOW, 60, owner_id='owner2')
            other = stats.on_time(c, NOW, 60, owner_id='owner')
        self.assertEqual(every, {'delivered': 3, 'on_time': 2, 'percent': 66})
        self.assertEqual(mine, {'delivered': 1, 'on_time': 0, 'percent': 0})
        self.assertEqual(other, {'delivered': 2, 'on_time': 2, 'percent': 100})

    def test_on_time_with_no_deliveries_has_no_percent(self):
        with self.engine.connect() as c:
            self.assertEqual(stats.on_time(c, NOW, 60), {'delivered': 0, 'on_time': 0, 'percent': None})


if __name__ == '__main__':
    unittest.main()
