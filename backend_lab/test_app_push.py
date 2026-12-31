"""Notifications to the phone apps through Firebase (app/fcm.py, app/push.py, migration 0038).

The apps register the phone's Firebase address with the signed-in session. The same sender that does web push posts
new notes to it, and only while that session is alive: signing out anywhere stops them. Off unless
KE_FIREBASE_KEY_FILE points at the project's service account key. Nothing here talks to Google.
"""
import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import fcm, push  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

TOKEN = 'fcm-token-' + 'a' * 140
NOTE = {'id': 7, 'title': 'On its way', 'body': 'A courier has it.', 'link': '/app/orders/o1'}


def key_file(folder, **changes):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    data = {'type': 'service_account', 'project_id': 'kigali-test', 'private_key': pem,
            'client_email': 'sender@kigali-test.iam.gserviceaccount.com', **changes}
    path = Path(folder) / 'key.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    return str(path)


class Answer:
    def __init__(self, status, data=None):
        self.status_code, self.data = status, data or {}

    def json(self):
        return self.data


class Google:
    """Stands in for both of Google's addresses."""

    def __init__(self, send=200):
        self.calls, self.send_status = [], send

    def post(self, url, **kw):
        self.calls.append((url, kw))
        if url == fcm.TOKEN_URL:
            return Answer(200, {'access_token': 'ya29.test', 'expires_in': 3600})
        return Answer(self.send_status)


class FirebaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def config(self):
        return fcm.load_config({'KE_FIREBASE_KEY_FILE': key_file(self.folder.name)})

    def test_off_without_a_key_file_and_a_bad_one_stops_the_server(self):
        self.assertIsNone(fcm.load_config({}))
        for env in ({'KE_FIREBASE_KEY_FILE': str(Path(self.folder.name) / 'absent.json')},
                    {'KE_FIREBASE_KEY_FILE': key_file(self.folder.name, type='authorized_user')},
                    {'KE_FIREBASE_KEY_FILE': key_file(self.folder.name, private_key='nonsense')}):
            with self.assertRaises(ValueError) as caught:
                fcm.load_config(env)
            self.assertNotIn('nonsense', str(caught.exception))
        self.assertEqual(self.config().project_id, 'kigali-test')

    def test_a_note_is_posted_with_one_sign_in_for_many_messages(self):
        google = Google()
        send = fcm.sender(self.config(), post=google.post, clock=lambda: 1000)
        self.assertEqual((send(TOKEN, NOTE), send(TOKEN, NOTE)), ('ok', 'ok'))
        self.assertEqual([url for url, _ in google.calls].count(fcm.TOKEN_URL), 1)
        url, kw = google.calls[-1]
        self.assertEqual(url, 'https://fcm.googleapis.com/v1/projects/kigali-test/messages:send')
        self.assertEqual(kw['headers']['Authorization'], 'Bearer ya29.test')
        message = kw['json']['message']
        self.assertEqual(message['token'], TOKEN)
        self.assertEqual(message['notification'], {'title': 'On its way', 'body': 'A courier has it.'})
        self.assertEqual(message['data'], {'link': '/app/orders/o1'})

    def test_a_phone_google_no_longer_knows_is_gone_other_troubles_are_not(self):
        cfg = self.config()
        for status, outcome in ((404, 'gone'), (400, 'failed'), (500, 'failed')):
            with self.subTest(status=status):
                self.assertEqual(fcm.sender(cfg, post=Google(status).post)(TOKEN, NOTE), outcome)

        def unreachable(url, **kw):
            raise OSError('no network')
        self.assertEqual(fcm.sender(cfg, post=unreachable)(TOKEN, NOTE), 'failed')


@unittest.skipUnless(READY, SKIP)
class DeviceTests(PageHarness, unittest.TestCase):
    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM device_tokens'))
            c.execute(sa.text('DELETE FROM push_subscriptions'))
            c.execute(sa.text('DELETE FROM notifications'))
        self.sent = []

    def signed_in(self, phone=None):
        api = client(self.app)
        phone = phone or self.phone()
        api.post('/auth/request-code', json={'phone': phone})
        r = api.post('/auth/verify', json={'phone': phone, 'code': self.sender.last(phone)}).json()
        api.headers['Authorization'] = f"Bearer {r['token']}"
        api.uid, api.token = r['user_id'], r['token']
        return api

    def register(self, api, token=TOKEN, platform='android'):
        return api.post('/auth/device', json={'token': token, 'platform': platform})

    def owners(self):
        with self.engine.begin() as c:
            return [r[0] for r in c.execute(sa.text('SELECT user_id FROM device_tokens ORDER BY id'))]

    def note(self, user_id):
        with self.engine.begin() as c:
            c.execute(sa.text('INSERT INTO notifications (user_id, kind, title, body, link, created_at) '
                              "VALUES (:u, 'order', 'On its way', 'A courier has it.', '/app/orders/o1', :t)"),
                      {'u': user_id, 't': NOW})

    def run_sender(self, outcome='ok', now=NOW):
        return push.send_due(self.engine, None, now,
                             send_device=lambda token, note: self.sent.append((token, note['title'])) or outcome)

    def test_a_phone_is_kept_for_whoever_last_signed_in_on_it(self):
        first, second = self.signed_in(), self.signed_in()
        self.assertEqual(self.register(first).status_code, 204)
        self.assertEqual(self.register(first).status_code, 204)
        self.assertEqual(self.owners(), [first.uid])
        self.register(second)
        self.assertEqual(self.owners(), [second.uid])

    def test_who_may_register_and_with_what(self):
        self.assertEqual(client(self.app).post('/auth/device', json={'token': TOKEN, 'platform': 'android'}).status_code,
                         401)
        api = self.signed_in()
        for body in ({'token': 'short', 'platform': 'android'}, {'token': 'a' * 5000, 'platform': 'android'},
                     {'token': TOKEN, 'platform': 'windows'}, {'token': TOKEN + ' x', 'platform': 'ios'}, {}):
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(api.post('/auth/device', json=body).status_code, 422)
        self.assertEqual(self.owners(), [])

    def test_one_person_keeps_only_their_newest_phones(self):
        api = self.signed_in()
        for i in range(push.MAX_PER_USER + 2):
            self.register(api, token=f'{i:03d}-' + TOKEN)
        self.assertEqual(len(self.owners()), push.MAX_PER_USER)

    def test_a_note_goes_to_the_phone_once(self):
        api = self.signed_in()
        self.register(api)
        self.note(api.uid)
        self.assertEqual(self.run_sender()['sent'], 1)
        self.assertEqual(self.sent, [(TOKEN, 'On its way')])
        self.assertEqual(self.run_sender()['notes'], 0)

    def test_a_server_without_firebase_leaves_phone_only_notes_alone(self):
        api = self.signed_in()
        self.register(api)
        self.note(api.uid)
        self.assertEqual(push.send_due(self.engine, lambda *a: 'ok', NOW)['notes'], 0)
        self.assertEqual(self.run_sender()['sent'], 1)

    def test_a_gone_phone_is_forgotten_and_a_failed_send_is_not(self):
        api = self.signed_in()
        self.register(api)
        self.note(api.uid)
        self.run_sender('failed')
        self.assertEqual(self.owners(), [api.uid])
        self.note(api.uid)
        self.run_sender('gone')
        self.assertEqual(self.owners(), [])

    def test_nothing_is_sent_once_the_session_has_ended(self):
        api = self.signed_in()
        self.register(api)
        later = NOW + timedelta(seconds=self.auth.cfg.session_ttl_seconds + 1)
        self.note(api.uid)
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE notifications SET created_at = :t'), {'t': later})
        self.assertEqual(self.run_sender(now=later)['notes'], 0)

    def test_signing_out_in_the_app_the_website_or_everywhere_stops_them(self):
        def by_api(api):
            api.post('/auth/sign-out')

        def by_website(api):  # the customer app shows the website, with this same session
            web = client(self.app)
            web.cookies.set('ke_session', api.token)
            web.post('/app/sign-out')

        def everywhere(api):
            api.post('/auth/sign-out-everywhere')

        keeper = self.signed_in()
        self.register(keeper, token='keeper-' + TOKEN)
        for how in (by_api, by_website, everywhere):
            with self.subTest(how=how.__name__):
                api = self.signed_in()
                self.register(api)
                how(api)
                self.assertEqual(self.owners(), [keeper.uid])


if __name__ == '__main__':
    unittest.main()
