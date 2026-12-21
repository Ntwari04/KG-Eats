"""A courier calls the customer: a Call button on the active delivery, only after pickup and until it is delivered.

The page never prints the customer's number. The button goes through the server, which checks the courier is
carrying this order right now, logs the call on the order's timeline and hands the phone's dialer a tel: link.
Page tests; they need Postgres like the other page tests.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None


@unittest.skipUnless(READY, SKIP)
class CourierCallTests(PageHarness, unittest.TestCase):
    def owner_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300002'))
        return b

    def courier(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.courier_token())
        return b

    def ready_order(self):
        customer = self.browser()
        self.add(customer, 'm1')
        r, _ = self.place(customer)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.pay(customer, oid)
        owner = self.owner_browser()
        for action in ('accept', 'preparing', 'ready'):
            self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/{action}').status_code, 303)
        return customer, oid

    def calls(self, oid):
        return self.one("SELECT COUNT(*) FROM order_events WHERE order_id = :o AND event = 'customer_called'", o=oid)[0]

    def test_the_call_button_shows_only_between_pickup_and_delivery(self):
        customer, oid = self.ready_order()
        courier = self.courier()
        self.assertEqual(courier.post(f'/app/courier/offers/{oid}/accept').status_code, 303)
        page = courier.get(f'/app/courier/orders/{oid}').text
        self.assertNotIn(f'/app/courier/orders/{oid}/call', page)  # still at the restaurant
        self.assertEqual(courier.get(f'/app/courier/orders/{oid}/call').status_code, 409)

        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/picked-up').status_code, 303)
        page = courier.get(f'/app/courier/orders/{oid}').text
        self.assertRegex(page, rf'<a class="btn [^"]*call-btn" href="/app/courier/orders/{oid}/call"[^>]*>')
        self.assertNotIn(customer.phone, page)
        self.assertNotIn(customer.phone[4:], page)
        self.assertNotIn('tel:', page)

        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/delivered').status_code, 303)
        self.assertNotIn('/call', courier.get(f'/app/courier/orders/{oid}').text)
        self.assertEqual(courier.get(f'/app/courier/orders/{oid}/call').status_code, 409)

    def test_calling_hands_the_dialer_the_number_and_logs_the_call(self):
        customer, oid = self.ready_order()
        courier = self.courier()
        courier.post(f'/app/courier/offers/{oid}/accept')
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        before = self.calls(oid)
        # straight through the transport: httpx cannot build its redirect bookkeeping for a tel: address
        r = courier._transport.handle_request(courier.build_request('GET', f'/app/courier/orders/{oid}/call'))
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers['location'], f'tel:{customer.phone}')
        self.assertEqual(r.headers.get('cache-control'), 'no-store')
        self.assertEqual(self.calls(oid), before + 1)
        admin = client(self.app)
        admin.cookies.set('ke_session', self.known_token('+250788300001'))
        self.assertIn('Courier called the customer', admin.get(f'/app/admin/orders/{oid}').text)

    def test_only_the_courier_carrying_the_order_can_call(self):
        customer, oid = self.ready_order()
        mine = self.courier()
        mine.post(f'/app/courier/offers/{oid}/accept')
        mine.post(f'/app/courier/orders/{oid}/picked-up')
        other = self.courier()
        self.assertEqual(other.get(f'/app/courier/orders/{oid}/call').status_code, 404)
        self.assertEqual(customer.get(f'/app/courier/orders/{oid}/call').status_code, 403)
        self.assertEqual(self.owner_browser().get(f'/app/courier/orders/{oid}/call').status_code, 403)
        self.assertEqual(self.calls(oid), 0)


if __name__ == '__main__':
    unittest.main()
