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
        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/call').status_code, 409)

        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/picked-up').status_code, 303)
        page = courier.get(f'/app/courier/orders/{oid}').text
        self.assertRegex(page, rf'(?s)<form method="post" action="/app/courier/orders/{oid}/call">\s*<button class="btn [^"]*call-btn"')
        self.assertNotIn(customer.phone, page)
        self.assertNotIn(customer.phone[4:], page)
        self.assertNotIn('tel:', page)

        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/delivered').status_code, 303)
        self.assertNotIn('/call', courier.get(f'/app/courier/orders/{oid}').text)
        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/call').status_code, 409)

    def test_calling_hands_the_dialer_the_number_and_logs_the_call(self):
        customer, oid = self.ready_order()
        courier = self.courier()
        courier.post(f'/app/courier/offers/{oid}/accept')
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        before = self.calls(oid)
        # straight through the transport: httpx cannot build its redirect bookkeeping for a tel: address
        r = courier._transport.handle_request(courier.build_request('POST', f'/app/courier/orders/{oid}/call', headers={'Origin': 'http://testserver'}))
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers['location'], f'tel:{customer.phone}')
        self.assertEqual(r.headers.get('cache-control'), 'no-store')
        self.assertEqual(self.calls(oid), before + 1)
        admin = client(self.app)
        admin.cookies.set('ke_session', self.known_token('+250788300001'))
        self.assertIn('Courier called the customer', admin.get(f'/app/admin/orders/{oid}').text)

    def test_the_browser_is_allowed_to_follow_the_call_to_the_dialer(self):
        """The Call form is answered with a redirect to tel:, which the browser checks against form-action. Without
        tel: there the button does nothing at all (seen in Chrome: "violates form-action 'self'")."""
        def policy(response):
            return dict((d.split(' ', 1) + [''])[:2] for d in response.headers['content-security-policy'].split('; '))
        _, oid = self.ready_order()
        courier = self.courier()
        courier.post(f'/app/courier/offers/{oid}/accept')
        before = policy(courier.get(f'/app/courier/orders/{oid}'))
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        page = courier.get(f'/app/courier/orders/{oid}')
        self.assertIn('call-btn', page.text)
        self.assertEqual(policy(page)['form-action'], "'self' tel:")
        self.assertEqual({k: v for k, v in policy(page).items() if k != 'form-action'},
                         {k: v for k, v in before.items() if k != 'form-action'})  # nothing else is loosened
        self.assertEqual(before['form-action'], "'self'")  # no Call button, no exception
        self.assertEqual(policy(courier.get('/app/courier/offers'))['form-action'], "'self'")

    def test_only_the_courier_carrying_the_order_can_call(self):
        customer, oid = self.ready_order()
        mine = self.courier()
        mine.post(f'/app/courier/offers/{oid}/accept')
        mine.post(f'/app/courier/orders/{oid}/picked-up')
        other = self.courier()
        self.assertEqual(other.post(f'/app/courier/orders/{oid}/call').status_code, 404)
        self.assertEqual(customer.post(f'/app/courier/orders/{oid}/call').status_code, 403)
        self.assertEqual(self.owner_browser().post(f'/app/courier/orders/{oid}/call').status_code, 403)
        self.assertEqual(self.calls(oid), 0)

    def test_a_call_is_never_logged_by_just_opening_the_address(self):
        customer, oid = self.ready_order()
        courier = self.courier()
        courier.post(f'/app/courier/offers/{oid}/accept')
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        for _ in range(3):  # a link, a prefetch, a reload
            self.assertEqual(courier.get(f'/app/courier/orders/{oid}/call').status_code, 404)
        self.assertEqual(self.calls(oid), 0)

    def test_a_call_from_another_site_is_refused_and_not_logged(self):
        customer, oid = self.ready_order()
        courier = self.courier()
        courier.post(f'/app/courier/offers/{oid}/accept')
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        r = courier.post(f'/app/courier/orders/{oid}/call', headers={'Origin': 'http://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('tel:', r.headers.get('location', ''))
        self.assertEqual(self.calls(oid), 0)


if __name__ == '__main__':
    unittest.main()
