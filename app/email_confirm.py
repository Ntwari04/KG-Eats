"""Proving an email address: a code is sent to it and typed back.

One code per person, five minutes and five tries (config/auth.json), at most five codes an hour. An address can be
confirmed on one account only.
"""
import hmac
from datetime import timedelta

from sqlalchemy.exc import IntegrityError

from app import i18n, mail
from app.auth import generate_code, text

SUBJECT = 'Confirm your email for Kigali Eats'
BODY = 'Your Kigali Eats code is {code}. It confirms this email address. Do not share it with anyone.'


class ConfirmError(Exception):
    """Refused; the message can be shown to the person."""


def _hash(auth, user_id, email, code):
    return auth._hash(f'email:{user_id}:{email}', code)


def request(conn, auth, sender, user_id, now, subject=SUBJECT, body=BODY):
    """Send a code to the account's email address. A failed send rolls back, keeping no code."""
    email = conn.execute(text('SELECT email FROM users WHERE id = :i FOR UPDATE'), {'i': user_id}).scalar()
    if not email:
        raise ConfirmError('Add an email address first.')
    row = conn.execute(text('SELECT window_start, sends FROM email_codes WHERE user_id = :u'), {'u': user_id}).first()
    start, sends = (row[0], row[1]) if row and row[0] > now - timedelta(hours=1) else (now, 0)
    if sends >= auth.cfg.max_code_requests_per_hour:
        raise ConfirmError('Too many codes requested. Try again later.')
    code = generate_code(auth.cfg.code_length)
    conn.execute(text(
        'INSERT INTO email_codes (user_id, email, code_hash, expires_at, attempts, window_start, sends) '
        'VALUES (:u, :e, :h, :x, 0, :s, :n) ON CONFLICT (user_id) DO UPDATE SET email = :e, code_hash = :h, '
        'expires_at = :x, attempts = 0, window_start = :s, sends = :n'),
        {'u': user_id, 'e': email, 'h': _hash(auth, user_id, email, code),
         'x': now + timedelta(seconds=auth.cfg.code_ttl_seconds), 's': start, 'n': sends + 1})
    sender.send(email, subject, body.format(code=code))


def confirm(conn, auth, user_id, code, now):
    """True when the code is right and the address is now confirmed. A wrong code is counted, so the caller must
    commit on False. Raises ConfirmError when another account holds the address."""
    row = conn.execute(text(
        'SELECT c.email, c.code_hash, c.expires_at, c.attempts, u.email AS current FROM email_codes c '
        'JOIN users u ON u.id = c.user_id WHERE c.user_id = :u FOR UPDATE'), {'u': user_id}).mappings().first()
    if row is None or row['email'] != row['current'] or now >= row['expires_at'] \
            or row['attempts'] >= auth.cfg.max_attempts or not code:
        return False
    if not hmac.compare_digest(row['code_hash'], _hash(auth, user_id, row['email'], code)):
        conn.execute(text('UPDATE email_codes SET attempts = attempts + 1 WHERE user_id = :u'), {'u': user_id})
        return False
    try:
        with conn.begin_nested():
            conn.execute(text('UPDATE users SET email_verified_at = :n WHERE id = :i'), {'n': now, 'i': user_id})
    except IntegrityError:
        raise ConfirmError('That email address is already confirmed on another account.') from None
    conn.execute(text('UPDATE email_codes SET expires_at = :n WHERE user_id = :u'), {'n': now, 'u': user_id})
    return True


def copy_address(conn, phone):
    """(address, language) that gets a copy of this number's sign-in code, else None. The same people sign_in_phone
    lets in by email: customers who confirmed the address, never staff, restaurants or couriers."""
    return conn.execute(text(
        "SELECT email, language FROM users u WHERE phone = :p AND email IS NOT NULL AND email_verified_at IS NOT NULL "
        "AND role = 'customer' AND NOT EXISTS (SELECT 1 FROM couriers c WHERE c.user_id = u.id)"), {'p': phone}).first()


def send_code(sender, address, language, code):
    """Email a sign-in code. Run after the answer has gone: a mail failure is already logged and changes nothing."""
    tr = i18n.phrases(i18n.normalize(language))
    try:
        sender.send(address, tr('Your Kigali Eats sign-in code'),
                    tr('Your sign-in code is {code}. Do not share it with anyone.', code=code))
    except mail.MailError:
        pass


def sign_in_phone(conn, email):
    """The phone number of the customer who confirmed this address, else None. Staff, restaurant and courier
    accounts are never signed in by email: their access stays with their phone."""
    return conn.execute(text(
        "SELECT phone FROM users u WHERE lower(email) = lower(:e) AND email_verified_at IS NOT NULL "
        "AND role = 'customer' AND phone IS NOT NULL "
        'AND NOT EXISTS (SELECT 1 FROM couriers c WHERE c.user_id = u.id)'), {'e': email}).scalar()
