"""Simulated payments: success, failure and timeout each leave the order in the right state.

Also: a duplicate or conflicting callback changes nothing, a retry never creates
a second order or a second payment, and money is never silently stuck.
The provider tests always run; the rest need Postgres (see pg_testdb.py).
"""
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.payments.provider import ProviderError, SimulatedProvider  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app.order_flow import OrderNotFound, move_order
    from app.payments.service import (PaymentStateError, PaymentsConfig, apply_outcome,
                                      expire_stale_payments, load_payments_config, place_and_pay,
                                      start_payment)
    from app.placement import place_order
    from app.pricing import load_pricing_config

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
PAYER = '0788123456'
PAYER_E164 = '+250788123456'
ITEMS = [{'item_id': 'm1', 'quantity': 2}]  # 9,000 food; 3 km; tip 300 -> total 10,700


def secs(n):
    return timedelta(seconds=n)


class ProviderTests(unittest.TestCase):
    def test_charge_returns_a_reference_and_remembers_the_call(self):
        p = SimulatedProvider()
        ref = p.charge('+250788123456', 10_700, 'pay-1')
        self.assertTrue(ref)
        self.assertEqual(p.charges, [('+250788123456', 10_700, 'pay-1')])
        self.assertEqual(p.name, 'simulated')

    def test_same_reference_gives_the_same_provider_reference(self):
        p = SimulatedProvider()
        self.assertEqual(p.charge('+250788123456', 100, 'pay-1'), p.charge('+250788123456', 100, 'pay-1'))
        self.assertNotEqual(p.charge('+250788123456', 100, 'pay-2'), p.charge('+250788123456', 100, 'pay-1'))

    def test_bad_charges_are_refused(self):
        p = SimulatedProvider()
        for args in [('+250788123456', 0, 'r'), ('+250788123456', -5, 'r'), ('+250788123456', 1.5, 'r'),
                     ('+250788123456', True, 'r'), ('+250788123456', 100, ''), ('bad', 100, 'r')]:
            with self.subTest(args=args), self.assertRaises(ProviderError):
                p.charge(*args)
        self.assertEqual(p.charges, [])

    def test_config_file(self):
        if pg_testdb.AVAILABLE:
            self.assertEqual(load_payments_config(), PaymentsConfig(payment_timeout_seconds=120))
            for bad in (0, -1, 1.5, True):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    PaymentsConfig(payment_timeout_seconds=bad)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class PaymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=30)
        cls.pricing = load_pricing_config()
        cls.n = 0
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES ('c1','customer'),('c2','customer'),"
                              "('o1','restaurant'),('a1','admin')"))
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','o1','Imizi Kitchen',1500)"))
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf) VALUES "
                              "('m1','r1','Isombe',4500)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        self.provider = SimulatedProvider()

    # --- helpers ---------------------------------------------------------------
    def key(self):
        type(self).n += 1
        return f'pay-key-{self.n:06d}'

    def place(self, customer='c1', **kw):
        args = dict(customer_id=customer, restaurant_id='r1', items=ITEMS, address='Kimironko market',
                    distance_m=3000, tip_rwf=300, key=self.key(), cfg=self.pricing)
        args.update(kw)
        with self.engine.begin() as c:
            return place_order(c, **args)['id']

    def pay(self, order, customer='c1', payer=PAYER, now=NOW):
        with self.engine.begin() as c:
            return start_payment(c, self.provider, customer, order, payer, now)

    def outcome(self, payment_id, outcome, now=NOW):
        with self.engine.begin() as c:
            return apply_outcome(c, payment_id, outcome, now)

    def order_row(self, order):
        return self.one('SELECT status, payment_status FROM orders WHERE id=:o', o=order)

    def payment_row(self, payment_id):
        return self.one('SELECT status, amount_rwf, payer_phone, provider, provider_ref FROM payments WHERE id=:p',
                        p=payment_id)

    def states(self, order, payment_id):
        o = self.order_row(order)
        return (o.status, o.payment_status, self.payment_row(payment_id).status)

    def one(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).one()

    def count(self, sql, **kw):
        return self.one(sql, **kw)[0]

    def events(self, payment_id):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT event FROM payment_events WHERE payment_id=:p ORDER BY id'),
                             {'p': payment_id}).scalars().all()

    # --- starting a payment ------------------------------------------------------
    def test_start_payment_makes_a_pending_payment_for_the_order_total(self):
        order = self.place()
        p = self.pay(order)
        self.assertEqual((p['status'], p['created']), ('pending', True))
        row = self.payment_row(p['id'])
        self.assertEqual((row.status, row.amount_rwf, row.payer_phone, row.provider),
                         ('pending', 10_700, PAYER_E164, 'simulated'))
        self.assertEqual(self.order_row(order).payment_status, 'pending')
        self.assertEqual(self.order_row(order).status, 'placed')
        self.assertEqual(self.provider.charges, [(PAYER_E164, 10_700, p['id'])])
        self.assertEqual(row.provider_ref, p['provider_ref'])

    def test_starting_again_returns_the_same_payment_and_charges_once(self):
        order = self.place()
        first, second = self.pay(order), self.pay(order)
        self.assertEqual((first['id'], second['created']), (second['id'], False))
        self.assertEqual(len(self.provider.charges), 1)
        self.assertEqual(self.count('SELECT COUNT(*) FROM payments WHERE order_id=:o', o=order), 1)

    def test_only_the_customer_can_pay_and_only_while_placed(self):
        order = self.place()
        with self.assertRaises(OrderNotFound):
            self.pay(order, customer='c2')
        with self.assertRaises(OrderNotFound):
            self.pay('no-such-order')
        for status in ('accepted', 'cancelled', 'delivered'):
            other = self.place()
            with self.engine.begin() as c:
                c.execute(sa.text('UPDATE orders SET status=:s WHERE id=:o'), {'s': status, 'o': other})
            with self.subTest(status=status), self.assertRaises(PaymentStateError):
                self.pay(other)
        self.assertEqual(self.provider.charges, [])

    def test_bad_payer_number_creates_nothing(self):
        order = self.place()
        for bad in ('12345', '', None, '+254788123456'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.pay(order, payer=bad)
        self.assertEqual(self.count('SELECT COUNT(*) FROM payments WHERE order_id=:o', o=order), 0)
        self.assertEqual(self.provider.charges, [])
        self.assertEqual(self.order_row(order).payment_status, 'unpaid')

    def test_provider_failure_leaves_no_payment_behind(self):
        class Down:
            name = 'simulated'

            def charge(self, *args):
                raise ProviderError('gateway down')

        order = self.place()
        with self.assertRaises(ProviderError), self.engine.begin() as c:
            start_payment(c, Down(), 'c1', order, PAYER, NOW)
        self.assertEqual(self.count('SELECT COUNT(*) FROM payments WHERE order_id=:o', o=order), 0)
        self.assertEqual(self.order_row(order).payment_status, 'unpaid')
        self.assertEqual(self.pay(order)['status'], 'pending')  # and the customer can try again

    # --- the three outcomes ----------------------------------------------------------
    def test_success_marks_the_order_paid(self):
        order = self.place()
        p = self.pay(order)
        result = self.outcome(p['id'], 'succeeded')
        self.assertEqual((result['applied'], result['status']), (True, 'succeeded'))
        self.assertEqual(self.states(order, p['id']), ('placed', 'paid', 'succeeded'))

    def test_failure_leaves_the_order_placed_and_unpaid_ready_for_a_retry(self):
        order = self.place()
        p = self.pay(order)
        self.outcome(p['id'], 'failed')
        self.assertEqual(self.states(order, p['id']), ('placed', 'failed', 'failed'))

    def test_timeout_is_treated_like_a_failure_for_the_order(self):
        order = self.place()
        p = self.pay(order)
        self.outcome(p['id'], 'timed_out')
        self.assertEqual(self.states(order, p['id']), ('placed', 'failed', 'timed_out'))

    def test_retry_after_failure_or_timeout_makes_a_new_payment(self):
        for first in ('failed', 'timed_out'):
            with self.subTest(first=first):
                order = self.place()
                p1 = self.pay(order)
                self.outcome(p1['id'], first)
                p2 = self.pay(order)
                self.assertNotEqual(p1['id'], p2['id'])
                self.assertEqual(self.order_row(order).payment_status, 'pending')
                self.outcome(p2['id'], 'succeeded')
                self.assertEqual(self.states(order, p2['id']), ('placed', 'paid', 'succeeded'))
                self.assertEqual(self.payment_row(p1['id']).status, first)  # history kept
                self.assertEqual(self.count('SELECT COUNT(*) FROM payments WHERE order_id=:o', o=order), 2)

    def test_a_paid_order_cannot_be_paid_again(self):
        order = self.place()
        p = self.pay(order)
        self.outcome(p['id'], 'succeeded')
        again = self.pay(order)
        self.assertEqual((again['id'], again['created']), (p['id'], False))
        self.assertEqual(len(self.provider.charges), 1)

    def test_unknown_payment_and_outcome(self):
        with self.assertRaises(PaymentStateError):
            self.outcome('no-such-payment', 'succeeded')
        p = self.pay(self.place())
        for bad in ('success', '', None, 'refunded'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.outcome(p['id'], bad)

    # --- duplicate and conflicting callbacks ------------------------------------------------
    def test_duplicate_callbacks_change_nothing(self):
        for outcome, order_pay in (('succeeded', 'paid'), ('failed', 'failed'), ('timed_out', 'failed')):
            with self.subTest(outcome=outcome):
                order = self.place()
                p = self.pay(order)
                first = self.outcome(p['id'], outcome)
                second = self.outcome(p['id'], outcome, NOW + secs(5))
                self.assertEqual((first['applied'], second['applied']), (True, False))
                self.assertEqual(self.states(order, p['id']), ('placed', order_pay, outcome))
                self.assertEqual(self.events(p['id']), ['started', outcome, 'duplicate'])

    def test_conflicting_callback_after_a_final_outcome_is_ignored_and_recorded(self):
        for first, second in (('succeeded', 'failed'), ('succeeded', 'timed_out'), ('failed', 'succeeded'),
                              ('failed', 'timed_out')):
            with self.subTest(first=first, second=second):
                order = self.place()
                p = self.pay(order)
                self.outcome(p['id'], first)
                before = self.states(order, p['id'])
                result = self.outcome(p['id'], second)
                self.assertFalse(result['applied'])
                self.assertEqual(self.states(order, p['id']), before)
                self.assertIn(f'conflict:{second}', self.events(p['id']))

    def test_late_success_after_a_timeout_still_pays_the_order(self):
        order = self.place()
        p = self.pay(order)
        self.outcome(p['id'], 'timed_out')
        result = self.outcome(p['id'], 'succeeded', NOW + secs(300))
        self.assertTrue(result['applied'])
        self.assertEqual(self.states(order, p['id']), ('placed', 'paid', 'succeeded'))

    def test_late_success_while_another_payment_is_active_is_flagged_for_refund(self):
        order = self.place()
        p1 = self.pay(order)
        self.outcome(p1['id'], 'timed_out')
        p2 = self.pay(order)  # the customer tried again
        result = self.outcome(p1['id'], 'succeeded', NOW + secs(300))  # the first one actually went through
        self.assertEqual(result['status'], 'refund_due')
        self.assertEqual(self.payment_row(p1['id']).status, 'refund_due')
        self.assertEqual(self.order_row(order).payment_status, 'pending')  # second attempt still open
        self.outcome(p2['id'], 'succeeded')
        self.assertEqual(self.order_row(order).payment_status, 'paid')
        self.assertEqual(self.count("SELECT COUNT(*) FROM payments WHERE order_id=:o AND status='succeeded'",
                                    o=order), 1)

    def test_only_one_active_payment_per_order_in_the_database(self):
        order = self.place()
        self.pay(order)
        with self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO payments (id, order_id, provider, provider_ref, payer_phone, amount_rwf, status, "
                "created_at, updated_at) VALUES ('dup', :o, 'simulated', 'x', '+250788123456', 100, 'pending', "
                "now(), now())"), {'o': order})

    # --- cancelling and refunds -----------------------------------------------------------------
    def test_cancelling_an_unpaid_order_needs_no_refund(self):
        order = self.place()
        with self.engine.begin() as c:
            move_order(c, 'c1', order, 'cancelled')
        self.assertEqual(tuple(self.order_row(order)), ('cancelled', 'unpaid'))

    def test_cancelling_a_paid_order_marks_a_refund_pending(self):
        for who, actor in (('customer', 'c1'), ('restaurant', 'o1')):
            with self.subTest(who=who):
                order = self.place()
                p = self.pay(order)
                self.outcome(p['id'], 'succeeded')
                with self.engine.begin() as c:
                    move_order(c, actor, order, 'cancelled')
                self.assertEqual(tuple(self.order_row(order)), ('cancelled', 'refund_pending'))

    def test_success_arriving_after_the_order_was_cancelled_marks_a_refund_pending(self):
        order = self.place()
        p = self.pay(order)
        with self.engine.begin() as c:
            move_order(c, 'c1', order, 'cancelled')
        self.outcome(p['id'], 'succeeded')
        self.assertEqual(tuple(self.order_row(order)), ('cancelled', 'refund_pending'))

    def test_failure_arriving_after_the_order_was_cancelled_leaves_nothing_to_refund(self):
        order = self.place()
        p = self.pay(order)
        with self.engine.begin() as c:
            move_order(c, 'c1', order, 'cancelled')
        self.outcome(p['id'], 'failed')
        self.assertEqual(tuple(self.order_row(order)), ('cancelled', 'failed'))

    # --- timeouts -----------------------------------------------------------------------------------
    def test_stale_pending_payments_are_timed_out(self):
        cfg = PaymentsConfig(payment_timeout_seconds=120)
        old, fresh = self.place(), self.place()
        po = self.pay(old, now=NOW)
        pf = self.pay(fresh, now=NOW + secs(100))
        with self.engine.begin() as c:
            expired = expire_stale_payments(c, NOW + secs(120), cfg)
        self.assertIn(po['id'], expired)
        self.assertNotIn(pf['id'], expired)
        self.assertEqual(self.states(old, po['id']), ('placed', 'failed', 'timed_out'))
        self.assertEqual(self.states(fresh, pf['id']), ('placed', 'pending', 'pending'))
        with self.engine.begin() as c:
            self.assertEqual(expire_stale_payments(c, NOW + secs(120), cfg), [])  # nothing left to do

    def test_sweep_does_not_touch_finished_payments(self):
        cfg = PaymentsConfig(payment_timeout_seconds=120)
        order = self.place()
        p = self.pay(order)
        self.outcome(p['id'], 'succeeded')
        with self.engine.begin() as c:
            self.assertNotIn(p['id'], expire_stale_payments(c, NOW + secs(9999), cfg))
        self.assertEqual(self.states(order, p['id']), ('placed', 'paid', 'succeeded'))

    # --- idempotent order creation: one order, one payment -----------------------------------------------
    def place_and_pay(self, key, customer='c1', payer=PAYER, **kw):
        args = dict(customer_id=customer, restaurant_id='r1', items=ITEMS, address='Kimironko market',
                    distance_m=3000, tip_rwf=300, key=key, cfg=self.pricing, payer_phone=payer, now=NOW)
        args.update(kw)
        with self.engine.begin() as c:
            return place_and_pay(c, self.provider, **args)

    def test_same_request_twice_makes_one_order_and_one_payment(self):
        key = self.key()
        a, b = self.place_and_pay(key), self.place_and_pay(key)
        self.assertEqual(a['order']['id'], b['order']['id'])
        self.assertEqual(a['payment']['id'], b['payment']['id'])
        self.assertEqual((a['payment']['created'], b['payment']['created']), (True, False))
        self.assertEqual(self.count('SELECT COUNT(*) FROM orders WHERE idempotency_key=:k', k=key), 1)
        self.assertEqual(self.count('SELECT COUNT(*) FROM payments WHERE order_id=:o', o=a['order']['id']), 1)
        self.assertEqual(len(self.provider.charges), 1)
        self.assertEqual(a['order']['payment_status'], 'pending')

    def test_ten_simultaneous_retries_make_one_order_and_one_payment(self):
        key, barrier = self.key(), threading.Barrier(10)
        results, errors = [], []

        def worker():
            try:
                with self.engine.connect() as conn:
                    barrier.wait(timeout=30)
                    with conn.begin():
                        results.append(place_and_pay(conn, self.provider, 'c1', 'r1', ITEMS, 'Kimironko market',
                                                     3000, 300, key, self.pricing, PAYER, NOW))
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(10)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual({r['order']['id'] for r in results}, {results[0]['order']['id']})
        self.assertEqual({r['payment']['id'] for r in results}, {results[0]['payment']['id']})
        self.assertEqual(self.count('SELECT COUNT(*) FROM orders WHERE idempotency_key=:k', k=key), 1)
        self.assertEqual(self.count('SELECT COUNT(*) FROM payments WHERE order_id=:o',
                                    o=results[0]['order']['id']), 1)
        self.assertEqual(len(self.provider.charges), 1)

    def test_changed_retry_is_rejected(self):
        key = self.key()
        self.place_and_pay(key)
        for change in ({'payer': '0791234567'}, {'tip_rwf': 0}, {'address': 'Somewhere else entirely'},
                       {'items': [{'item_id': 'm1', 'quantity': 3}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.place_and_pay(key, **change)
        self.assertEqual(len(self.provider.charges), 1)

    def test_bad_payer_number_means_no_order_either(self):
        key = self.key()
        with self.assertRaises(ValueError):
            self.place_and_pay(key, payer='12345')
        self.assertEqual(self.count('SELECT COUNT(*) FROM orders WHERE idempotency_key=:k', k=key), 0)
        self.assertEqual(self.provider.charges, [])

    def test_provider_failure_means_no_order_and_the_retry_works(self):
        class Down:
            name = 'simulated'

            def charge(self, *args):
                raise ProviderError('gateway down')

        key = self.key()
        with self.assertRaises(ProviderError), self.engine.begin() as c:
            place_and_pay(c, Down(), 'c1', 'r1', ITEMS, 'Kimironko market', 3000, 300, key, self.pricing, PAYER, NOW)
        self.assertEqual(self.count('SELECT COUNT(*) FROM orders WHERE idempotency_key=:k', k=key), 0)
        self.assertEqual(self.place_and_pay(key)['payment']['status'], 'pending')

    def test_retry_after_a_failed_payment_returns_the_same_order_without_a_new_charge(self):
        key = self.key()
        first = self.place_and_pay(key)
        self.outcome(first['payment']['id'], 'failed')
        again = self.place_and_pay(key)
        self.assertEqual(again['order']['id'], first['order']['id'])
        self.assertEqual(again['payment']['id'], first['payment']['id'])
        self.assertEqual(again['payment']['status'], 'failed')
        self.assertEqual(len(self.provider.charges), 1)  # paying again is a separate, explicit step

    def test_customers_do_not_share_keys(self):
        key = self.key()
        a, b = self.place_and_pay(key), self.place_and_pay(key, customer='c2')
        self.assertNotEqual(a['order']['id'], b['order']['id'])
        self.assertNotEqual(a['payment']['id'], b['payment']['id'])

    # --- amounts add up --------------------------------------------------------------------------------------
    def test_the_payment_amount_always_equals_the_order_total(self):
        for tip in (0, 100, 999):
            for distance in (0, 500, 3000, 9999):
                with self.subTest(tip=tip, distance=distance):
                    r = self.place_and_pay(self.key(), tip_rwf=tip, distance_m=distance)
                    amount = self.payment_row(r['payment']['id']).amount_rwf
                    self.assertEqual(amount, r['order']['total_rwf'])


if __name__ == '__main__':
    unittest.main()
