"""Phone notifications by web push (app/push.py, migration 0033).

People switch it on from their inbox page; the browser's subscription is kept only if it points at a known push
service (so a visitor cannot make our server call any address). A sender claims new notes for people with a
subscription, marks them pushed as it claims them (each note goes out once) and drops browsers the push service says
are gone. Push is off unless the three VAPID settings are set. Pure checks always run; the rest need Postgres.
"""
import json
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import push  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

KEYS = push.generate_keys()
ENV = {'KE_VAPID_PUBLIC_KEY': KEYS['public_key'], 'KE_VAPID_PRIVATE_KEY': KEYS['private_key'],
       'KE_VAPID_SUBJECT': 'mailto:ops@example.com'}
P256DH = 'B' + 'A' * 86  # the shape of a browser's key: 65 bytes as base64url
AUTH = 'abcdefghijklmnopqrstuv'


def subscription(endpoint='https://fcm.googleapis.com/fcm/send/abc123', p256dh=P256DH, auth=AUTH):
    return {'endpoint': endpoint, 'keys': {'p256dh': p256dh, 'auth': auth}}


class ConfigTests(unittest.TestCase):
    def test_push_is_off_until_all_three_settings_are_there(self):
        self.assertIsNone(push.load_push_config({}))
        cfg = push.load_push_config(ENV)
        self.assertEqual((cfg.public_key, cfg.subject), (KEYS['public_key'], 'mailto:ops@example.com'))
        for missing in ENV:
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                push.load_push_config({k: v for k, v in ENV.items() if k != missing})

    def test_keys_must_belong_together_and_the_subject_must_be_reachable(self):
        other = push.generate_keys()
        with self.assertRaises(ValueError):
            push.load_push_config({**ENV, 'KE_VAPID_PUBLIC_KEY': other['public_key']})
        with self.assertRaises(ValueError):
            push.load_push_config({**ENV, 'KE_VAPID_PRIVATE_KEY': 'not-a-key'})
        with self.assertRaises(ValueError):
            push.load_push_config({**ENV, 'KE_VAPID_SUBJECT': 'ops@example.com'})

    def test_only_known_push_services_are_ever_called(self):
        good = ('https://fcm.googleapis.com/fcm/send/x', 'https://updates.push.services.mozilla.com/wpush/v2/x',
                'https://web.push.apple.com/QX', 'https://db5p.notify.windows.com/w/?token=x')
        bad = ('http://fcm.googleapis.com/fcm/send/x', 'https://localhost/x', 'https://169.254.169.254/latest',
               'https://fcm.googleapis.com.evil.example/x', 'https://evil.example/fcm.googleapis.com',
               'https://user@fcm.googleapis.com/x', 'https://fcm.googleapis.com:8443/x', 'javascript:alert(1)')
        for url in good:
            with self.subTest(url=url):
                self.assertTrue(push.known_push_service(url))
        for url in bad:
            with self.subTest(url=url):
                self.assertFalse(push.known_push_service(url))

    def test_the_payload_carries_the_note_and_its_page(self):
        body = json.loads(push.payload({'id': 7, 'title': 'On its way', 'body': 'A courier has it.',
                                        'link': '/app/orders/o1'}))
        self.assertEqual(body, {'title': 'On its way', 'body': 'A courier has it.', 'url': '/app/orders/o1',
                                'tag': 'ke-7'})


@unittest.skipUnless(READY, SKIP)
class PushTests(PageHarness, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from app.api import create_app
        cls.cfg = push.load_push_config(ENV)
        cls.on = create_app(cls.engine, cls.auth, lambda: NOW, simulated_payments=True, push_cfg=cls.cfg)

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM push_subscriptions'))
            c.execute(sa.text('DELETE FROM notifications'))

    def signed_in(self, app, phone):
        b = client(app)
        b.cookies.set('ke_session', self.known_token(phone))
        return b

    def customer(self, app=None):
        b = self.browser()
        uid = self.api(b.cookies.get('ke_session'), 'GET', '/me').json()['id']
        if app is not None:
            token = b.cookies.get('ke_session')
            b = client(app)
            b.cookies.set('ke_session', token)
        b.uid = uid
        return b

    def subscribe(self, b, data=None):
        return b.post('/app/push/subscribe', content=json.dumps(data or subscription()),
                      headers={'Content-Type': 'application/json'})

    def note(self, user_id, minutes_ago=0, title='On its way'):
        with self.engine.begin() as c:
            return c.execute(sa.text(
                "INSERT INTO notifications (user_id, kind, title, body, link, created_at) "
                "VALUES (:u, 'order_picked_up', :t, 'A courier picked up your order.', '/app/orders/o1', :at) "
                'RETURNING id'), {'u': user_id, 't': title, 'at': NOW - timedelta(minutes=minutes_ago)}).scalar()

    def subs(self, user_id):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT endpoint, failures FROM push_subscriptions WHERE user_id = :u '
                                     'ORDER BY id'), {'u': user_id}).all()

    # --- the switch ------------------------------------------------------------------------------------------
    def test_the_inbox_offers_the_switch_only_when_push_is_on(self):
        b = self.customer(self.on)
        page = b.get('/app/notifications').text
        self.assertIn(f'data-push-key="{KEYS["public_key"]}"', page)
        self.assertIn('<script src="/app/static/push.js"></script>', page)
        off = client(self.app)
        off.cookies.set('ke_session', b.cookies.get('ke_session'))
        self.assertNotIn('data-push-key', off.get('/app/notifications').text)
        owner = self.signed_in(self.on, '+250788300002')
        self.assertIn('data-push-key', owner.get('/app/restaurant/notifications').text)

    def test_the_service_worker_is_served_for_the_whole_app_on_every_site(self):
        from app.api import create_app
        for surface in ('customer', 'restaurant', 'courier', 'admin'):
            site = create_app(self.engine, self.auth, lambda: NOW, surface=surface, push_cfg=self.cfg)
            with self.subTest(surface=surface):
                r = client(site).get('/app/sw.js')
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.headers['content-type'].startswith('text/javascript'))
                self.assertEqual(r.headers['service-worker-allowed'], '/app/')
                self.assertIn("addEventListener('push'", r.text)
        for name in ('push.js', 'icon-192.png', 'icon-512.png'):
            self.assertEqual(client(self.on).get(f'/app/static/{name}').status_code, 200)

    # --- subscribing -----------------------------------------------------------------------------------------
    def test_a_browser_is_kept_for_the_person_who_switched_it_on(self):
        b = self.customer(self.on)
        self.assertEqual(self.subscribe(b).status_code, 204)
        self.assertEqual(self.subscribe(b).status_code, 204)  # twice is still one browser
        self.assertEqual([e for e, _ in self.subs(b.uid)], ['https://fcm.googleapis.com/fcm/send/abc123'])
        other = self.customer(self.on)
        self.assertEqual(self.subscribe(other).status_code, 204)  # the same phone, now signed in as someone else
        self.assertEqual(self.subs(b.uid), [])
        self.assertEqual(len(self.subs(other.uid)), 1)

    def test_an_unknown_push_service_or_odd_keys_are_refused(self):
        b = self.customer(self.on)
        for data in (subscription('https://127.0.0.1/x'), subscription('http://fcm.googleapis.com/x'),
                     subscription(p256dh='short'), subscription(auth='a b c d e f g h i j k l m n'),
                     {'endpoint': 'https://fcm.googleapis.com/x'}, ['not', 'a', 'dict']):
            with self.subTest(data=str(data)[:50]):
                self.assertEqual(self.subscribe(b, data).status_code, 400)
        r = b.post('/app/push/subscribe', content=b'{not json', headers={'Content-Type': 'application/json'})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.subs(b.uid), [])

    def test_who_may_switch_it_on(self):
        anon = client(self.on).post('/app/push/subscribe', content=json.dumps(subscription()))
        self.assertEqual((anon.status_code, anon.headers['location']), (303, '/app/sign-in'))
        admin = self.signed_in(self.on, '+250788300001')
        self.assertEqual(self.subscribe(admin).status_code, 403)
        off = self.customer(self.app)
        self.assertEqual(self.subscribe(off).status_code, 404)  # push is not switched on there
        b = self.customer(self.on)
        r = b.post('/app/push/subscribe', content=json.dumps(subscription()),
                   headers={'Content-Type': 'application/json', 'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)

    def test_switching_off_removes_only_your_own_browser(self):
        b, other = self.customer(self.on), self.customer(self.on)
        self.subscribe(b)
        self.subscribe(other, subscription('https://web.push.apple.com/other'))
        r = other.post('/app/push/unsubscribe', content=json.dumps({'endpoint': subscription()['endpoint']}))
        self.assertEqual(r.status_code, 204)
        self.assertEqual(len(self.subs(b.uid)), 1)  # not theirs to remove
        b.post('/app/push/unsubscribe', content=json.dumps({'endpoint': subscription()['endpoint']}))
        self.assertEqual(self.subs(b.uid), [])

    # --- ending sessions ends the phone's notifications too ---------------------------------------------------
    def test_signing_out_everywhere_removes_that_persons_browsers_and_nobody_elses(self):
        b, other = self.customer(self.on), self.customer(self.on)
        self.subscribe(b)
        self.subscribe(b, subscription('https://web.push.apple.com/second'))
        self.subscribe(other, subscription('https://fcm.googleapis.com/fcm/send/other'))
        self.assertEqual(b.post('/app/sign-out-everywhere').status_code, 303)
        self.assertEqual(self.subs(b.uid), [])
        self.assertEqual(len(self.subs(other.uid)), 1)

    def test_changing_the_phone_number_removes_the_browsers_too(self):
        from app import profile
        b = self.customer(self.on)
        self.subscribe(b)
        with self.engine.begin() as c:
            profile.change_phone(c, b.uid, '+250788300077', NOW)
        self.assertEqual(self.subs(b.uid), [])

    def test_a_signed_in_page_loads_the_script_that_switches_the_browser_off_when_signing_out(self):
        b = self.customer(self.on)
        self.assertIn('<script src="/app/static/signout.js" defer></script>', b.get('/app/more').text)
        script = client(self.on).get('/app/static/signout.js')
        self.assertEqual(script.status_code, 200)
        for needed in ('/app/sign-out', '/app/push/unsubscribe', 'unsubscribe()', 'setTimeout'):
            self.assertIn(needed, script.text)

    def test_the_privacy_notice_names_the_push_services_and_what_a_notification_holds(self):
        words = re.sub(r'<[^>]+>', ' ', client(self.on).get('/app/privacy').text)
        for needed in ('Google', 'Apple', 'Mozilla', 'Microsoft', 'Phone notifications', 'sign out of it', 'change your phone number'):
            self.assertIn(needed, words)

    def test_one_person_keeps_at_most_ten_browsers(self):
        b = self.customer(self.on)
        for n in range(12):
            self.subscribe(b, subscription(f'https://fcm.googleapis.com/fcm/send/{n}'))
        kept = [e.rsplit('/', 1)[1] for e, _ in self.subs(b.uid)]
        self.assertEqual(kept, [str(n) for n in range(2, 12)])

    # --- sending ---------------------------------------------------------------------------------------------
    def test_a_new_note_goes_to_every_browser_of_its_person_once(self):
        b, quiet = self.customer(self.on), self.customer(self.on)
        self.subscribe(b)
        self.subscribe(b, subscription('https://web.push.apple.com/phone2'))
        mine, theirs, old = self.note(b.uid), self.note(quiet.uid), self.note(b.uid, minutes_ago=20)
        sent = []
        counts = push.send_due(self.engine, lambda sub, body: sent.append((sub['endpoint'], json.loads(body))) or 'ok',
                               NOW)
        self.assertEqual(counts, {'notes': 1, 'sent': 2, 'gone': 0, 'failed': 0})
        self.assertEqual(sorted(e for e, _ in sent), ['https://fcm.googleapis.com/fcm/send/abc123',
                                                      'https://web.push.apple.com/phone2'])
        self.assertEqual(sent[0][1]['url'], '/app/orders/o1')
        self.assertEqual(push.send_due(self.engine, lambda *a: self.fail('sent twice'), NOW)['notes'], 0)
        with self.engine.connect() as c:
            pushed = dict(c.execute(sa.text('SELECT id, pushed_at IS NOT NULL FROM notifications')).all())
        self.assertEqual(pushed, {mine: True, theirs: False, old: False})  # no browser, or old news

    def test_a_browser_the_push_service_says_is_gone_is_removed(self):
        b = self.customer(self.on)
        self.subscribe(b)
        self.subscribe(b, subscription('https://web.push.apple.com/phone2'))
        self.note(b.uid)
        outcome = {'https://fcm.googleapis.com/fcm/send/abc123': 'gone', 'https://web.push.apple.com/phone2': 'failed'}
        counts = push.send_due(self.engine, lambda sub, body: outcome[sub['endpoint']], NOW)
        self.assertEqual((counts['gone'], counts['failed']), (1, 1))
        self.assertEqual(self.subs(b.uid), [('https://web.push.apple.com/phone2', 1)])

    def test_the_real_sender_reports_gone_and_failed(self):
        from unittest import mock
        from pywebpush import WebPushException
        send = push.webpush_sender(self.cfg)
        sub = subscription()
        with mock.patch('pywebpush.webpush') as fake:
            self.assertEqual(send(sub, '{}'), 'ok')
            self.assertEqual(fake.call_args.kwargs['vapid_claims'], {'sub': 'mailto:ops@example.com'})
            fake.side_effect = WebPushException('gone', response=mock.Mock(status_code=410))
            self.assertEqual(send(sub, '{}'), 'gone')
            fake.side_effect = WebPushException('busy', response=mock.Mock(status_code=503))
            self.assertEqual(send(sub, '{}'), 'failed')
            fake.side_effect = ConnectionError('no network')
            self.assertEqual(send(sub, '{}'), 'failed')

    def test_a_real_order_step_reaches_the_customers_phone(self):
        b = self.customer(self.on)
        self.subscribe(b)
        with self.engine.begin() as c:
            from app import notifications
            notifications.notify(c, b.uid, 'order_ready', 'Order ready', 'Imizi Kitchen has your order ready.',
                                 '/app/orders/o9')
            c.execute(sa.text('UPDATE notifications SET created_at = :n WHERE user_id = :u'), {'n': NOW, 'u': b.uid})
        sent = []
        push.send_due(self.engine, lambda sub, body: sent.append(json.loads(body)) or 'ok', NOW)
        self.assertEqual([(s['title'], s['url']) for s in sent], [('Order ready', '/app/orders/o9')])


if __name__ == '__main__':
    unittest.main()
