"""Notifications: an inbox on each site (customer, restaurant, courier) with an unread count on a bell.

Things that happen to an order, a payment, a payout or an application leave a note for the person it concerns, never
for the person who did it. Opening the inbox marks everything read. Notes older than the retention window go.
In-app only: nothing is sent by SMS or push.

Needs Postgres like the page tests.
"""
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app import notifications, onboarding, retention
    from app.payments import service as payments
except ImportError:
    sa = None


@unittest.skipUnless(READY, SKIP)
class NotificationTests(PageHarness, unittest.TestCase):
    def setUp(self):
        with self.engine.begin() as c:  # owner-1's inbox is shared by every test: start each one empty
            c.execute(sa.text("DELETE FROM notifications WHERE user_id = 'owner-1'"))

    # --- helpers ------------------------------------------------------------------------------------------
    def uid(self, b):
        return self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]

    def notes(self, user_id):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT kind, title, body, link, read_at FROM notifications WHERE user_id = :u '
                                     'ORDER BY id'), {'u': user_id}).mappings().all()

    def kinds(self, user_id):
        return [n['kind'] for n in self.notes(user_id)]

    def owner_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300002'))
        return b

    def placed(self, b):
        self.add(b, 'm1')
        r, _ = self.place(b)
        self.assertEqual(r.status_code, 303, r.text)
        return re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)

    def kitchen(self, oid, *actions):
        owner = self.owner_browser()
        for action in actions:
            self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/{action}').status_code, 303)

    def deliver(self, oid):
        courier = self.courier_token()
        for step in ('offers/{}/accept', 'orders/{}/picked-up', 'orders/{}/delivered'):
            r = self.api(courier, 'POST', '/courier/' + step.format(oid), json={})
            self.assertIn(r.status_code, (200, 201), r.text)
        return courier

    # --- what leaves a note -------------------------------------------------------------------------------
    def test_the_customer_hears_about_each_step_of_their_order(self):
        b = self.browser()
        oid = self.placed(b)
        self.pay(b, oid)
        self.kitchen(oid, 'accept', 'preparing', 'ready')
        self.deliver(oid)
        notes = self.notes(self.uid(b))
        self.assertEqual([n['kind'] for n in notes], ['order_accepted', 'order_ready', 'order_picked_up',
                                                      'order_delivered'])
        self.assertEqual({n['link'] for n in notes}, {f'/app/orders/{oid}'})
        self.assertEqual(notes[0]['title'], 'Order accepted')
        self.assertIn('Imizi Kitchen', notes[0]['body'])
        self.assertEqual(notes[2]['title'], 'On its way')
        self.assertIn('rate', notes[3]['body'])

    def test_the_restaurant_hears_about_a_new_paid_order_but_not_its_own_moves(self):
        b = self.browser()
        oid = self.placed(b)
        self.assertEqual(self.kinds('owner-1'), [])  # not paid yet: nothing to cook
        self.pay(b, oid)
        notes = self.notes('owner-1')
        self.assertEqual([n['kind'] for n in notes], ['order_new'])
        self.assertEqual(notes[0]['link'], '/app/restaurant/orders')
        self.assertIn('1 item', notes[0]['body'])
        self.kitchen(oid, 'accept', 'preparing')
        self.assertEqual(self.kinds('owner-1'), ['order_new'])

    def test_a_cancelled_paid_order_tells_the_customer_and_mentions_the_refund(self):
        b = self.browser()
        oid = self.placed(b)
        self.pay(b, oid)
        self.kitchen(oid, 'reject')
        note = self.notes(self.uid(b))[-1]
        self.assertEqual((note['kind'], note['title']), ('order_cancelled', 'Order cancelled'))
        self.assertIn('refund', note['body'])

    def test_cancelling_your_own_order_tells_nobody_new(self):
        b = self.browser()
        oid = self.placed(b)
        self.assertEqual(b.post(f'/app/orders/{oid}/cancel').status_code, 303)
        self.assertEqual(self.kinds(self.uid(b)), [])
        self.assertEqual(self.kinds('owner-1'), [])  # it was never paid, so the kitchen never saw it

    def test_a_failed_payment_tells_the_customer(self):
        b = self.browser()
        oid = self.placed(b)
        with self.engine.begin() as c:
            pid = c.execute(sa.text("SELECT id FROM payments WHERE order_id = :o AND status = 'pending'"),
                            {'o': oid}).scalar()
            payments.apply_outcome(c, pid, 'failed', NOW)
        note = self.notes(self.uid(b))[-1]
        self.assertEqual((note['kind'], note['title']), ('payment_failed', 'Payment did not go through'))
        self.assertEqual(note['link'], f'/app/orders/{oid}')

    def offered(self, token):
        uid = self.api(token, 'GET', '/me').json()['id']
        return [n for n in self.notes(uid) if n['kind'] == 'offer_new']

    def test_a_ready_order_tells_the_couriers_who_are_near_free_and_online(self):
        near, unplaced = self.courier_token(), self.courier_token(located=False)
        far, offline, busy = self.courier_token(), self.courier_token(), self.courier_token()
        self.share_position(far, (-1.9686, 30.1395))  # the airport, well outside the offer radius
        self.api(offline, 'PATCH', '/courier/online', json={'online': False})
        b = self.browser()
        first = self.placed(b)
        self.pay(b, first)
        self.kitchen(first, 'accept', 'preparing')
        self.assertEqual(self.offered(near), [])  # nothing to collect yet
        self.kitchen(first, 'ready')
        [note] = self.offered(near)
        self.assertEqual((note['title'], note['link']), ('New delivery', '/app/courier/offers'))
        pay = self.one('SELECT courier_pay_rwf + tip_rwf FROM orders WHERE id = :o', o=first)[0]
        self.assertEqual(note['body'], f'Imizi Kitchen has an order ready near you. You earn {pay:,} RWF.')
        for other in (unplaced, far, offline):
            self.assertEqual(self.offered(other), [])
        self.api(busy, 'POST', f'/courier/offers/{first}/accept', json={})
        second = self.placed(b)
        self.pay(b, second)
        self.kitchen(second, 'accept', 'preparing', 'ready')
        self.assertEqual((len(self.offered(near)), len(self.offered(busy))), (2, 1))  # busy is carrying one

    def test_an_old_position_does_not_count_as_near(self):
        courier = self.courier_token()
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE courier_positions SET recorded_at = :t'), {'t': NOW - timedelta(minutes=31)})
        b = self.browser()
        oid = self.placed(b)
        self.pay(b, oid)
        self.kitchen(oid, 'accept', 'preparing', 'ready')
        self.assertEqual(self.offered(courier), [])

    def test_marking_ready_in_the_api_tells_them_too(self):
        courier = self.courier_token()
        b = self.browser()
        oid = self.placed(b)
        self.pay(b, oid)
        owner = self.known_token('+250788300002')
        for step in ('accept', 'preparing', 'ready'):
            self.assertEqual(self.api(owner, 'POST', f'/restaurant/orders/{oid}/{step}').status_code, 200)
        self.assertEqual(len(self.offered(courier)), 1)

    def test_payouts_tell_the_restaurant_owner_and_the_courier(self):
        b = self.browser()
        oid = self.placed(b)
        self.pay(b, oid)
        self.kitchen(oid, 'accept', 'preparing', 'ready')
        courier = self.deliver(oid)
        courier_id = self.api(courier, 'GET', '/me').json()['id']
        admin = client(self.app)
        admin.cookies.set('ke_session', self.known_token('+250788300001'))
        for kind, payee in (('restaurant', 'r1'), ('courier', courier_id)):
            self.assertEqual(admin.post(f'/app/admin/payouts/{kind}/{payee}').status_code, 303)
        with self.engine.connect() as c:
            pids = dict(c.execute(sa.text("SELECT payee_kind, id FROM payouts WHERE status = 'pending' "
                                          "AND (restaurant_id = 'r1' OR courier_id = :c)"), {'c': courier_id}).all())
        self.assertEqual(admin.post(f"/app/admin/payouts/{pids['restaurant']}/demo-paid").status_code, 303)
        self.assertEqual(admin.post(f"/app/admin/payouts/{pids['courier']}/demo-failed").status_code, 303)
        paid = [n for n in self.notes('owner-1') if n['kind'] == 'payout_paid']
        self.assertEqual(len(paid), 1)
        self.assertEqual(paid[0]['link'], '/app/restaurant/payouts')
        self.assertIn('RWF', paid[0]['body'])
        failed = [n for n in self.notes(courier_id) if n['kind'] == 'payout_failed']
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]['link'], '/app/courier/earnings')

    def test_application_decisions_reach_the_applicant(self):
        courier = self.courier_token()  # approved by the admin in the helper
        cid = self.api(courier, 'GET', '/me').json()['id']
        note = self.notes(cid)[-1]
        self.assertEqual((note['kind'], note['link']), ('courier_approved', '/app/courier/offers'))
        b = self.browser()
        uid = self.uid(b)
        with self.engine.begin() as c:
            onboarding.submit_application(c, uid, 'Chez Note', 'Note Owner', -1.95, 30.06, '0788555111', NOW)
            onboarding.reject(c, 'admin-1', uid, 'We could not find this address.', NOW)
        note = self.notes(uid)[-1]
        self.assertEqual(note['kind'], 'restaurant_rejected')
        self.assertIn('We could not find this address.', note['body'])

    # --- the inbox ----------------------------------------------------------------------------------------
    def test_the_bell_counts_unread_and_the_inbox_lists_newest_first_then_marks_them_read(self):
        b = self.browser()
        oid = self.placed(b)
        self.pay(b, oid)
        self.kitchen(oid, 'accept', 'preparing', 'ready')
        home = b.get('/app/').text
        self.assertRegex(home, r'<a class="icon-btn" href="/app/notifications" aria-label="Notifications: 2 unread">')
        self.assertIn('class="icon-count"', home)
        html = b.get('/app/notifications').text
        self.assertLess(html.index('Order ready'), html.index('Order accepted'))  # newest first
        self.assertEqual(html.count('class="note-new"'), 2)
        self.assertIn(f'href="/app/orders/{oid}"', html)
        self.assertTrue(all(n['read_at'] is not None for n in self.notes(self.uid(b))))
        self.assertRegex(b.get('/app/').text, r'aria-label="Notifications: none unread"')
        self.assertEqual(b.get('/app/notifications').text.count('class="note-new"'), 0)

    def test_an_empty_inbox_says_so(self):
        html = self.browser().get('/app/notifications').text
        self.assertIn('No notifications yet', html)

    def test_the_more_menu_links_to_the_inbox(self):
        self.assertIn('href="/app/notifications"', self.browser().get('/app/more').text)

    def test_a_customers_inbox_is_their_own(self):
        a, b = self.browser(), self.browser()
        oid = self.placed(a)
        self.pay(a, oid)
        self.kitchen(oid, 'accept')
        self.assertNotIn('Order accepted', b.get('/app/notifications').text)
        self.assertIn('Order accepted', a.get('/app/notifications').text)

    def test_the_restaurant_and_courier_sites_have_their_own_inbox_and_bell(self):
        b = self.browser()
        oid = self.placed(b)
        self.pay(b, oid)
        owner = self.owner_browser()
        board = owner.get('/app/restaurant/orders').text
        self.assertRegex(board, r'<a class="icon-btn" href="/app/restaurant/notifications" '
                                r'aria-label="Notifications: 1 unread">')
        self.assertIn('New order', owner.get('/app/restaurant/notifications').text)
        courier = client(self.app)
        token = self.courier_token()
        courier.cookies.set('ke_session', token)
        offers = courier.get('/app/courier/offers').text
        self.assertIn('href="/app/courier/notifications"', offers)
        self.assertIn('You can deliver now', courier.get('/app/courier/notifications').text)

    def test_the_api_lists_notifications_and_marks_them_read(self):
        b = self.browser()
        oid = self.placed(b)
        self.pay(b, oid)
        self.kitchen(oid, 'accept')
        token = self.api_token(b.phone)
        body = self.api(token, 'GET', '/notifications').json()
        self.assertEqual(body['unread'], 1)
        self.assertEqual([n['kind'] for n in body['notifications']], ['order_accepted'])
        self.assertEqual(set(body['notifications'][0]), {'id', 'kind', 'title', 'body', 'link', 'created_at', 'read'})
        self.assertEqual(self.api(token, 'POST', '/notifications/read').status_code, 204)
        self.assertEqual(self.api(token, 'GET', '/notifications').json()['unread'], 0)
        owner = self.api_token('+250788300002')
        self.assertEqual(self.api(owner, 'GET', '/restaurant/notifications').json()['notifications'][0]['kind'],
                         'order_new')

    def test_old_notifications_are_removed_after_the_retention_window(self):
        b = self.browser()
        uid = self.uid(b)
        with self.engine.begin() as c:
            notifications.notify(c, uid, 'order_accepted', 'Old', 'Old note', '/app/orders')
            notifications.notify(c, uid, 'order_accepted', 'New', 'New note', '/app/orders')
            c.execute(sa.text("UPDATE notifications SET created_at = :t WHERE user_id = :u AND title = 'Old'"),
                      {'t': NOW - timedelta(days=91), 'u': uid})
        cfg = retention.load_retention_config()
        self.assertEqual(cfg.notifications_days, 90)
        removed = retention.purge_notifications(self.engine, NOW, cfg)
        self.assertGreaterEqual(removed, 1)
        self.assertEqual([n['title'] for n in self.notes(uid)], ['New'])


if __name__ == '__main__':
    unittest.main()
