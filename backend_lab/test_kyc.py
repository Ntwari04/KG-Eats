"""Courier KYC: application states, admin review, offers and claims (app/kyc.py).

Done when only an approved courier sees offers. A suspended courier gets no new
offers and finishes any job already in progress; a job claimed but not yet
picked up is released for someone else.
The pure tests always run; the database tests need Postgres (see pg_testdb.py).
"""
import itertools
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import availability, kyc  # noqa: E402
from app.kyc import ApplicationNotFound, KycStateError  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app.claims import ClaimUnavailable, claim_order

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
STATUSES = ['pending', 'approved', 'rejected', 'suspended']
DOCS_MOTO = {'id': 'files/id-1.jpg', 'licence': 'files/lic-1.jpg', 'selfie': 'files/selfie-1.jpg'}
DOCS_FOOT = {'id': 'files/id-2.jpg', 'selfie': 'files/selfie-2.jpg'}


def secs(n):
    return timedelta(seconds=n)


class PureTests(unittest.TestCase):
    def test_required_documents(self):
        self.assertEqual(kyc.required_documents('motorbike'), {'id', 'licence', 'selfie'})
        self.assertEqual(kyc.required_documents('bicycle'), {'id', 'selfie'})
        self.assertEqual(kyc.required_documents('on_foot'), {'id', 'selfie'})
        for bad in ('car', '', None, 'Motorbike'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                kyc.required_documents(bad)

    def test_status_values_match_the_plan(self):
        self.assertEqual(list(kyc.STATUSES), STATUSES)

    def test_every_pair_of_statuses(self):
        legal = {('pending', 'approved'), ('pending', 'rejected'), ('approved', 'suspended'),
                 ('suspended', 'approved'), ('rejected', 'pending')}
        for frm, to in itertools.product(STATUSES, STATUSES):
            with self.subTest(frm=frm, to=to):
                self.assertEqual(kyc.can_move(frm, to), (frm, to) in legal)

    def test_unknown_status_rejected(self):
        with self.assertRaises(ValueError):
            kyc.can_move('banned', 'approved')

    def test_only_approved_may_take_offers(self):
        self.assertEqual([s for s in STATUSES if kyc.may_take_offers(s)], ['approved'])
        self.assertFalse(kyc.may_take_offers(None))


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class KycTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=30)
        cls.n = 0
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES ('admin-1','admin'),"
                              "('owner-1','restaurant'),('buyer','customer')"))
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','owner-1','Imizi Kitchen',1500)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    # --- helpers ---------------------------------------------------------------
    def user(self, role='customer'):
        type(self).n += 1
        uid = f'{role}-{self.n}'
        with self.engine.begin() as c:
            c.execute(sa.text('INSERT INTO users (id, role) VALUES (:i,:r)'), {'i': uid, 'r': role})
        return uid

    def apply(self, uid, vehicle='motorbike', docs=None, name='Jean Claude', payout='0788123456',
              now=NOW):
        docs = docs if docs is not None else (DOCS_MOTO if vehicle == 'motorbike' else DOCS_FOOT)
        with self.engine.begin() as c:
            return kyc.submit_application(c, uid, name, vehicle, payout, docs, now)

    def decide(self, action, courier, admin='admin-1', reason=None, now=NOW):
        with self.engine.begin() as c:
            return getattr(kyc, action)(c, admin, courier, reason, now)

    def courier(self, status='approved', vehicle='motorbike'):
        """A user taken through the real flow to `status`."""
        uid = self.user()
        self.apply(uid, vehicle)
        if status == 'pending':
            return uid
        if status == 'rejected':
            self.decide('reject_courier', uid, reason='ID unreadable')
            return uid
        self.decide('approve_courier', uid)
        with self.engine.begin() as c:  # an approved courier who is on shift
            availability.set_online(c, uid, True, NOW)
        if status == 'suspended':
            self.decide('suspend_courier', uid, reason='Complaint')
        return uid

    def app_of(self, uid):
        with self.engine.begin() as c:
            return kyc.get_application(c, uid)

    def role_of(self, uid):
        return self.one('SELECT role FROM users WHERE id=:i', i=uid)[0]

    def one(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).one()

    def all(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).all()

    def ready_order(self, status='ready', courier=None, payment='paid'):
        type(self).n += 1
        with self.engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO orders (id,customer_id,restaurant_id,courier_id,address,subtotal_rwf,"
                "delivery_rwf,commission_rwf,total_rwf,status,idempotency_key,request_hash,"
                "tip_rwf,courier_pay_rwf,platform_take_rwf,distance_m,created_at,payment_status) VALUES "
                "(:o,'buyer','r1',:d,'Secret street 1',9000,1400,1350,10700,:s,:k,'h',300,1150,1600,"
                "3000,now(),:p)"), {'o': f'ord-{self.n}', 'd': courier, 's': status, 'k': f'key-{self.n}', 'p': payment})
        return f'ord-{self.n}'

    def claim(self, courier, order):
        with self.engine.begin() as c:
            return claim_order(c, courier, order)

    def offers(self, courier):
        with self.engine.begin() as c:
            return kyc.list_offers(c, courier)

    # --- applying ----------------------------------------------------------------
    def test_motorbike_application_is_pending(self):
        uid = self.user()
        result = self.apply(uid, 'motorbike')
        self.assertEqual(result['status'], 'pending')
        app = self.app_of(uid)
        self.assertEqual((app['status'], app['vehicle'], app['full_name']),
                         ('pending', 'motorbike', 'Jean Claude'))
        self.assertEqual(sorted(app['documents']), ['id', 'licence', 'selfie'])
        self.assertEqual(self.role_of(uid), 'customer')  # not a courier until approved

    def test_bicycle_and_on_foot_need_only_id_and_selfie(self):
        for vehicle in ('bicycle', 'on_foot'):
            with self.subTest(vehicle=vehicle):
                uid = self.user()
                self.assertEqual(self.apply(uid, vehicle)['status'], 'pending')
                self.assertEqual(sorted(self.app_of(uid)['documents']), ['id', 'selfie'])

    def test_payout_number_is_normalised(self):
        uid = self.user()
        self.apply(uid, payout='078 812 3456')
        self.assertEqual(self.one('SELECT payout_phone FROM couriers WHERE user_id=:i', i=uid)[0],
                         '+250788123456')

    def test_no_application_means_none(self):
        self.assertIsNone(self.app_of(self.user()))

    def test_wrong_documents_rejected_and_nothing_saved(self):
        cases = {
            'motorbike without licence': ('motorbike', {'id': 'a', 'selfie': 'b'}),
            'motorbike without selfie': ('motorbike', {'id': 'a', 'licence': 'b'}),
            'bicycle without selfie': ('bicycle', {'id': 'a'}),
            'bicycle with licence': ('bicycle', {'id': 'a', 'selfie': 'b', 'licence': 'c'}),
            'unknown kind': ('bicycle', {'id': 'a', 'selfie': 'b', 'passport': 'c'}),
            'empty reference': ('bicycle', {'id': '', 'selfie': 'b'}),
            'blank reference': ('bicycle', {'id': '   ', 'selfie': 'b'}),
            'non-text reference': ('bicycle', {'id': 5, 'selfie': 'b'}),
            'no documents': ('bicycle', {}),
            'documents not a dict': ('bicycle', ['id', 'selfie']),
        }
        before = self.one('SELECT COUNT(*) FROM couriers')[0]
        for label, (vehicle, docs) in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.apply(self.user(), vehicle, docs)
        self.assertEqual(self.one('SELECT COUNT(*) FROM couriers')[0], before)

    def test_bad_name_vehicle_or_payout_rejected(self):
        for label, kw in {'short name': dict(name='J'), 'blank name': dict(name='   '),
                          'long name': dict(name='x' * 101), 'vehicle car': dict(vehicle='car'),
                          'bad payout': dict(payout='12345'), 'foreign payout': dict(payout='+254788123456'),
                          'no payout': dict(payout=None)}.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.apply(self.user(), **kw)

    def test_only_customers_can_apply(self):
        for role in ('restaurant', 'admin'):
            with self.subTest(role=role), self.assertRaises(PermissionError):
                self.apply(self.user(role))
        with self.assertRaises(PermissionError):
            self.apply('nobody')

    def test_cannot_apply_twice_or_after_a_decision_that_stands(self):
        for status in ('pending', 'approved', 'suspended'):
            with self.subTest(status=status), self.assertRaises(KycStateError):
                self.apply(self.courier(status))

    # --- admin review ----------------------------------------------------------------
    def test_review_queue_lists_by_status_oldest_first(self):
        first, second = self.courier('pending'), self.user()
        self.apply(second, 'bicycle', now=NOW + secs(60))
        with self.engine.begin() as c:
            pending = [a['user_id'] for a in kyc.list_applications(c, 'admin-1', 'pending')]
            approved = [a['user_id'] for a in kyc.list_applications(c, 'admin-1', 'approved')]
        self.assertLess(pending.index(first), pending.index(second))
        self.assertNotIn(first, approved)

    def test_review_shows_documents_and_vehicle(self):
        uid = self.courier('pending')
        with self.engine.begin() as c:
            entry = next(a for a in kyc.list_applications(c, 'admin-1', 'pending') if a['user_id'] == uid)
        self.assertEqual((entry['vehicle'], entry['documents']['licence']), ('motorbike', 'files/lic-1.jpg'))

    def test_review_invalid_status_filter(self):
        with self.engine.begin() as c, self.assertRaises(ValueError):
            kyc.list_applications(c, 'admin-1', 'banned')

    def test_only_admins_can_review_or_decide(self):
        uid = self.courier('pending')
        for who in (self.user('customer'), self.user('restaurant'), uid, 'nobody'):
            with self.subTest(who=who):
                with self.engine.begin() as c, self.assertRaises(PermissionError):
                    kyc.list_applications(c, who, 'pending')
                for action in ('approve_courier', 'reject_courier', 'suspend_courier', 'reinstate_courier'):
                    with self.assertRaises(PermissionError):
                        self.decide(action, uid, admin=who, reason='x')
        self.assertEqual(self.app_of(uid)['status'], 'pending')

    # --- decisions ----------------------------------------------------------------
    def test_approve(self):
        uid = self.courier('pending')
        result = self.decide('approve_courier', uid, now=NOW + secs(5))
        self.assertEqual(result['status'], 'approved')
        self.assertEqual(self.role_of(uid), 'courier')
        row = self.one('SELECT status, decided_by, decided_at FROM couriers WHERE user_id=:i', i=uid)
        self.assertEqual((row.status, row.decided_by, row.decided_at), ('approved', 'admin-1', NOW + secs(5)))

    def test_reject_needs_a_reason_and_keeps_the_applicant_a_customer(self):
        uid = self.courier('pending')
        for bad in (None, '', '   ', 'x' * 301):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.decide('reject_courier', uid, reason=bad)
        self.assertEqual(self.app_of(uid)['status'], 'pending')
        self.decide('reject_courier', uid, reason='Selfie is blurry')
        app = self.app_of(uid)
        self.assertEqual((app['status'], app['decision_reason']), ('rejected', 'Selfie is blurry'))
        self.assertEqual(self.role_of(uid), 'customer')

    def test_rejected_applicant_can_reapply_with_new_documents(self):
        uid = self.courier('rejected')
        self.apply(uid, 'bicycle', now=NOW + secs(100))
        app = self.app_of(uid)
        self.assertEqual((app['status'], app['vehicle'], app['decision_reason']), ('pending', 'bicycle', None))
        self.assertEqual(sorted(app['documents']), ['id', 'selfie'])  # old licence gone
        self.decide('approve_courier', uid)
        self.assertEqual(self.app_of(uid)['status'], 'approved')

    def test_suspend_and_reinstate(self):
        uid = self.courier('approved')
        for bad in (None, '  '):
            with self.assertRaises(ValueError):
                self.decide('suspend_courier', uid, reason=bad)
        self.decide('suspend_courier', uid, reason='Customer complaint')
        app = self.app_of(uid)
        self.assertEqual((app['status'], app['decision_reason']), ('suspended', 'Customer complaint'))
        self.decide('reinstate_courier', uid)
        self.assertEqual(self.app_of(uid)['status'], 'approved')
        self.assertEqual(self.role_of(uid), 'courier')

    def test_illegal_decisions_are_refused(self):
        refused = [('pending', 'suspend_courier'), ('pending', 'reinstate_courier'),
                   ('approved', 'approve_courier'), ('approved', 'reject_courier'),
                   ('approved', 'reinstate_courier'), ('rejected', 'approve_courier'),
                   ('rejected', 'suspend_courier'), ('rejected', 'reinstate_courier'),
                   ('suspended', 'approve_courier'), ('suspended', 'reject_courier'),
                   ('suspended', 'suspend_courier')]
        for status, action in refused:
            with self.subTest(status=status, action=action):
                uid = self.courier(status)
                with self.assertRaises(KycStateError):
                    self.decide(action, uid, reason='because')
                self.assertEqual(self.app_of(uid)['status'], status)

    def test_deciding_on_someone_who_never_applied(self):
        for action in ('approve_courier', 'reject_courier', 'suspend_courier', 'reinstate_courier'):
            with self.subTest(action=action), self.assertRaises(ApplicationNotFound):
                self.decide(action, self.user(), reason='x')
        with self.assertRaises(ApplicationNotFound):
            self.decide('approve_courier', 'no-such-user')
        self.assertTrue(issubclass(ApplicationNotFound, KycStateError))  # callers that catch the old error still work

    def test_every_step_is_recorded(self):
        uid = self.user()
        self.apply(uid)
        self.decide('approve_courier', uid, now=NOW + secs(1))
        self.decide('suspend_courier', uid, reason='Complaint', now=NOW + secs(2))
        self.decide('reinstate_courier', uid, now=NOW + secs(3))
        rows = self.all('SELECT actor_id, event, reason FROM courier_events WHERE courier_id=:i ORDER BY id', i=uid)
        self.assertEqual([tuple(r) for r in rows],
                         [(uid, 'submitted', None), ('admin-1', 'approved', None),
                          ('admin-1', 'suspended', 'Complaint'), ('admin-1', 'reinstated', None)])

    # --- offers and claims: only approved couriers ------------------------------------
    def test_only_approved_couriers_see_offers(self):
        self.ready_order()
        for status in ('pending', 'rejected', 'suspended'):
            with self.subTest(status=status), self.assertRaises(PermissionError):
                self.offers(self.courier(status))
        for who in (self.user('customer'), self.user('restaurant'), 'nobody'):
            with self.subTest(who=who), self.assertRaises(PermissionError):
                self.offers(who)
        self.assertGreaterEqual(len(self.offers(self.courier('approved'))), 1)

    def test_offers_are_ready_unclaimed_orders_with_pay_and_no_address(self):
        approved = self.courier('approved')
        ready, placed = self.ready_order(), self.ready_order('placed')
        taken = self.ready_order(courier=self.courier('approved'))
        offers = {o['order_id']: o for o in self.offers(approved)}
        self.assertIn(ready, offers)
        self.assertNotIn(placed, offers)
        self.assertNotIn(taken, offers)
        offer = offers[ready]
        self.assertEqual((offer['courier_pay_rwf'], offer['tip_rwf'], offer['distance_m'],
                          offer['restaurant_name']), (1150, 300, 3000, 'Imizi Kitchen'))
        shown = ' '.join(str(v) for v in offer.values())
        self.assertNotIn('Secret street', shown)
        self.assertNotIn('buyer', shown)
        self.assertEqual(set(offer), {'order_id', 'restaurant_name', 'distance_m',
                                      'courier_pay_rwf', 'tip_rwf'})

    def test_an_order_that_is_not_paid_is_never_offered(self):
        approved = self.courier('approved')
        paid = self.ready_order()
        unpaid = [self.ready_order(payment=p) for p in ('unpaid', 'pending', 'failed', 'refund_pending', 'refunded')]
        offered = {o['order_id'] for o in self.offers(approved)}
        self.assertIn(paid, offered)
        self.assertFalse(offered & set(unpaid))

    def test_a_suspended_courier_stops_seeing_offers(self):
        uid = self.courier('approved')
        self.ready_order()
        self.assertTrue(self.offers(uid))
        self.decide('suspend_courier', uid, reason='Complaint')
        with self.assertRaises(PermissionError):
            self.offers(uid)
        self.decide('reinstate_courier', uid)
        self.assertEqual(self.offers(uid), [])  # reinstated, but offline until they switch themselves on
        with self.engine.begin() as c:
            availability.set_online(c, uid, True, NOW)
        self.assertTrue(self.offers(uid))

    def test_only_approved_couriers_can_claim(self):
        for status in ('pending', 'rejected', 'suspended'):
            with self.subTest(status=status):
                order = self.ready_order()
                with self.assertRaises(PermissionError):
                    self.claim(self.courier(status), order)
                self.assertIsNone(self.one('SELECT courier_id FROM orders WHERE id=:o', o=order)[0])
        order = self.ready_order()
        who = self.courier('approved')
        self.claim(who, order)
        self.assertEqual(self.one('SELECT courier_id FROM orders WHERE id=:o', o=order)[0], who)

    # --- suspension and jobs --------------------------------------------------------
    def test_suspending_releases_unstarted_jobs_but_not_jobs_in_progress(self):
        uid, on_the_road = self.courier('approved'), self.courier('approved')  # one active job each
        waiting = self.ready_order(courier=uid)                       # claimed, not picked up
        done = self.ready_order('delivered', uid)
        underway = self.ready_order('picked_up', on_the_road)         # already on the road
        result = self.decide('suspend_courier', uid, reason='Complaint')
        self.assertEqual(result['released_order_ids'], [waiting])
        self.assertEqual(self.decide('suspend_courier', on_the_road, reason='Complaint')['released_order_ids'], [])
        owner = lambda o: self.one('SELECT courier_id FROM orders WHERE id=:o', o=o)[0]  # noqa: E731
        self.assertIsNone(owner(waiting))
        self.assertEqual((owner(underway), owner(done)), (on_the_road, uid))
        self.assertEqual(self.one('SELECT status FROM orders WHERE id=:o', o=waiting)[0], 'ready')
        events = self.all("SELECT actor_id, event FROM order_events WHERE order_id=:o AND event='courier_released'",
                          o=waiting)
        self.assertEqual([tuple(e) for e in events], [('admin-1', 'courier_released')])

    def test_released_job_goes_to_another_courier_and_stays_off_the_suspended_one(self):
        first, other = self.courier('approved'), self.courier('approved')
        order = self.ready_order(courier=first)
        self.decide('suspend_courier', first, reason='Complaint')
        self.assertIn(order, [o['order_id'] for o in self.offers(other)])
        self.claim(other, order)
        self.decide('reinstate_courier', first)  # reinstating does not hand the job back
        self.assertEqual(self.one('SELECT courier_id FROM orders WHERE id=:o', o=order)[0], other)

    def test_suspension_racing_with_claims_never_leaves_a_job_with_a_suspended_courier(self):
        for round_no in range(8):
            with self.subTest(round=round_no):
                uid = self.courier('approved')
                orders = [self.ready_order() for _ in range(6)]
                barrier, errors = threading.Barrier(2), []

                def claimer():
                    barrier.wait(timeout=30)
                    for o in orders:
                        try:
                            self.claim(uid, o)
                        except (PermissionError, ClaimUnavailable):
                            pass
                        except Exception as exc:
                            errors.append(repr(exc))

                def suspender():
                    barrier.wait(timeout=30)
                    try:
                        self.decide('suspend_courier', uid, reason='Complaint')
                    except Exception as exc:
                        errors.append(repr(exc))

                threads = [threading.Thread(target=claimer), threading.Thread(target=suspender)]
                [t.start() for t in threads]
                [t.join(60) for t in threads]
                self.assertEqual(errors, [])
                self.assertEqual(self.app_of(uid)['status'], 'suspended')
                held = self.all("SELECT id FROM orders WHERE courier_id=:c AND status='ready'", c=uid)
                self.assertEqual(held, [])

    # --- schema ----------------------------------------------------------------------
    def test_schema_refuses_bad_values(self):
        uid = self.user()

        def insert(**over):
            row = dict(u=uid, n='Jean', v='motorbike', p='+250788123456', s='pending')
            row.update(over)
            with self.engine.begin() as c:
                c.execute(sa.text("INSERT INTO couriers (user_id, full_name, vehicle, payout_phone, status, "
                                  "submitted_at) VALUES (:u,:n,:v,:p,:s,now())"), row)

        for label, over in {'vehicle': dict(v='car'), 'status': dict(s='banned'),
                            'payout phone': dict(p='0788123456'), 'blank name': dict(n='')}.items():
            with self.subTest(label), self.assertRaises(sa.exc.IntegrityError):
                insert(**over)
        insert()
        with self.assertRaises(sa.exc.IntegrityError):  # one application per user
            insert()
        with self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO courier_documents VALUES (:u,'passport','x',now())"), {'u': uid})


if __name__ == '__main__':
    unittest.main()
