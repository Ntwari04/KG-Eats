"""Phone sign-in: one-time codes and signed session tokens.

Flow: request_code sends a short code by SMS; verify_code checks it and, if
right, returns a session token (creating a customer account on first sign-in).
authenticate turns a token back into the signed-in user, reading the role from
the database every time so role changes and suspensions take effect at once.

Rules:
- Codes are single use, expire, and are stored only as a keyed hash.
- Too many wrong tries use the code up and block the number for a while, but
  only for the network address that made them: from there no new code is sent
  and even the right code is refused, while the real person elsewhere can ask
  for a fresh code. So a stranger cannot lock someone out of their account.
- Code requests are capped per number from one address, per number from all
  addresses together (which bounds guessing), and per address across numbers.
  The address comes from app/client_ip.py; when it is unknown, all such
  requests share one bucket, as before.
- Every limit comes from config/auth.json, never from constants here.
- Tokens are HMAC-signed with a secret (KE_AUTH_SECRET, at least 32 bytes) and
  carry only user id, issue time and expiry.

Sign-in attempts are written to auth_events (see app/audit.py record_auth_event): requests, refusals, wrong
codes, the lock-out, sign-ins and sign-outs. The phone number is stored there, never put in a log line.

IMPORTANT for callers: verify_code *returns* a failure instead of raising, so
the wrong-try counter is committed along with the rest of the request. Never
roll the transaction back because a sign-in failed, or the counter is lost.

SMS delivery goes through a sender object with send(phone, code). Only a
simulated sender exists; a real SMS gateway drops in later.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path


DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'auth.json'
ENV_CONFIG_PATH = 'KE_AUTH_CONFIG'
ENV_SECRET = 'KE_AUTH_SECRET'
MIN_SECRET_BYTES = 32
_TOKEN_ID = re.compile(r'^[0-9a-f]{32}$')
NEW_USER_ROLE = 'customer'

# Rwandan mobile numbers: 072/073 and 078/079 followed by seven digits.
_LOCAL_NUMBER = re.compile(r'^7[2389][0-9]{7}$')


def text(sql):
    # Imported lazily so phone, token and config code works without SQLAlchemy installed.
    from sqlalchemy import text as sql_text
    return sql_text(sql)


class AuthError(Exception):
    """Sign-in or session problem."""


class PhoneLocked(AuthError):
    """Too many wrong codes; this number is blocked for now."""


class RateLimited(AuthError):
    """Too many codes requested for this number."""


@dataclass(frozen=True)
class AuthConfig:
    code_length: int
    code_ttl_seconds: int
    max_attempts: int
    lockout_seconds: int
    max_code_requests_per_hour: int        # one number, from one address
    session_ttl_seconds: int
    max_code_requests_per_number_per_hour: int = None   # one number, from every address together (None: no more)
    max_code_requests_per_address_per_hour: int = None  # one address, for any numbers (None: no limit)

    def __post_init__(self):
        for f in fields(self):
            value = getattr(self, f.name)
            if value is None and f.default is None:
                continue
            if type(value) is not int:
                raise ValueError(f'{f.name} must be a whole number, got {value!r}')
            if value < 1:
                raise ValueError(f'{f.name} must be at least 1, got {value}')
        if not 4 <= self.code_length <= 10:
            raise ValueError('code_length must be between 4 and 10')


def load_auth_config(path=None):
    """Read limits from `path`, else $KE_AUTH_CONFIG, else config/auth.json."""
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(AuthConfig)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError(f'{path}: keys must be exactly {sorted(expected)}')
    return AuthConfig(**data)


def secret_from_env():
    value = os.environ.get(ENV_SECRET)
    if not value:
        raise RuntimeError(f'Set {ENV_SECRET} to a random secret of at least {MIN_SECRET_BYTES} bytes')
    return value.encode()


def normalize_phone(raw):
    """Return the number as +2507xxxxxxxx, or raise ValueError."""
    if not isinstance(raw, str):
        raise ValueError('Phone number must be text')
    cleaned = raw.strip().replace(' ', '').replace('-', '')
    for prefix in ('+250', '250', '0', ''):
        if cleaned.startswith(prefix) and _LOCAL_NUMBER.match(cleaned[len(prefix):]):
            return '+250' + cleaned[len(prefix):]
    raise ValueError('Enter a Rwandan mobile number such as 0788 123 456')


REVIEW_MAX_PHONES = 2
REVIEW_MAX_WRONG_PER_DAY = 20  # the code never changes, so guessing it is capped far below the usual limits
_GUESSABLE = ('012345', '123456', '234567', '345678', '456789', '567890', '987654', '876543', '765432', '654321')


@dataclass(frozen=True)
class ReviewAccess:
    """Sign-in for app store reviewers, who cannot receive our SMS: these numbers get this code, and no message."""
    phones: frozenset
    code: str = field(repr=False)


def load_review_access(env):
    """ReviewAccess from KE_REVIEW_PHONES and KE_REVIEW_CODE, or None when neither is set. Half set or unsafe is an
    error; the messages never repeat the code."""
    phones, code = (env.get('KE_REVIEW_PHONES') or '').strip(), (env.get('KE_REVIEW_CODE') or '').strip()
    if not phones and not code:
        return None
    if not phones or not code:
        raise ValueError('Set both KE_REVIEW_PHONES and KE_REVIEW_CODE for store reviewer sign-in, or neither')
    numbers = frozenset(normalize_phone(p) for p in phones.split(',') if p.strip())
    if not 1 <= len(numbers) <= REVIEW_MAX_PHONES:
        raise ValueError(f'KE_REVIEW_PHONES takes 1 or {REVIEW_MAX_PHONES} numbers')
    if not re.fullmatch(r'[0-9]{6}', code) or len(set(code)) == 1 or code in _GUESSABLE:
        raise ValueError('KE_REVIEW_CODE must be 6 digits that are not easy to guess')
    return ReviewAccess(numbers, code)


def generate_code(length):
    return str(secrets.randbelow(10 ** length)).zfill(length)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _unb64(text_):
    return base64.urlsafe_b64decode(text_ + '=' * (-len(text_) % 4))


def _aware(now):
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('now must be timezone-aware')
    return now


class SimulatedCodeSender:
    """Development stand-in for SMS: remembers codes instead of sending them."""

    def __init__(self):
        self.sent = []

    def send(self, phone, code):
        self.sent.append((phone, code))


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    reason: str = None      # 'invalid' or 'locked' when not ok
    user_id: str = None
    token: str = None


class AuthService:
    def __init__(self, cfg, secret, sender, review=None):
        if not isinstance(secret, bytes) or len(secret) < MIN_SECRET_BYTES:
            raise ValueError(f'Secret must be bytes, at least {MIN_SECRET_BYTES} long')
        if review is not None and cfg.code_length != len(review.code):
            raise ValueError('The reviewer code must be as long as code_length')
        self.cfg, self._secret, self.sender = cfg, secret, sender
        self.review = review  # None: off

    def pin_secret(self):
        """The key wallet PINs are hashed with: derived from the server secret, so the signing secret itself is
        never used for anything else."""
        return hmac.new(self._secret, b'ke-wallet-pin-v1', hashlib.sha256).digest()

    # --- tokens ---------------------------------------------------------------
    def _sign(self, payload_b64):
        return _b64(hmac.new(self._secret, payload_b64.encode(), hashlib.sha256).digest())

    def create_token(self, user_id, now=None, generation=0):
        """A session token. `generation` is the user's session generation when it is issued (see sign_out_everywhere)."""
        now = _aware(now)
        issued = int(now.timestamp())
        payload = json.dumps({'sub': user_id, 'iat': issued, 'jti': uuid.uuid4().hex, 'gen': generation,
                              'exp': issued + self.cfg.session_ttl_seconds},
                             sort_keys=True, separators=(',', ':'))
        body = _b64(payload.encode())
        return f'{body}.{self._sign(body)}'

    def _read(self, token):
        """The claims of a genuinely signed, well-formed token (expiry is not looked at), or AuthError."""
        try:
            body, signature = token.split('.')
            if not hmac.compare_digest(signature.encode('ascii'), self._sign(body).encode()):
                raise AuthError('Bad token')
            claims = json.loads(_unb64(body))
            user_id, expires, jti = claims['sub'], claims['exp'], claims['jti']
        except AuthError:
            raise
        except Exception as exc:  # malformed in any way
            raise AuthError('Bad token') from exc
        if type(expires) is not int or not isinstance(user_id, str):
            raise AuthError('Bad token')
        if not isinstance(jti, str) or not _TOKEN_ID.match(jti):  # also refuses tokens issued before ids existed
            raise AuthError('Bad token')
        if type(claims.get('gen')) is not int or claims['gen'] < 0:  # and before generations existed
            raise AuthError('Bad token')
        return claims

    def _claims(self, token, now):
        claims = self._read(token)
        if int(_aware(now).timestamp()) >= claims['exp']:
            raise AuthError('Session expired')
        return claims

    def verify_token(self, token, now=None):
        """Return the user id in a valid, unexpired token, or raise AuthError."""
        return self._claims(token, now)['sub']

    def token_id(self, token):
        """The id of a genuinely signed token, or AuthError."""
        return self._read(token)['jti']

    def session(self, token):
        """(id, expiry) of a genuinely signed token, or AuthError."""
        claims = self._read(token)
        return claims['jti'], datetime.fromtimestamp(claims['exp'], timezone.utc)

    def authenticate(self, conn, token, now=None):
        """The signed-in user for a token: {'id', 'role', 'phone'}. Role is read fresh.

        A token that was signed out (revoke_token), or issued before the person last signed out everywhere,
        is refused, whatever device still holds it."""
        claims = self._claims(token, now)
        if conn.execute(text('SELECT 1 FROM revoked_tokens WHERE jti = :j'), {'j': claims['jti']}).first():
            raise AuthError('Signed out')
        row = conn.execute(text('SELECT id, role, phone, session_generation FROM users WHERE id = :i'),
                           {'i': claims['sub']}).mappings().first()
        if row is None:
            raise AuthError('Unknown user')
        if row['session_generation'] != claims['gen']:
            raise AuthError('Signed out')
        return {'id': row['id'], 'role': row['role'], 'phone': row['phone']}

    def revoke_token(self, conn, token, now=None):
        """Sign out: end this one session. Quietly does nothing for a token that is not genuine, already
        expired or already revoked, so signing out always works. Returns True when a session was ended."""
        now = _aware(now)
        try:
            claims = self._read(token)
        except AuthError:
            return False
        expires = datetime.fromtimestamp(claims['exp'], timezone.utc)
        conn.execute(text('DELETE FROM revoked_tokens WHERE expires_at <= :now'), {'now': now})  # past their use
        if expires <= now:
            return False
        conn.execute(text('DELETE FROM device_tokens WHERE session_jti = :j'), {'j': claims['jti']})
        ended = conn.execute(text(
            'INSERT INTO revoked_tokens (jti, user_id, revoked_at, expires_at) '
            'SELECT CAST(:j AS text), id, CAST(:now AS timestamptz), CAST(:e AS timestamptz) FROM users WHERE id = :u '
            'ON CONFLICT (jti) DO NOTHING'),
            {'j': claims['jti'], 'u': claims['sub'], 'now': now, 'e': expires})
        if ended.rowcount != 1:
            return False
        from app import audit
        phone = conn.execute(text('SELECT phone FROM users WHERE id = :u'), {'u': claims['sub']}).scalar()
        audit.record_auth_event(conn, 'signed_out', phone, claims['sub'], now)
        return True

    def sign_out_everywhere(self, conn, user_id, now=None):
        """End every session this person has, on every device, the current one included: their session
        generation goes up by one and tokens of an earlier generation are refused from then on. Signing in
        again afterwards works at once. Returns False when there is no such user."""
        now = _aware(now)
        row = conn.execute(text(
            'UPDATE users SET session_generation = session_generation + 1 WHERE id = :u RETURNING phone'),
            {'u': user_id}).first()
        if row is None:
            return False
        # a browser switched on for phone notifications keeps receiving this person's notes until it is removed
        conn.execute(text('DELETE FROM push_subscriptions WHERE user_id = :u'), {'u': user_id})
        conn.execute(text('DELETE FROM device_tokens WHERE user_id = :u'), {'u': user_id})
        from app import audit
        audit.record_auth_event(conn, 'signed_out_everywhere', row[0], user_id, now)
        return True

    # --- codes ----------------------------------------------------------------
    def _hash(self, phone, code):
        return hmac.new(self._secret, f'{phone}:{code}'.encode(), hashlib.sha256).hexdigest()

    def request_code(self, conn, phone, now=None, deliver=None, also=None):
        """Send a new code. Raises ValueError (bad number), PhoneLocked or RateLimited."""
        now = _aware(now)
        phone = normalize_phone(phone)
        from app import client_ip
        ip = client_ip.current.get()
        # One request per number (and per address) at a time, so the hourly caps cannot be beaten by racing.
        conn.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))'), {'k': f'auth:{phone}'})
        if ip is not None:
            conn.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))'), {'k': f'auth-ip:{ip}'})
        if self._locked_here(conn, phone, ip, now):
            self._record_refusal(conn, 'code_request_blocked', phone, now)
            raise PhoneLocked('Too many wrong codes. Try again later.')
        hour_ago = now - timedelta(hours=1)
        counts = conn.execute(text(
            "SELECT COUNT(*) FILTER (WHERE phone = :p AND ip IS NOT DISTINCT FROM CAST(:ip AS inet)), "
            "COUNT(*) FILTER (WHERE phone = :p), "
            "COUNT(*) FILTER (WHERE CAST(:ip AS inet) IS NOT NULL AND ip = CAST(:ip AS inet)) "
            "FROM auth_events WHERE event = 'code_requested' AND created_at > :since "
            "AND (phone = :p OR (CAST(:ip AS inet) IS NOT NULL AND ip = CAST(:ip AS inet)))"),
            {'p': phone, 'ip': ip, 'since': hour_ago}).one()
        here, number, address = counts
        per_number, per_address = (self.cfg.max_code_requests_per_number_per_hour,
                                   self.cfg.max_code_requests_per_address_per_hour)
        if (here >= self.cfg.max_code_requests_per_hour or (per_number is not None and number >= per_number)
                or (per_address is not None and address >= per_address)):
            self._record_refusal(conn, 'code_request_limited', phone, now)
            raise RateLimited('Too many codes requested. Try again later.')
        reviewing = deliver is None and self._for_review(conn, phone)
        if reviewing and self._wrong_today(conn, phone, now) >= REVIEW_MAX_WRONG_PER_DAY:
            self._record_refusal(conn, 'code_request_limited', phone, now)
            raise RateLimited('Too many codes requested. Try again later.')
        code = self.review.code if reviewing else generate_code(self.cfg.code_length)
        conn.execute(text(
            'INSERT INTO auth_codes (phone, code_hash, created_at, expires_at) '
            'VALUES (:p, :h, :c, :e)'),
            {'p': phone, 'h': self._hash(phone, code), 'c': now,
             'e': now + timedelta(seconds=self.cfg.code_ttl_seconds)})
        from app import audit
        audit.record_auth_event(conn, 'code_requested', phone, None, now)
        # Sent before commit: if sending fails, the whole request rolls back and no code exists.
        if not reviewing:  # a reviewer reads the code in the store's review notes
            (deliver or self.sender.send)(phone, code)  # sign-in by email delivers the same code elsewhere
            if also is not None:
                also(code)  # a copy for the caller to send on; never the reviewer's fixed code

    def _for_review(self, conn, phone):
        """A listed number, and never one that belongs to an admin or a restaurant."""
        if self.review is None or phone not in self.review.phones:
            return False
        role = conn.execute(text('SELECT role FROM users WHERE phone = :p'), {'p': phone}).scalar()
        return role in (None, 'customer', 'courier')

    @staticmethod
    def _wrong_today(conn, phone, now):
        return conn.execute(text(
            "SELECT count(*) FROM auth_events WHERE phone = :p AND event IN ('wrong_code', 'locked_out') "
            'AND created_at > :since'), {'p': phone, 'since': now - timedelta(days=1)}).scalar()

    def _locked_here(self, conn, phone, ip, now):
        """Did wrong codes from this address lock this number within the lock-out time? (Unknown address: one bucket.)"""
        return conn.execute(text(
            "SELECT 1 FROM auth_events WHERE phone = :p AND event = 'locked_out' AND created_at > :since "
            'AND ip IS NOT DISTINCT FROM CAST(:ip AS inet) LIMIT 1'),
            {'p': phone, 'ip': ip, 'since': now - timedelta(seconds=self.cfg.lockout_seconds)}).first() is not None

    @staticmethod
    def _record_refusal(conn, event, phone, now):
        """A refused request rolls its own transaction back, so the refusal is written in a transaction of its
        own and survives. The same refusal straight after itself is not written again."""
        from app import audit
        with conn.engine.begin() as separate:
            audit.record_auth_event(separate, event, phone, None, now, once=True)

    def _check_code(self, conn, phone, code, now):
        """(phone, None) when the code is right, and it is used up by this call; otherwise (None, VerifyResult).
        The one place that judges a code, so sign-in and confirm_code cannot drift apart: the same lock-out,
        the same wrong-code count, the same trail."""
        invalid = VerifyResult(False, 'invalid')
        try:
            phone = normalize_phone(phone)
        except ValueError:
            return None, invalid
        if not isinstance(code, str) or not re.fullmatch(rf'[0-9]{{{self.cfg.code_length}}}', code):
            return None, invalid
        # Lock the newest code row so concurrent guesses are counted one at a time.
        row = conn.execute(text(
            'SELECT id, code_hash, expires_at, attempts, consumed_at, blocked_at '
            'FROM auth_codes WHERE phone = :p ORDER BY id DESC LIMIT 1 FOR UPDATE'),
            {'p': phone}).mappings().first()
        if row is None:
            return None, invalid
        from app import audit, client_ip
        if self._locked_here(conn, phone, client_ip.current.get(), now):
            audit.record_auth_event(conn, 'sign_in_blocked', phone, None, now, once=True)
            return None, VerifyResult(False, 'locked')
        if row['blocked_at'] is not None:  # used up by wrong codes from elsewhere: ask for a new one
            audit.record_auth_event(conn, 'code_rejected', phone, None, now, once=True)
            return None, invalid
        if row['consumed_at'] is not None or now >= row['expires_at']:
            audit.record_auth_event(conn, 'code_rejected', phone, None, now, once=True)
            return None, invalid
        if row['attempts'] >= self.cfg.max_attempts:  # defensive; blocked_at should be set
            audit.record_auth_event(conn, 'sign_in_blocked', phone, None, now, once=True)
            return None, VerifyResult(False, 'locked')
        if not hmac.compare_digest(row['code_hash'], self._hash(phone, code)):
            attempts = row['attempts'] + 1
            blocked = now if attempts >= self.cfg.max_attempts else None
            conn.execute(text('UPDATE auth_codes SET attempts = :a, blocked_at = :b WHERE id = :i'),
                         {'a': attempts, 'b': blocked, 'i': row['id']})
            audit.record_auth_event(conn, 'wrong_code' if blocked is None else 'locked_out', phone, None, now)
            return None, invalid
        conn.execute(text('UPDATE auth_codes SET consumed_at = :n WHERE id = :i'),
                     {'n': now, 'i': row['id']})
        return phone, None

    def verify_code(self, conn, phone, code, now=None):
        """Check a code and sign in. Returns a VerifyResult; never raises for a wrong code."""
        now = _aware(now)
        phone, failure = self._check_code(conn, phone, code, now)
        if failure:
            return failure
        from app import audit
        conn.execute(text(
            'INSERT INTO users (id, role, phone) VALUES (:i, :r, :p) ON CONFLICT (phone) DO NOTHING'),
            {'i': 'u-' + uuid.uuid4().hex, 'r': NEW_USER_ROLE, 'p': phone})
        user_id, generation = conn.execute(text('SELECT id, session_generation FROM users WHERE phone = :p'),
                                           {'p': phone}).one()
        audit.record_auth_event(conn, 'signed_in', phone, user_id, now)
        return VerifyResult(True, None, user_id, self.create_token(user_id, now, generation))

    def confirm_code(self, conn, phone, code, now=None, user_id=None):
        """Check a code without signing anyone in: it proves the person holds that phone right now. Never
        creates an account and never hands out a session. The code is used up and the trail records
        'code_confirmed'. Returns a VerifyResult (ok, or reason 'invalid' / 'locked')."""
        now = _aware(now)
        phone, failure = self._check_code(conn, phone, code, now)
        if failure:
            return failure
        from app import audit
        audit.record_auth_event(conn, 'code_confirmed', phone, user_id, now)
        return VerifyResult(True, None, user_id)

    # --- short-lived signed claims (a step-up, a pending new number) ---------------------------------
    def sign_claims(self, kind, user_id, now=None, ttl=600, data=None):
        """A signed token saying `kind` is true of this person for `ttl` seconds, with optional data. It has no
        session id or generation, so it can never be used as a session, and a session is never read as a claim."""
        issued = int(_aware(now).timestamp())
        payload = json.dumps({'typ': kind, 'sub': user_id, 'exp': issued + ttl, 'data': data or {}},
                             sort_keys=True, separators=(',', ':'))
        body = _b64(payload.encode())
        return f'{body}.{self._sign(body)}'

    def read_claims(self, token, kind, user_id, now=None):
        """The data of a genuine, unexpired claim of this kind for this person (an empty dict when it carries
        none), or None. Never raises."""
        try:
            body, signature = token.split('.')
            if not hmac.compare_digest(signature.encode('ascii'), self._sign(body).encode()):
                return None
            claims = json.loads(_unb64(body))
            if claims.get('typ') != kind or claims.get('sub') != user_id:
                return None
            expires, data = claims['exp'], claims['data']
        except Exception:
            return None
        if type(expires) is not int or int(_aware(now).timestamp()) >= expires or not isinstance(data, dict):
            return None
        return data
