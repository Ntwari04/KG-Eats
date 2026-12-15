"""Courier online/offline (PATCH /courier/online): who may switch, and what offline means.

Offline: no offers listed, no new claim. It never touches a job already taken, and it costs the courier
nothing. Only an approved courier may go online; a suspended one is taken offline.

Needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app import availability, kyc
    from app.claims import CourierOffline, claim_order

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class OnlineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users VALUES ('cust','customer'),('owner','restaurant'),"
                              "('boss','admin'),('plain','customer')"))
            for cid, status in (('ok', 'approved'), ('pend', 'pending'), ('rej', 'rejected'), ('sus', 'suspended')):
                c.execute(sa.text("INSERT INTO users VALUES (:i,'courier')"), {'i': cid})
                c.execute(sa.text(
                    "INSERT INTO couriers (user_id, full_name, vehicle, payout_phone, status, submitted_at) "
                    "VALUES (:i,'Test Courier','motorbike','+250788123456',:s,now())"), {'i': cid, 's': status})
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','owner','R',1500)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status='delivered' WHERE status IN ('ready','picked_up') "
                              "AND courier_id IS NOT NULL"))
            c.execute(sa.text("UPDATE couriers SET online = false, online_changed_at = NULL"))

    def make_order(self, courier=None):
        with self.engine.begin() as c:
            n = c.execute(sa.text('SELECT COUNT(*) FROM orders')).scalar()
            c.execute(sa.text(
                "INSERT INTO orders (id,customer_id,restaurant_id,courier_id,address,subtotal_rwf,"
                "delivery_rwf,commission_rwf,total_rwf,status,idempotency_key,request_hash,"
                "tip_rwf,courier_pay_rwf,platform_take_rwf,distance_m,payment_status) "
                "VALUES (:o,'cust','r1',:d,'a',1000,1500,150,2500,'ready',:k,'h',0,1150,500,3000,'paid')"),
                {'o': f'order-{n}', 'd': courier, 'k': f'key-{n}'})
        return f'order-{n}'

    def set_online(self, who, online, now=NOW):
        with self.engine.begin() as c:
            return availability.set_online(c, who, online, now)

    def flag(self, who):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT online, online_changed_at FROM couriers WHERE user_id=:i'),
                             {'i': who}).one()

    def offers(self, who):
        with self.engine.begin() as c:
            return kyc.list_offers(c, who)

    def test_a_courier_starts_offline(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users VALUES ('fresh','courier')"))
            c.execute(sa.text(
                "INSERT INTO couriers (user_id, full_name, vehicle, payout_phone, status, submitted_at) "
                "VALUES ('fresh','Fresh One','bicycle','+250788123456','approved',now())"))
        self.assertEqual(self.flag('fresh')[0], False)

    def test_an_approved_courier_goes_online_and_offline(self):
        self.assertEqual(self.set_online('ok', True), {'online': True})
        self.assertEqual(tuple(self.flag('ok')), (True, NOW))
        later = NOW + timedelta(hours=2)
        self.assertEqual(self.set_online('ok', False, later), {'online': False})
        self.assertEqual(tuple(self.flag('ok')), (False, later))

    def test_saying_the_same_thing_twice_changes_nothing(self):
        self.set_online('ok', True)
        self.assertEqual(self.set_online('ok', True, NOW + timedelta(hours=1)), {'online': True})
        self.assertEqual(self.flag('ok')[1], NOW)  # the time of the real change stays
        self.assertEqual(self.set_online('rej', False), {'online': False})

    def test_only_an_approved_courier_may_go_online(self):
        for who in ('pend', 'rej', 'sus'):
            with self.subTest(who):
                with self.assertRaises(PermissionError):
                    self.set_online(who, True)
                self.assertEqual(self.flag(who)[0], False)

    def test_someone_who_never_applied_cannot_switch(self):
        for who in ('plain', 'nobody'):
            with self.subTest(who), self.assertRaises(PermissionError):
                self.set_online(who, True)

    def test_the_switch_must_be_a_real_boolean(self):
        for bad in ('true', 1, None, 'on'):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.set_online('ok', bad)

    def test_an_offline_courier_sees_no_offers(self):
        self.make_order()
        self.assertEqual(self.offers('ok'), [])
        self.set_online('ok', True)
        self.assertEqual(len(self.offers('ok')), 1)
        self.set_online('ok', False)
        self.assertEqual(self.offers('ok'), [])

    def test_an_offline_courier_cannot_claim(self):
        oid = self.make_order()
        with self.engine.begin() as c, self.assertRaises(CourierOffline):
            claim_order(c, 'ok', oid)
        with self.engine.connect() as c:
            self.assertIsNone(c.execute(sa.text('SELECT courier_id FROM orders WHERE id=:o'), {'o': oid}).scalar())
        self.set_online('ok', True)
        with self.engine.begin() as c:
            claim_order(c, 'ok', oid)

    def test_going_offline_keeps_the_job_already_taken(self):
        self.set_online('ok', True)
        oid = self.make_order()
        with self.engine.begin() as c:
            claim_order(c, 'ok', oid)
        self.set_online('ok', False)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text('SELECT courier_id FROM orders WHERE id=:o'), {'o': oid}).scalar(), 'ok')

    def test_suspending_takes_a_courier_offline_and_reinstating_does_not_bring_them_back(self):
        self.set_online('ok', True)
        with self.engine.begin() as c:
            kyc.suspend_courier(c, 'boss', 'ok', 'checking', NOW)
        self.assertEqual(self.flag('ok')[0], False)
        with self.engine.begin() as c:
            kyc.reinstate_courier(c, 'boss', 'ok', 'cleared', NOW)
        self.assertEqual(self.flag('ok')[0], False)
        self.assertEqual(self.set_online('ok', True), {'online': True})

    def test_a_suspended_courier_can_always_switch_off(self):
        self.assertEqual(self.set_online('sus', False), {'online': False})

    def test_the_database_will_not_hold_an_unapproved_courier_online(self):
        for who in ('pend', 'rej', 'sus'):
            with self.subTest(who), self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
                c.execute(sa.text("UPDATE couriers SET online = true WHERE user_id = :i"), {'i': who})


if __name__ == '__main__':
    unittest.main()
