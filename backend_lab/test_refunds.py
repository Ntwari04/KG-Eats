"""Recording refunds. A paid order that is cancelled, and a second payment that arrived late, are money owed back. An
admin sends it by hand (until real mobile money is connected) and records it here with a reason and the transaction
reference: once per payment, the full amount from the server, kept for good. Page tests; they need Postgres like the
other page tests.
"""
import re
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app import refunds, wallet
    from app.payments import service as payments
    from app.reconciliation import reconciliation_report
except ImportError:
    sa = None

GOOD = {'reason': 'Restaurant could not cook it', 'reference': 'MP240101.1234.A1'}


@unittest.skipUnless(READY, SKIP)
class RefundTests(PageHarness, unittest.TestCase):
    def owner_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300002'))
        return b

    def admin_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        return b

    def one(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).scalar()

    def cancelled_paid_order(self):
        customer = self.browser()
        oid = self.placed_order_id(customer)
        self.pay(customer, oid)
        self.assertEqual(self.owner_browser().post(f'/app/restaurant/orders/{oid}/reject').status_code, 303)
        pid = self.one('SELECT id FROM payments WHERE order_id = :o', o=oid)
        return customer, oid, pid

    def rows(self, pid):
        return self.one('SELECT count(*) FROM refunds WHERE payment_id = :p', p=pid)

    def record(self, pid, browser=None, **data):
        return (browser or self.admin_browser()).post(f'/app/admin/refunds/{pid}', data={**GOOD, **data})

    # --- who sees what ----------------------------------------------------------------------------------------
    def test_a_cancelled_paid_order_is_listed_with_what_the_admin_needs(self):
        _, oid, pid = self.cancelled_paid_order()
        page = self.admin_browser().get('/app/admin/refunds')
        self.assertEqual(page.status_code, 200, page.text)
        total = self.one('SELECT total_rwf FROM orders WHERE id = :o', o=oid)
        for needed in (oid[:8], f'{total:,} RWF', '788 123 456', 'Cancelled order', f'/app/admin/refunds/{pid}',
                       'name="reason"', 'name="reference"'):
            self.assertIn(needed, page.text)
        self.assertNotIn('name="amount', page.text)  # the server knows the amount

    def test_only_admins_reach_it(self):
        _, _, pid = self.cancelled_paid_order()
        for who in (self.browser(), self.owner_browser()):
            self.assertNotEqual(who.get('/app/admin/refunds').status_code, 200)
            self.assertNotEqual(self.record(pid, who).status_code, 303)
        self.assertEqual(self.rows(pid), 0)

    def test_the_admin_menu_links_to_it(self):
        self.assertIn('href="/app/admin/refunds"', self.admin_browser().get('/app/admin/payouts').text)

    # --- recording ---------------------------------------------------------------------------------------------
    def test_recording_marks_the_order_refunded_and_tells_the_customer(self):
        customer, oid, pid = self.cancelled_paid_order()
        total = self.one('SELECT total_rwf FROM orders WHERE id = :o', o=oid)
        r = self.record(pid, amount='1', amount_rwf='1')  # a sent amount is ignored
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid), 'refunded')
        with self.engine.connect() as c:
            row = c.execute(sa.text('SELECT * FROM refunds WHERE payment_id = :p'), {'p': pid}).mappings().one()
        self.assertEqual((row['order_id'], row['amount_rwf'], row['reason'], row['reference'], row['recorded_by']),
                         (oid, total, GOOD['reason'], GOOD['reference'], 'admin-1'))
        self.assertIn('Your payment has been refunded.', customer.get(f'/app/orders/{oid}').text)
        inbox = customer.get('/app/notifications').text
        self.assertIn('Refund sent', inbox)
        self.assertIn(f'{total:,} RWF', inbox)
        self.assertNotIn(GOOD['reason'], inbox)  # the reason is the admins' note
        page = self.admin_browser().get('/app/admin/refunds').text
        self.assertNotIn(f'action="/app/admin/refunds/{pid}"', page)
        self.assertIn(GOOD['reference'], page)  # in the list of refunds made
        self.assertEqual(self.one("SELECT count(*) FROM payment_events WHERE payment_id = :p AND event = 'refunded'",
                                  p=pid), 1)
        with self.engine.connect() as c:
            report = reconciliation_report(c, NOW, payments.load_payments_config())
        self.assertNotIn(oid, [r['order_id'] for r in report['cancelled_needing_refund']])
        self.assertEqual(report['mismatches'], [])

    def test_a_refund_is_recorded_only_once(self):
        _, oid, pid = self.cancelled_paid_order()
        self.assertEqual(self.record(pid).status_code, 303)
        again = self.record(pid, reference='ANOTHER-1')
        self.assertEqual(again.status_code, 409, again.text)
        self.assertIn('already recorded', again.text)
        self.assertEqual(self.rows(pid), 1)
        self.assertEqual(self.one("SELECT count(*) FROM notifications WHERE kind = 'refund_sent' AND link = :l",
                                  l=f'/app/orders/{oid}'), 1)

    def test_a_second_admin_waits_for_the_first_and_is_then_refused(self):
        _, _, pid = self.cancelled_paid_order()
        results = []

        def second():
            try:
                with self.engine.begin() as c:
                    refunds.record(c, 'admin-1', pid, GOOD['reason'], GOOD['reference'], NOW)
                results.append('ok')
            except Exception as exc:  # anything but a clean refusal fails the test below
                results.append(type(exc).__name__)
        with self.engine.begin() as first:  # recorded, not committed yet
            refunds.record(first, 'admin-1', pid, GOOD['reason'], GOOD['reference'], NOW)
            thread = threading.Thread(target=second)
            thread.start()
            thread.join(1)
            self.assertTrue(thread.is_alive(), 'the second admin did not wait')
        thread.join(60)
        self.assertEqual(results, ['RefundStateError'])
        self.assertEqual(self.rows(pid), 1)

    def test_the_service_itself_refuses_anyone_but_an_admin(self):
        _, oid, pid = self.cancelled_paid_order()
        uid = self.one('SELECT customer_id FROM orders WHERE id = :o', o=oid)
        for call in (lambda c: refunds.due(c, uid), lambda c: refunds.recent(c, uid),
                     lambda c: refunds.record(c, uid, pid, GOOD['reason'], GOOD['reference'], NOW)):
            with self.assertRaises(PermissionError), self.engine.begin() as c:
                call(c)
        self.assertEqual(self.rows(pid), 0)

    def test_a_reason_and_a_reference_are_required_and_plain(self):
        _, oid, pid = self.cancelled_paid_order()
        bad = ({'reason': ''}, {'reason': '    '}, {'reason': 'no'}, {'reason': 'x' * 301}, {'reference': ''},
               {'reference': 'ab'}, {'reference': 'x' * 101}, {'reason': 'fine\u202ereason here'},
               {'reference': 'MP\u200b1234'}, {'reason': 'two\nlines here'})
        for data in bad:
            with self.subTest(data=str(data)[:40]):
                r = self.record(pid, **data)
                self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self.rows(pid), 0)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid), 'refund_pending')
        r = self.record(pid, reason='Kitchen ran out', reference='x' * 101)
        self.assertIn('value="Kitchen ran out"', r.text)  # what they typed stays

    def test_nothing_is_recorded_for_money_that_is_not_owed_back(self):
        customer = self.browser()
        oid = self.placed_order_id(customer)
        self.pay(customer, oid)
        pid = self.one('SELECT id FROM payments WHERE order_id = :o', o=oid)
        r = self.record(pid)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.rows(pid), 0)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid), 'paid')
        self.assertEqual(self.record('no-such-payment').status_code, 404)

    def test_a_request_from_another_site_is_refused(self):
        _, _, pid = self.cancelled_paid_order()
        r = self.admin_browser().post(f'/app/admin/refunds/{pid}', data=GOOD, headers={'Origin': 'http://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.rows(pid), 0)

    def test_a_second_payment_that_arrived_late_can_be_refunded_and_the_order_stays_paid(self):
        customer = self.browser()
        oid = self.placed_order_id(customer)
        first = self.one('SELECT id FROM payments WHERE order_id = :o', o=oid)
        uid = self.one('SELECT customer_id FROM orders WHERE id = :o', o=oid)
        with self.engine.begin() as c:
            payments.apply_outcome(c, first, 'timed_out', NOW)
            payments.start_payment(c, self.provider, uid, oid, '0788123456', NOW)
            payments.apply_outcome(c, first, 'succeeded', NOW)
        self.pay(customer, oid)
        page = self.admin_browser().get('/app/admin/refunds').text
        self.assertIn('Second payment', page)
        self.assertIn(f'action="/app/admin/refunds/{first}"', page)
        self.assertEqual(self.record(first).status_code, 303)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid), 'paid')
        self.assertNotIn(f'action="/app/admin/refunds/{first}"', self.admin_browser().get('/app/admin/refunds').text)
        with self.engine.connect() as c:
            report = reconciliation_report(c, NOW, payments.load_payments_config())
        self.assertNotIn(first, [r['payment_id'] for r in report['refund_due_payments']])

    def test_a_wallet_order_refunds_itself_and_is_not_listed(self):
        b = self.browser()
        uid = self.api(b.cookies.get('ke_session'), 'GET', '/me').json()['id']
        with self.engine.begin() as c:
            wallet.set_pin(c, uid, '4827', self.auth.pin_secret(), self.wallet_on, NOW)
            wallet.credit(c, uid, 'top_up', 100_000, f'refunds-{uid}')
        self.add(b, 'm1')
        r, _ = self.place(b, method='wallet', pin='4827')
        self.assertEqual(r.status_code, 303, r.text)
        oid = re.search(r'/app/orders/([^/?]+)', r.headers['location']).group(1)
        self.owner_browser().post(f'/app/restaurant/orders/{oid}/reject')
        pid = self.one('SELECT id FROM payments WHERE order_id = :o', o=oid)
        self.assertNotIn(f'/app/admin/refunds/{pid}', self.admin_browser().get('/app/admin/refunds').text)
        self.assertEqual(self.record(pid).status_code, 409)

    def test_a_refund_record_cannot_be_changed_or_removed(self):
        _, _, pid = self.cancelled_paid_order()
        self.record(pid)
        for sql in ('UPDATE refunds SET amount_rwf = 1', 'DELETE FROM refunds'):
            with self.subTest(sql=sql), self.assertRaises(sa.exc.DBAPIError), self.engine.begin() as c:
                c.execute(sa.text(sql))


if __name__ == '__main__':
    unittest.main()
