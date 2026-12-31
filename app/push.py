"""Web push: the in-app notes (app/notifications.py) also reach a locked phone, for people who switch it on.

A person taps "Turn on phone notifications" on their inbox page; their browser asks them, and if they allow it, sends us
its push address (endpoint, on Google's, Mozilla's, Apple's or Microsoft's push service) and two public keys
(table push_subscriptions, migration 0033). A sender in the background (PushWorker, a few seconds apart) picks up new
notes for people with a subscription, marks each note pushed in the same statement that claims it (so a note goes
out once even with four sites running a sender) and posts it to each of their browsers, encrypted with those keys
and signed with our VAPID key. A browser the push service says is gone (404 or 410) is removed.

Only a known push service is ever contacted: the endpoint comes from the browser, so any other address is refused
rather than letting a visitor make our server call it. Push is off unless the VAPID keys are set (KE_VAPID_PUBLIC_KEY,
KE_VAPID_PRIVATE_KEY, KE_VAPID_SUBJECT); `python -m app.push` prints a new pair. On iPhone it works only for a site
added to the home screen (iOS 16.4 and later); every browser needs HTTPS, or localhost for testing.
"""
import base64
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlparse

from sqlalchemy import text

log = logging.getLogger('kigali_eats.push')

PUSH_HOSTS = ('fcm.googleapis.com', 'updates.push.services.mozilla.com', 'web.push.apple.com')
PUSH_HOST_SUFFIXES = ('.push.apple.com', '.notify.windows.com', '.push.services.mozilla.com')
MAX_PER_USER = 10           # browsers one person may have switched on; the oldest goes first
WINDOW_MINUTES = 15         # a note older than this when the sender sees it is not pushed: it is old news
BATCH = 50
EVERY_SECONDS = 5
_B64URL = re.compile(r'[A-Za-z0-9_-]+={0,2}')


class PushError(ValueError):
    """The browser sent a subscription we cannot use."""


@dataclass(frozen=True)
class PushConfig:
    public_key: str   # base64url, the browser's applicationServerKey
    private_key: str  # base64url raw 32 bytes
    subject: str      # mailto: or https:, so a push service can reach the sender


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def _public_from_private(private_key):
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid02
    vapid = Vapid02.from_string(private_key)
    return _b64(vapid.public_key.public_bytes(serialization.Encoding.X962,
                                              serialization.PublicFormat.UncompressedPoint))


def generate_keys():
    from py_vapid import Vapid02
    vapid = Vapid02()
    vapid.generate_keys()
    private = _b64(vapid.private_key.private_numbers().private_value.to_bytes(32, 'big'))
    return {'private_key': private, 'public_key': _public_from_private(private)}


def load_push_config(env):
    """PushConfig from the environment, or None when push is off (none of the three set). Half set is an error."""
    names = ('KE_VAPID_PUBLIC_KEY', 'KE_VAPID_PRIVATE_KEY', 'KE_VAPID_SUBJECT')
    values = [(env.get(n) or '').strip() for n in names]
    if not any(values):
        return None
    if not all(values):
        raise ValueError(f'Set all of {", ".join(names)} for phone notifications, or none of them')
    public, private, subject = values
    if not subject.startswith(('mailto:', 'https://')):
        raise ValueError('KE_VAPID_SUBJECT must start with mailto: or https://')
    try:
        derived = _public_from_private(private)
    except Exception:
        raise ValueError('KE_VAPID_PRIVATE_KEY is not a VAPID private key; make a pair with python -m app.push') from None
    if derived != public.rstrip('='):
        raise ValueError('KE_VAPID_PUBLIC_KEY does not belong to KE_VAPID_PRIVATE_KEY')
    return PushConfig(derived, private, subject)


def known_push_service(endpoint):
    parsed = urlparse(endpoint)
    host = (parsed.hostname or '').lower()
    return (parsed.scheme == 'https' and parsed.port in (None, 443) and not parsed.username
            and (host in PUSH_HOSTS or host.endswith(PUSH_HOST_SUFFIXES)))


def _clean_subscription(data):
    if not isinstance(data, dict) or not isinstance(data.get('keys'), dict):
        raise PushError('That is not a browser subscription.')
    endpoint, keys = data.get('endpoint'), data['keys']
    p256dh, auth = keys.get('p256dh'), keys.get('auth')
    if not isinstance(endpoint, str) or len(endpoint) > 1000 or not known_push_service(endpoint):
        raise PushError('That browser uses a push service we do not know.')
    for value, low, high in ((p256dh, 80, 100), (auth, 16, 30)):
        if not isinstance(value, str) or not low <= len(value) <= high or not _B64URL.fullmatch(value):
            raise PushError('That is not a browser subscription.')
    return endpoint, p256dh, auth


def subscribe(conn, user_id, data):
    """Keep this browser for this person. The same browser signed in as someone else moves to them."""
    endpoint, p256dh, auth = _clean_subscription(data)
    conn.execute(text(
        'INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth) VALUES (:u, :e, :p, :a) '
        'ON CONFLICT (endpoint) DO UPDATE SET user_id = EXCLUDED.user_id, p256dh = EXCLUDED.p256dh, '
        'auth = EXCLUDED.auth, failures = 0'), {'u': user_id, 'e': endpoint, 'p': p256dh, 'a': auth})
    conn.execute(text(
        'DELETE FROM push_subscriptions WHERE user_id = :u AND id NOT IN '
        '(SELECT id FROM push_subscriptions WHERE user_id = :u ORDER BY id DESC LIMIT :n)'),
        {'u': user_id, 'n': MAX_PER_USER})


def unsubscribe(conn, user_id, endpoint):
    if isinstance(endpoint, str):
        conn.execute(text('DELETE FROM push_subscriptions WHERE user_id = :u AND endpoint = :e'),
                     {'u': user_id, 'e': endpoint})


def subscription_count(conn, user_id):
    return conn.execute(text('SELECT count(*) FROM push_subscriptions WHERE user_id = :u'), {'u': user_id}).scalar()


def register_device(conn, user_id, token, platform, session_jti, session_expires_at):
    """Keep this app's Firebase address for this session. A phone signed in as someone else moves to them."""
    conn.execute(text(
        'INSERT INTO device_tokens (user_id, token, platform, session_jti, session_expires_at) '
        'VALUES (:u, :t, :p, :j, :e) ON CONFLICT (token) DO UPDATE SET user_id = EXCLUDED.user_id, '
        'platform = EXCLUDED.platform, session_jti = EXCLUDED.session_jti, '
        'session_expires_at = EXCLUDED.session_expires_at'),
        {'u': user_id, 't': token, 'p': platform, 'j': session_jti, 'e': session_expires_at})
    conn.execute(text(
        'DELETE FROM device_tokens WHERE user_id = :u AND id NOT IN '
        '(SELECT id FROM device_tokens WHERE user_id = :u ORDER BY session_expires_at DESC, id DESC LIMIT :n)'),
        {'u': user_id, 'n': MAX_PER_USER})


def claim_due(conn, now, limit=BATCH, web=True, devices=False):
    """New notes for people this server can reach (a browser switched on, or one of our apps signed in), marked
    pushed as they are claimed."""
    return [dict(r) for r in conn.execute(text(
        'UPDATE notifications n SET pushed_at = :now WHERE n.id IN ('
        '  SELECT m.id FROM notifications m WHERE m.pushed_at IS NULL AND m.created_at >= :since '
        '  AND ((:web AND EXISTS (SELECT 1 FROM push_subscriptions s WHERE s.user_id = m.user_id)) '
        '    OR (:dev AND EXISTS (SELECT 1 FROM device_tokens d WHERE d.user_id = m.user_id '
        '                        AND d.session_expires_at > :now))) '
        '  ORDER BY m.id LIMIT :n FOR UPDATE SKIP LOCKED) '
        'RETURNING n.id, n.user_id, n.title, n.body, n.link'),
        {'now': now, 'since': now - timedelta(minutes=WINDOW_MINUTES), 'n': limit, 'web': web, 'dev': devices}).mappings().all()]


def payload(note):
    return json.dumps({'title': note['title'], 'body': note['body'], 'url': note['link'] or '/app/',
                       'tag': f"ke-{note['id']}"}, separators=(',', ':'))


def webpush_sender(cfg):
    """Posts one encrypted note to one browser. Returns 'ok', 'gone' (remove the browser) or 'failed'."""
    import pywebpush

    def send(subscription, body):
        try:
            pywebpush.webpush(subscription_info=subscription, data=body, vapid_private_key=cfg.private_key,
                    vapid_claims={'sub': cfg.subject}, ttl=3600, timeout=10)
            return 'ok'
        except pywebpush.WebPushException as exc:
            status = getattr(exc.response, 'status_code', None)
            return 'gone' if status in (404, 410) else 'failed'
        except Exception:  # the push service is away: try the next note, never stop the sender
            return 'failed'
    return send


def send_due(engine, send, now, send_device=None):
    """One round: claim due notes, then post them outside the claiming transaction. Returns counts.

    send posts to a browser (None: web push is off), send_device to an app (None: Firebase is off)."""
    with engine.begin() as conn:
        notes = claim_due(conn, now, web=send is not None, devices=send_device is not None)
        if not notes:
            return {'notes': 0, 'sent': 0, 'gone': 0, 'failed': 0}
        subs = conn.execute(text(
            'SELECT id, user_id, endpoint, p256dh, auth FROM push_subscriptions WHERE user_id = ANY(:u)'),
            {'u': sorted({n['user_id'] for n in notes})}).mappings().all() if send else []
        phones = conn.execute(text(
            'SELECT id, user_id, token FROM device_tokens WHERE user_id = ANY(:u) AND session_expires_at > :now'),
            {'u': sorted({n['user_id'] for n in notes}), 'now': now}).mappings().all() if send_device else []
    counts = {'notes': len(notes), 'sent': 0, 'gone': 0, 'failed': 0}
    results = {}
    for note in notes:
        body = payload(note)
        for sub in (s for s in subs if s['user_id'] == note['user_id']):
            if results.get(sub['id']) == 'gone':
                continue
            outcome = send({'endpoint': sub['endpoint'], 'keys': {'p256dh': sub['p256dh'], 'auth': sub['auth']}},
                           body)
            results[sub['id']] = outcome if outcome == 'gone' else results.get(sub['id'], outcome)
            counts['sent' if outcome == 'ok' else outcome] += 1
    gone_phones = set()
    for note in notes:
        for phone in (d for d in phones if d['user_id'] == note['user_id']):
            if phone['id'] not in gone_phones:
                outcome = send_device(phone['token'], note)
                counts['sent' if outcome == 'ok' else outcome] += 1
                if outcome == 'gone':
                    gone_phones.add(phone['id'])
    with engine.begin() as conn:
        for phone_id in gone_phones:
            conn.execute(text('DELETE FROM device_tokens WHERE id = :i'), {'i': phone_id})
        for sub_id, outcome in results.items():
            if outcome == 'gone':
                conn.execute(text('DELETE FROM push_subscriptions WHERE id = :i'), {'i': sub_id})
            elif outcome == 'ok':
                conn.execute(text('UPDATE push_subscriptions SET last_sent_at = :n, failures = 0 WHERE id = :i'),
                             {'n': now, 'i': sub_id})
            else:
                conn.execute(text('UPDATE push_subscriptions SET failures = failures + 1 WHERE id = :i'),
                             {'i': sub_id})
    return counts


class PushWorker:
    """Runs send_due every `every` seconds in a thread of its own. A failed round is logged by kind and skipped."""

    def __init__(self, engine, send, clock, every=EVERY_SECONDS, send_device=None):
        self.engine, self.send, self.clock, self.every = engine, send, clock, every
        self.send_device = send_device
        self._halt, self._thread = threading.Event(), None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._halt.clear()
        self._thread = threading.Thread(target=self._loop, name='push-sender', daemon=True)
        self._thread.start()

    def stop(self, timeout=15):
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _loop(self):
        while not self._halt.is_set():
            started = time.monotonic()
            try:
                send_due(self.engine, self.send, self.clock(), self.send_device)
            except Exception as exc:
                log.error('push round failed: %s', type(exc).__name__)
            self._halt.wait(max(0.0, self.every - (time.monotonic() - started)))


def attach(app, engine, cfg, send=None, every=EVERY_SECONDS, send_device=None):
    """Run a PushWorker for as long as `app` is up (app.state.push_worker)."""
    from contextlib import asynccontextmanager
    worker = PushWorker(engine, send or (webpush_sender(cfg) if cfg else None), app.state.clock, every, send_device)
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        worker.start()
        try:
            async with inner(application) as state:
                yield state
        finally:
            worker.stop()

    app.router.lifespan_context = lifespan
    app.state.push_worker = worker
    return worker


if __name__ == '__main__':
    keys = generate_keys()
    print('# phone notifications (web push): add these to .env')
    print(f"KE_VAPID_PUBLIC_KEY={keys['public_key']}")
    print(f"KE_VAPID_PRIVATE_KEY={keys['private_key']}")
    print('KE_VAPID_SUBJECT=mailto:support@example.com')
