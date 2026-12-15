"""Reconciliation report: orders paid but not delivered, and the reverse, plus anything else
where money and orders disagree. Needs Postgres (see pg_testdb.py).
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
    from app.order_flow import move_order
    from app.payments.provider import SimulatedProvider
    from app.payments.service import PaymentsConfig, apply_outcome, start_payment
    from app.placement import place_order
    from app.pricing import load_pricing_config
    from app.reconciliation import reconciliation_report

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
CFG = None


def secs(n):
    return timedelta(seconds=n)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        # A fresh database per test: the report looks at everything in it.
        self.url, self.drop = pg_testdb.create_migrated_database()
        self.addCleanup(self.drop)
        self.engine = sa.create_engine(self.url, poolclass=sa.pool.NullPool)
        self.addCleanup(self.engine.dispose)
        self.provider, self.pricing, self.n = SimulatedProvider(), load_pricing_config(), 0
        self.cfg = PaymentsConfig(payment_timeout_seconds=120)
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES ('c1','customer'),('o1','restaurant'),"
                              "('courier-1','courier')"))
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','o1','Imizi Kitchen',1500)"))
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf) VALUES "
                              "('m1','r1','Isombe',4500)"))

    # --- builders ----------------------------------------------------------------
    def order(self, status='placed', payment=None, now=NOW):
        """An order (9,000 food, 3 km, 300 tip: total 10,700). payment: None, 'pending', 'paid',
        'failed', 'timed_out'."""
        self.n += 1
        with self.engine.begin() as c:
            oid = place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 2}], 'Kimironko market', 3000, 300,
                              f'recon-key-{self.n:05d}', self.pricing)['id']
            pid = None
            if payment:
                pid = start_payment(c, self.provider, 'c1', oid, '0788123456', now)['id']
                if payment != 'pending':
                    apply_outcome(c, pid, {'paid': 'succeeded'}.get(payment, payment), now)
            if status != 'placed':
                c.execute(sa.text('UPDATE orders SET status=:s WHERE id=:o'), {'s': status, 'o': oid})
        return oid, pid

    def report(self, now=NOW, since=None):
        with self.engine.begin() as c:
            return reconciliation_report(c, now, self.cfg, since)

    def ids(self, section, key='order_id', **kw):
        return {row[key] for row in self.report(**kw)[section]}

    def sql(self, sql, **kw):
        with self.engine.begin() as c:
            c.execute(sa.text(sql), kw)

    # --- the two lists the plan asks for ---------------------------------------------------
    def test_paid_but_not_delivered(self):
        accepted, _ = self.order('accepted', 'paid')
        ready, _ = self.order('ready', 'paid')
        picked, _ = self.order('picked_up', 'paid')
        placed_paid, _ = self.order('placed', 'paid')
        delivered, _ = self.order('delivered', 'paid')
        unpaid, _ = self.order('placed')
        self.assertEqual(self.ids('paid_not_delivered'), {accepted, ready, picked, placed_paid})
        self.assertNotIn(delivered, self.ids('paid_not_delivered'))
        self.assertNotIn(unpaid, self.ids('paid_not_delivered'))

    def test_delivered_but_not_paid(self):
        healthy, _ = self.order('delivered', 'paid')
        never_paid, _ = self.order('delivered')
        failed, _ = self.order('delivered', 'failed')
        timed_out, _ = self.order('delivered', 'timed_out')
        pending, _ = self.order('delivered', 'pending')
        self.assertEqual(self.ids('delivered_not_paid'), {never_paid, failed, timed_out, pending})
        self.assertNotIn(healthy, self.ids('delivered_not_paid'))

    def test_rows_show_what_a_person_needs_to_chase_them(self):
        oid, _ = self.order('delivered')
        row = next(r for r in self.report()['delivered_not_paid'] if r['order_id'] == oid)
        self.assertEqual((row['status'], row['payment_status'], row['total_rwf']), ('delivered', 'unpaid', 10_700))
        self.assertIn('created_at', row)

    def test_a_healthy_delivered_and_paid_order_is_in_no_list(self):
        oid, _ = self.order('delivered', 'paid')
        report = self.report()
        for section in ('paid_not_delivered', 'delivered_not_paid', 'cancelled_needing_refund',
                        'refund_due_payments', 'stuck_pending_payments', 'mismatches', 'conflicts'):
            self.assertEqual(report[section], [], section)

    # --- money that is owed back ----------------------------------------------------------------
    def test_cancelled_orders_that_were_paid_are_listed_for_refund(self):
        oid, _ = self.order('placed', 'paid')
        with self.engine.begin() as c:
            move_order(c, 'c1', oid, 'cancelled')
        unpaid_cancelled, _ = self.order('cancelled')
        self.assertEqual(self.ids('cancelled_needing_refund'), {oid})
        self.assertNotIn(unpaid_cancelled, self.ids('cancelled_needing_refund'))

    def test_refund_due_payments_are_listed(self):
        oid, p1 = self.order('placed', 'timed_out')
        with self.engine.begin() as c:
            start_payment(c, self.provider, 'c1', oid, '0788123456', NOW)
            apply_outcome(c, p1, 'succeeded', NOW + secs(300))
        rows = self.report()['refund_due_payments']
        self.assertEqual([(r['payment_id'], r['order_id'], r['amount_rwf']) for r in rows], [(p1, oid, 10_700)])

    # --- payments that are stuck or disagree ----------------------------------------------------------
    def test_pending_payments_past_the_timeout_are_flagged(self):
        stale, p_stale = self.order('placed', 'pending', NOW - secs(121))
        edge, p_edge = self.order('placed', 'pending', NOW - secs(120))
        fresh, _ = self.order('placed', 'pending', NOW - secs(119))
        flagged = self.ids('stuck_pending_payments', 'order_id')
        self.assertEqual(flagged, {stale, edge})

    def test_orders_and_payments_that_disagree_are_flagged(self):
        paid_no_payment, _ = self.order('placed')
        self.sql("UPDATE orders SET payment_status='paid' WHERE id=:o", o=paid_no_payment)
        paid_but_order_says_pending, p = self.order('placed', 'paid')
        self.sql("UPDATE orders SET payment_status='pending' WHERE id=:o", o=paid_but_order_says_pending)
        wrong_amount, p2 = self.order('placed', 'paid')
        self.sql('UPDATE payments SET amount_rwf = amount_rwf - 100 WHERE id=:p', p=p2)
        healthy, _ = self.order('placed', 'paid')
        problems = {(r['order_id'], r['problem']) for r in self.report()['mismatches']}
        self.assertEqual(problems, {
            (paid_no_payment, 'order is paid but has no successful payment'),
            (paid_but_order_says_pending, 'payment succeeded but the order is not marked paid'),
            (wrong_amount, 'payment amount differs from the order total')})

    def test_conflicting_callbacks_are_listed(self):
        oid, pid = self.order('placed', 'paid')
        with self.engine.begin() as c:
            apply_outcome(c, pid, 'failed', NOW + secs(5))
        rows = self.report()['conflicts']
        self.assertEqual([(r['payment_id'], r['event']) for r in rows], [(pid, 'conflict:failed')])

    # --- totals that must balance -----------------------------------------------------------------------
    def test_totals_cover_delivered_and_paid_orders_and_balance(self):
        self.order('delivered', 'paid')
        self.order('delivered', 'paid')
        self.order('accepted', 'paid')       # not delivered yet: not counted
        self.order('delivered')              # not paid: not counted
        t = self.report()['totals']
        self.assertEqual((t['orders'], t['food_rwf'], t['delivery_rwf'], t['tip_rwf'], t['total_rwf']),
                         (2, 18_000, 2_800, 600, 21_400))
        self.assertEqual((t['commission_rwf'], t['courier_pay_rwf'], t['platform_take_rwf'],
                          t['restaurant_receives_rwf']), (2_700, 2_300, 3_200, 15_300))
        self.assertEqual(t['money_collected_rwf'], 21_400)
        self.assertTrue(t['balanced'])
        self.assertEqual(t['total_rwf'], t['restaurant_receives_rwf'] + t['courier_pay_rwf'] + t['tip_rwf']
                         + t['platform_take_rwf'])

    def test_totals_are_flagged_when_they_do_not_balance(self):
        oid, _ = self.order('delivered', 'paid')
        self.sql('ALTER TABLE orders DROP CONSTRAINT ck_orders_platform_take')
        self.sql('UPDATE orders SET platform_take_rwf = platform_take_rwf + 1 WHERE id=:o', o=oid)
        self.assertFalse(self.report()['totals']['balanced'])

    def test_empty_database(self):
        report = self.report()
        for section in ('paid_not_delivered', 'delivered_not_paid', 'cancelled_needing_refund',
                        'refund_due_payments', 'stuck_pending_payments', 'mismatches', 'conflicts'):
            self.assertEqual(report[section], [])
        self.assertEqual(report['totals']['orders'], 0)
        self.assertEqual(report['totals']['total_rwf'], 0)
        self.assertTrue(report['totals']['balanced'])

    # --- the daily window ----------------------------------------------------------------------------------
    def test_since_limits_the_report_to_orders_created_from_then_on(self):
        old, _ = self.order('delivered')
        recent, _ = self.order('delivered')
        self.sql("UPDATE orders SET created_at=:t WHERE id=:o", t=NOW - secs(86_400 * 2), o=old)
        self.sql("UPDATE orders SET created_at=:t WHERE id=:o", t=NOW - secs(60), o=recent)
        self.assertEqual(self.ids('delivered_not_paid'), {old, recent})
        self.assertEqual(self.ids('delivered_not_paid', since=NOW - secs(3600)), {recent})

    def test_reporting_changes_nothing(self):
        self.order('delivered')
        self.order('accepted', 'paid')
        tables = ('orders', 'payments', 'payment_events', 'order_events', 'users')

        def counts():
            with self.engine.connect() as c:
                return [c.execute(sa.text(f'SELECT COUNT(*) FROM {t}')).scalar() for t in tables]

        before = counts()
        self.report()
        self.report()
        self.assertEqual(counts(), before)

    def test_report_says_when_and_from_where(self):
        report = self.report(since=NOW - secs(10))
        self.assertEqual((report['generated_at'], report['since']), (NOW, NOW - secs(10)))


if __name__ == '__main__':
    unittest.main()
