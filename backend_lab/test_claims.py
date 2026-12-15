"""Courier claim on Postgres: many couriers, one offer, exactly one winner.

Needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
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
    from app.claims import ClaimUnavailable, CourierBusy, claim_order


def ids(prefix, n):
    return [f'{prefix}-{i}' for i in range(n)]


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class ClaimTests(unittest.TestCase):
    COURIERS = 30

    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=cls.COURIERS + 5)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users VALUES ('cust','customer'),('owner','restaurant'),"
                              "('boss','admin')"))
            for cid in ids('courier', cls.COURIERS):
                c.execute(sa.text("INSERT INTO users VALUES (:i,'courier')"), {'i': cid})
                c.execute(sa.text(
                    "INSERT INTO couriers (user_id, full_name, vehicle, payout_phone, status, online, submitted_at) "
                    "VALUES (:i,'Test Courier','motorbike','+250788123456','approved',true,now())"), {'i': cid})
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','owner','R',1500)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def tearDown(self):  # a courier holds one active job, so finish whatever a test left on the road
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status='delivered' WHERE status IN ('ready','picked_up') "
                              "AND courier_id IS NOT NULL"))

    def make_order(self, status='ready', courier=None, payment='paid'):
        with self.engine.begin() as c:
            n = c.execute(sa.text('SELECT COUNT(*) FROM orders')).scalar()
            oid = f'order-{n}'
            c.execute(sa.text(
                "INSERT INTO orders (id,customer_id,restaurant_id,courier_id,address,subtotal_rwf,"
                "delivery_rwf,commission_rwf,total_rwf,status,idempotency_key,request_hash,"
                "tip_rwf,courier_pay_rwf,platform_take_rwf,distance_m,payment_status) "
                "VALUES (:o,'cust','r1',:d,'a',1000,1500,150,2500,:s,:k,'h',0,1150,500,3000,:p)"),
                {'o': oid, 'd': courier, 's': status, 'k': f'key-{n}', 'p': payment})
        return oid

    def row(self, oid):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT status, courier_id FROM orders WHERE id=:o'),
                             {'o': oid}).one()

    def events(self, oid):
        with self.engine.connect() as c:
            return c.execute(sa.text(
                "SELECT actor_id FROM order_events WHERE order_id=:o AND event='courier_assigned'"),
                {'o': oid}).scalars().all()

    def claim(self, courier, oid):
        with self.engine.begin() as c:
            return claim_order(c, courier, oid)

    def race(self, oid):
        """All couriers claim `oid` at the same instant. Returns the winners."""
        couriers = ids('courier', self.COURIERS)
        barrier = threading.Barrier(len(couriers))
        winners, errors = [], []

        def worker(courier):
            try:
                with self.engine.connect() as conn:
                    barrier.wait(timeout=30)
                    with conn.begin():
                        claim_order(conn, courier, oid)
                winners.append(courier)
            except ClaimUnavailable:
                pass
            except Exception as exc:  # anything else is a bug, not a lost race
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(c,)) for c in couriers]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        return winners

    def test_many_couriers_one_winner(self):
        for round_no in range(10):
            with self.subTest(round=round_no):
                oid = self.make_order()
                winners = self.race(oid)
                self.assertEqual(len(winners), 1, winners)
                self.assertEqual(self.row(oid).courier_id, winners[0])
                self.assertEqual(self.events(oid), winners)
                self.set_status(oid, 'delivered')  # the winner is free for the next round

    def test_second_claim_after_win_fails(self):
        oid = self.make_order()
        self.claim('courier-0', oid)
        for who in ('courier-0', 'courier-1'):
            with self.subTest(who=who), self.assertRaises(ClaimUnavailable):
                self.claim(who, oid)
        self.assertEqual(self.row(oid).courier_id, 'courier-0')
        self.assertEqual(self.events(oid), ['courier-0'])

    def test_only_ready_orders_can_be_claimed(self):
        for status in ('placed', 'accepted', 'preparing', 'picked_up', 'delivered', 'cancelled'):
            with self.subTest(status=status):
                oid = self.make_order(status)
                with self.assertRaises(ClaimUnavailable):
                    self.claim('courier-0', oid)
                self.assertIsNone(self.row(oid).courier_id)
                self.assertEqual(self.events(oid), [])

    def test_an_order_that_is_not_paid_cannot_be_claimed(self):
        for payment in ('unpaid', 'pending', 'failed', 'refund_pending', 'refunded'):
            with self.subTest(payment=payment):
                oid = self.make_order(payment=payment)
                with self.assertRaises(ClaimUnavailable):
                    self.claim('courier-18', oid)
                self.assertIsNone(self.row(oid).courier_id)
                self.assertEqual(self.events(oid), [])
        self.claim('courier-18', self.make_order(payment='paid'))  # the same courier is not blocked by the refusals

    def test_unknown_order(self):
        with self.assertRaises(ClaimUnavailable):
            self.claim('courier-0', 'no-such-order')

    def test_only_couriers_can_claim(self):
        oid = self.make_order()
        for who in ('cust', 'owner', 'boss', 'nobody'):
            with self.subTest(who=who), self.assertRaises(PermissionError):
                self.claim(who, oid)
        self.assertIsNone(self.row(oid).courier_id)

    def test_failed_claim_changes_nothing_in_the_transaction(self):
        oid = self.make_order()
        self.claim('courier-0', oid)
        with self.assertRaises(ClaimUnavailable):
            self.claim('courier-1', oid)
        self.assertEqual(self.row(oid).courier_id, 'courier-0')
        self.assertEqual(self.row(oid).status, 'ready')

    # --- one active job per courier (version 1 has no batching) ---------------------------------------------
    def set_status(self, oid, status):
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE orders SET status=:s WHERE id=:o'), {'s': status, 'o': oid})

    def test_a_courier_with_a_job_cannot_claim_another(self):
        first, second = self.make_order(), self.make_order()
        self.claim('courier-10', first)
        with self.assertRaises(CourierBusy):
            self.claim('courier-10', second)
        self.assertIsNone(self.row(second).courier_id)  # still on offer to everyone else
        self.assertEqual(self.events(second), [])
        self.claim('courier-11', second)  # another courier can still take it

    def test_a_busy_courier_error_is_a_claim_error_so_it_becomes_409(self):
        self.assertTrue(issubclass(CourierBusy, ClaimUnavailable))

    def test_the_job_stays_active_through_pickup_and_ends_on_delivery(self):
        first = self.make_order()
        self.claim('courier-12', first)
        self.set_status(first, 'picked_up')
        with self.assertRaises(CourierBusy):
            self.claim('courier-12', self.make_order())
        self.set_status(first, 'delivered')
        third = self.make_order()
        self.claim('courier-12', third)  # free again
        self.assertEqual(self.row(third).courier_id, 'courier-12')

    def test_a_cancelled_job_frees_the_courier(self):
        first = self.make_order()
        self.claim('courier-13', first)
        self.set_status(first, 'cancelled')
        self.claim('courier-13', self.make_order())

    def test_a_busy_refusal_leaves_the_callers_transaction_usable(self):
        first, second = self.make_order(), self.make_order()
        self.claim('courier-14', first)
        with self.engine.begin() as c:
            with self.assertRaises(CourierBusy):
                claim_order(c, 'courier-14', second)
            self.assertEqual(c.execute(sa.text('SELECT 1')).scalar(), 1)  # not an aborted transaction

    def test_the_database_itself_refuses_a_second_active_job(self):
        self.make_order('ready', courier='courier-16')
        for status in ('ready', 'picked_up'):
            with self.subTest(status=status), self.assertRaises(sa.exc.IntegrityError):
                self.make_order(status, courier='courier-16')
        self.make_order('delivered', courier='courier-16')  # finished jobs do not count
        self.make_order('cancelled', courier='courier-16')
        self.make_order('ready', courier='courier-17')  # someone else's job does not count

    def test_one_courier_claiming_many_orders_at_once_gets_exactly_one(self):
        orders = [self.make_order() for _ in range(8)]
        barrier = threading.Barrier(len(orders))
        won, errors = [], []

        def worker(oid):
            try:
                with self.engine.connect() as conn:
                    barrier.wait(timeout=30)
                    with conn.begin():
                        claim_order(conn, 'courier-15', oid)
                won.append(oid)
            except ClaimUnavailable:
                pass
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(o,)) for o in orders]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        self.assertEqual(len(won), 1, won)
        self.assertEqual([self.row(o).courier_id for o in orders].count('courier-15'), 1)


if __name__ == '__main__':
    unittest.main()
