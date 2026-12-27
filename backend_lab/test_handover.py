"""Pickup and delivery codes: the courier types the restaurant's code to mark an order picked up and the customer's
code to mark it delivered. Page and API tests; they need Postgres like the other page tests.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import test_web  # noqa: E402  (the module, so its own tests are not collected here again)

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

ADMIN, OWNER = '+250788300001', '+250788300002'
PICKUP = re.compile(r'Pickup code\s*<strong[^>]*>(\d{4})</strong>')
DELIVERY = re.compile(r'Delivery code\s*<strong[^>]*>(\d{4})</strong>')


def wrong(code):
    return f'{(int(code) + 1) % 10000:04d}'


@unittest.skipUnless(test_web.READY, test_web.SKIP)
class HandoverCodeTests(test_web.PageHarness, unittest.TestCase):
    courier_browser = test_web.PageTests.courier_browser if test_web.READY else None
    courier_token = test_web.PageTests.courier_token if test_web.READY else None
    owner_browser = test_web.PageTests.owner_browser if test_web.READY else None

    def setUp(self):
        self.app.state.handover_codes = True

    def admin_page(self):
        b = test_web.client(self.app)
        b.cookies.set('ke_session', self.known_token(ADMIN))
        return b

    def ready_order(self):
        """A paid, ready order claimed by a courier: (customer browser, courier browser, owner browser, order id)."""
        c = self.browser()
        oid = self.placed_order_id(c)
        self.pay(c, oid)
        owner = self.owner_browser()
        for action in ('accept', 'preparing', 'ready'):
            self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/{action}').status_code, 303)
        courier = self.courier_browser()
        self.assertEqual(courier.post(f'/app/courier/offers/{oid}/accept').status_code, 303)
        return c, courier, owner, oid

    def codes(self, c, owner, oid):
        pickup = PICKUP.search(self.card(owner, oid))
        delivery = DELIVERY.search(c.get(f'/app/orders/{oid}').text)
        self.assertTrue(pickup and delivery, 'both screens show their code')
        return pickup.group(1), delivery.group(1)

    def card(self, owner, oid):
        """This order's card on the kitchen board, which also holds other tests' orders."""
        for card in owner.get('/app/restaurant/orders').text.split('<article class="card">')[1:]:
            if f'Order #{oid[:8]}' in card:
                return card.split('</article>')[0]
        return ''

    def move(self, courier, oid, action, code=None):
        return courier.post(f'/app/courier/orders/{oid}/{action}', data={} if code is None else {'code': code})

    def status(self, oid):
        return self.one('SELECT status FROM orders WHERE id = :o', o=oid)[0]

    def test_the_right_codes_move_the_order_to_delivered(self):
        c, courier, owner, oid = self.ready_order()
        pickup, delivery = self.codes(c, owner, oid)
        self.assertIn('name="code"', courier.get(f'/app/courier/orders/{oid}').text)
        self.assertEqual(self.move(courier, oid, 'picked-up', pickup).status_code, 303)
        self.assertEqual(self.move(courier, oid, 'delivered', f' {delivery} ').status_code, 303)
        self.assertEqual(self.status(oid), 'delivered')

    def test_without_a_code_or_with_a_wrong_one_nothing_moves(self):
        c, courier, owner, oid = self.ready_order()
        pickup, _ = self.codes(c, owner, oid)
        r = self.move(courier, oid, 'picked-up')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Enter the 4-digit code', r.text)
        r = self.move(courier, oid, 'picked-up', wrong(pickup))
        self.assertEqual(r.status_code, 400)
        self.assertIn('4 tries left', r.text)
        self.assertEqual(self.status(oid), 'ready')

    def test_five_wrong_codes_lock_that_step_even_for_the_right_code(self):
        c, courier, owner, oid = self.ready_order()
        pickup, _ = self.codes(c, owner, oid)
        for _n in range(5):
            self.move(courier, oid, 'picked-up', wrong(pickup))
        r = self.move(courier, oid, 'picked-up', pickup)
        self.assertEqual(r.status_code, 429)
        self.assertIn('Too many wrong codes', r.text)
        self.assertEqual(self.status(oid), 'ready')

    def test_the_courier_is_never_shown_either_code(self):
        c, courier, owner, oid = self.ready_order()
        pickup, delivery = self.codes(c, owner, oid)
        page = courier.get(f'/app/courier/orders/{oid}').text
        api = self.api(courier.token, 'GET', f'/orders/{oid}').json()
        self.assertNotIn(f'>{pickup}<', page)
        self.assertNotIn('pickup_code', api)
        self.assertNotIn('delivery_code', api)
        self.move(courier, oid, 'picked-up', pickup)
        self.assertNotIn(f'>{delivery}<', courier.get(f'/app/courier/orders/{oid}').text)

    def test_each_side_sees_only_its_own_code_and_only_while_it_matters(self):
        c, courier, owner, oid = self.ready_order()
        pickup, delivery = self.codes(c, owner, oid)
        self.assertNotIn('Delivery code', self.card(owner, oid))
        self.assertNotIn('Pickup code', c.get(f'/app/orders/{oid}').text)
        self.move(courier, oid, 'picked-up', pickup)
        self.assertNotIn('Pickup code', self.card(owner, oid))
        self.move(courier, oid, 'delivered', delivery)
        self.assertNotIn('Delivery code', c.get(f'/app/orders/{oid}').text)

    def test_an_unpaid_order_has_no_delivery_code(self):
        c = self.browser()
        oid = self.placed_order_id(c)
        self.assertNotIn('Delivery code', c.get(f'/app/orders/{oid}').text)

    def test_the_api_asks_for_the_code_too(self):
        c, courier, owner, oid = self.ready_order()
        pickup, delivery = self.codes(c, owner, oid)
        url = f'/courier/orders/{oid}/picked-up'
        self.assertEqual(self.api(courier.token, 'POST', url).status_code, 400)
        r = self.api(courier.token, 'POST', url, json={'code': wrong(pickup)})
        self.assertEqual(r.status_code, 400)
        self.assertIn('4 tries left', r.json()['detail'])  # the try was counted although the request failed
        self.assertEqual(self.api(courier.token, 'POST', url, json={'code': pickup}).status_code, 200)
        url = f'/courier/orders/{oid}/delivered'
        self.assertEqual(self.api(courier.token, 'POST', url, json={'code': delivery}).status_code, 200)

    def test_another_courier_cannot_use_up_the_tries(self):
        c, courier, owner, oid = self.ready_order()
        pickup, _ = self.codes(c, owner, oid)
        stranger = self.courier_browser()
        for _n in range(6):
            self.assertEqual(self.move(stranger, oid, 'picked-up', wrong(pickup)).status_code, 404)
        self.assertEqual(self.move(courier, oid, 'picked-up', pickup).status_code, 303)

    def test_an_admin_can_complete_a_stuck_step_with_a_reason(self):
        c, courier, owner, oid = self.ready_order()
        admin = self.admin_page()
        url = f'/app/admin/orders/{oid}/handover'
        self.assertIn('Mark picked up without a code', admin.get(f'/app/admin/orders/{oid}').text)
        self.assertEqual(admin.post(url, data={'reason': 'x'}).status_code, 400)
        self.assertEqual(self.status(oid), 'ready')
        self.assertEqual(admin.post(url, data={'reason': 'Counter tablet was broken'}).status_code, 303)
        self.assertEqual(self.status(oid), 'picked_up')
        self.assertIn('Mark delivered without a code', admin.get(f'/app/admin/orders/{oid}').text)
        self.assertEqual(admin.post(url, data={'reason': 'Customer phone was off'}).status_code, 303)
        self.assertEqual(self.status(oid), 'delivered')
        page = admin.get(f'/app/admin/orders/{oid}').text
        self.assertIn('Counter tablet was broken', page)
        self.assertIn('Customer phone was off', page)
        self.assertIn('Completed by an admin without the code', page)
        self.assertNotIn('without a code</button>', page)
        self.assertEqual(admin.post(url, data={'reason': 'Once more please'}).status_code, 409)

    def test_only_an_admin_can_skip_the_code(self):
        c, courier, owner, oid = self.ready_order()
        url = f'/app/admin/orders/{oid}/handover'
        for who in (c, courier, owner):
            self.assertNotEqual(who.post(url, data={'reason': 'Let me through'}).status_code, 303)
        self.assertEqual(self.status(oid), 'ready')

    def test_there_is_nothing_to_skip_before_a_courier_has_the_order(self):
        c = self.browser()
        oid = self.placed_order_id(c)
        self.pay(c, oid)
        r = self.admin_page().post(f'/app/admin/orders/{oid}/handover', data={'reason': 'No courier yet'})
        self.assertEqual(r.status_code, 409)

    def test_delivery_needs_the_customers_code_not_the_restaurants(self):
        c, courier, owner, oid = self.ready_order()
        pickup, delivery = self.codes(c, owner, oid)
        self.move(courier, oid, 'picked-up', pickup)
        self.assertEqual(self.move(courier, oid, 'delivered').status_code, 400)
        self.assertEqual(self.move(courier, oid, 'delivered', wrong(delivery)).status_code, 400)
        self.assertEqual(self.status(oid), 'picked_up')

    def test_an_unpaid_order_has_no_delivery_code_in_the_api_either(self):
        c = self.browser()
        oid = self.placed_order_id(c)
        order = self.api(c.cookies.get('ke_session'), 'GET', f'/orders/{oid}')
        self.assertEqual(order.status_code, 200)
        self.assertNotIn('delivery_code', order.json())

    def test_the_override_checks_the_role_itself(self):
        from app import order_flow
        c, courier, owner, oid = self.ready_order()
        with self.engine.begin() as conn:
            with self.assertRaises(order_flow.OrderNotFound):
                order_flow.complete_without_code(conn, courier.uid, oid, 'Let me through')
        self.assertEqual(self.status(oid), 'ready')

    def test_a_ready_order_with_no_courier_cannot_be_completed(self):
        c = self.browser()
        oid = self.placed_order_id(c)
        self.pay(c, oid)
        owner = self.owner_browser()
        for action in ('accept', 'preparing', 'ready'):
            owner.post(f'/app/restaurant/orders/{oid}/{action}')
        r = self.admin_page().post(f'/app/admin/orders/{oid}/handover', data={'reason': 'No courier yet'})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.status(oid), 'ready')

    def test_another_site_cannot_post_the_override(self):
        c, courier, owner, oid = self.ready_order()
        r = self.admin_page().post(f'/app/admin/orders/{oid}/handover', data={'reason': 'Forged from elsewhere'},
                                   headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.status(oid), 'ready')
