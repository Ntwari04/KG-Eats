"""Notifications to the phone apps through Firebase Cloud Messaging (the HTTP v1 API).

Off unless KE_FIREBASE_KEY_FILE is the path of the Firebase project's service account key (Firebase console, Project
settings, Service accounts). That file is a secret and stays outside the repository. It is used to sign a short
request to Google for an access token; the token is kept until shortly before it expires. No Firebase library is
needed on the server.
"""
import base64
import json
import logging
import threading
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger('kigali_eats.push')

TOKEN_URL = 'https://oauth2.googleapis.com/token'
SEND_URL = 'https://fcm.googleapis.com/v1/projects/{}/messages:send'
SCOPE = 'https://www.googleapis.com/auth/firebase.messaging'


@dataclass(frozen=True, repr=False)  # never print the key
class FirebaseConfig:
    project_id: str
    client_email: str
    private_key: object


def load_config(env):
    """FirebaseConfig, or None when KE_FIREBASE_KEY_FILE is not set. A file that cannot be used is an error."""
    path = (env.get('KE_FIREBASE_KEY_FILE') or '').strip()
    if not path:
        return None
    try:
        from cryptography.hazmat.primitives.serialization import load_pem_private_key
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        if data['type'] != 'service_account':
            raise ValueError
        key = load_pem_private_key(data['private_key'].encode(), password=None)
        return FirebaseConfig(str(data['project_id']), str(data['client_email']), key)
    except Exception:
        raise ValueError('KE_FIREBASE_KEY_FILE is not a readable Firebase service account key file') from None


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def _assertion(cfg, now):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    head = _b64(json.dumps({'alg': 'RS256', 'typ': 'JWT'}).encode())
    claims = _b64(json.dumps({'iss': cfg.client_email, 'scope': SCOPE, 'aud': TOKEN_URL,
                              'iat': now, 'exp': now + 3600}).encode())
    signature = cfg.private_key.sign(f'{head}.{claims}'.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f'{head}.{claims}.{_b64(signature)}'


def sender(cfg, post=httpx.post, clock=time.time):
    """send(device_token, note) -> 'ok', 'gone' (forget the phone) or 'failed'."""
    held = {'token': None, 'until': 0}
    lock = threading.Lock()

    def access_token():
        with lock:
            now = int(clock())
            if now >= held['until']:
                r = post(TOKEN_URL, data={'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
                                          'assertion': _assertion(cfg, now)}, timeout=10)
                if r.status_code != 200:
                    raise RuntimeError(f'Google refused the Firebase key (HTTP {r.status_code})')
                data = r.json()
                held.update(token=data['access_token'], until=now + int(data.get('expires_in', 3600)) - 60)
            return held['token']

    def send(device_token, note):
        message = {'token': device_token,
                   'notification': {'title': note['title'], 'body': note['body']},
                   'data': {'link': note['link'] or '/app/'},
                   'android': {'priority': 'HIGH', 'notification': {'tag': f"ke-{note['id']}"}},
                   'apns': {'payload': {'aps': {'sound': 'default'}}}}
        try:
            r = post(SEND_URL.format(cfg.project_id), json={'message': message},
                     headers={'Authorization': f'Bearer {access_token()}'}, timeout=10)
        except Exception as exc:  # Google is away: try the next note, never stop the sender
            log.error('firebase send failed: %s', type(exc).__name__)
            return 'failed'
        if r.status_code == 200:
            return 'ok'
        if r.status_code == 404:  # UNREGISTERED: the app was removed or the address replaced
            return 'gone'
        if r.status_code == 401:
            held['until'] = 0  # ask for a fresh access token next time
        log.error('firebase send failed: HTTP %s', r.status_code)
        return 'failed'
    return send
