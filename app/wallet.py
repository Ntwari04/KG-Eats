"""The customer wallet: a ledger of whole-RWF changes, a PIN, top-ups from mobile money, and refunds.

Rules (CLAUDE.md): money is whole RWF integers, every limit comes from config/wallet.json, the server decides every
number. Every change of a balance is exactly one row in wallet_entries, written in the same transaction as the change.
A row is unique per (person, kind, reference), so a top-up or an order is never booked twice, and the table cannot be
edited afterwards (a database trigger). The balance cannot go below zero: the wallet row is locked while it changes, so
racing requests are served one at a time.

Lock order, everywhere: an order first, then its payment, then the wallet. A top-up request locks its own wallet only.

The PIN is never stored. It is hashed with scrypt, a random salt and the server's secret (so a copy of the database is
not enough to guess PINs). Five wrong tries lock it for a while, and a wrong try is counted even though the page
reports it: these functions return 'wrong' / 'locked' instead of raising, so the count is committed.

Every function runs in the caller's transaction and raises before writing.
"""
import hashlib
import hmac
import json
import os
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from app.auth import normalize_phone, text

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'wallet.json'
ENV_CONFIG_PATH = 'KE_WALLET_CONFIG'
CREDIT_KINDS = ('top_up', 'order_refund')
METHODS = ('mtn_momo', 'airtel_money')
MAX_RWF = 2_000_000_000  # the database column is a 32-bit integer
OUTCOMES = ('succeeded', 'failed', 'timed_out')


class WalletError(Exception):
    """The wallet cannot do this."""


class InsufficientFunds(WalletError):
    """The balance is lower than the amount."""


def _whole(value, name, low=1, high=MAX_RWF):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name} must be a whole number between {low} and {high}, got {value!r}')


@dataclass(frozen=True)
class WalletConfig:
    min_top_up_rwf: int
    max_top_up_rwf: int
    max_balance_rwf: int
    pin_length: int
    pin_max_attempts: int
    pin_lockout_seconds: int
    enabled: bool = True  # config/wallet.json ships it False: the wallet is "coming soon" and orders are paid at checkout

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError(f'enabled must be true or false, got {self.enabled!r}')
        _whole(self.min_top_up_rwf, 'min_top_up_rwf')
        _whole(self.max_top_up_rwf, 'max_top_up_rwf')
        _whole(self.max_balance_rwf, 'max_balance_rwf')
        _whole(self.pin_length, 'pin_length', 4, 8)
        _whole(self.pin_max_attempts, 'pin_max_attempts', 1, 100)
        _whole(self.pin_lockout_seconds, 'pin_lockout_seconds', 1, 7 * 24 * 3600)
        if self.min_top_up_rwf > self.max_top_up_rwf:
            raise ValueError('min_top_up_rwf must not be above max_top_up_rwf')
        if self.max_top_up_rwf > self.max_balance_rwf:
            raise ValueError('max_balance_rwf must be at least max_top_up_rwf')


def load_wallet_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    names = set(WalletConfig.__dataclass_fields__)
    if not isinstance(data, dict) or set(data) != names:
        raise ValueError(f'{path}: keys must be exactly {sorted(names)}')
    return WalletConfig(**data)


# --- the PIN ----------------------------------------------------------------------------------------------------

def _digest(secret, pin, salt):
    slow = hashlib.scrypt(pin.encode('utf-8'), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return hmac.new(secret, slow, hashlib.sha256).digest()  # the server's secret is part of the hash


def hash_pin(secret, pin):
    salt = secrets.token_bytes(16)
    return f'scrypt${salt.hex()}${_digest(secret, pin, salt).hex()}'


def pin_matches(secret, pin, stored):
    try:
        kind, salt_hex, tag_hex = stored.split('$')
        salt, tag = bytes.fromhex(salt_hex), bytes.fromhex(tag_hex)
        if kind != 'scrypt' or not salt or not tag or not isinstance(pin, str):
            return False
        return hmac.compare_digest(_digest(secret, pin, salt), tag)
    except (AttributeError, ValueError):  # not text, wrong shape, not hex
        return False


def check_pin_format(pin, cfg):
    """Return the PIN, or raise ValueError with a message that never repeats what was typed."""
    if not isinstance(pin, str) or len(pin) != cfg.pin_length or not (pin.isascii() and pin.isdigit()):
        raise ValueError(f'The PIN must be {cfg.pin_length} digits.')
    steps = {(int(b) - int(a)) % 10 for a, b in zip(pin, pin[1:])}
    if steps <= {0} or steps == {1} or steps == {9}:  # 0000, 1234, 4321 (counting round the corner too)
        raise ValueError('That PIN is too easy to guess. Avoid repeats and runs like 1234.')
    return pin


def _account(conn, user_id, lock=True):
    return conn.execute(text(
        'SELECT balance_rwf, pin_hash, pin_failed, pin_locked_until FROM wallet_accounts WHERE user_id = :u'
        + (' FOR UPDATE' if lock else '')), {'u': user_id}).mappings().first()


def has_pin(conn, user_id):
    row = _account(conn, user_id, lock=False)
    return bool(row and row['pin_hash'])


def _ensure(conn, user_id):
    conn.execute(text('INSERT INTO wallet_accounts (user_id) VALUES (:u) ON CONFLICT DO NOTHING'), {'u': user_id})


def set_pin(conn, user_id, pin, secret, cfg, now):
    """Set or replace the PIN with no questions asked: the caller must already have proved who this is
    (the first PIN, or a fresh SMS code for a reset). Clears any lock."""
    check_pin_format(pin, cfg)
    _ensure(conn, user_id)
    conn.execute(text('UPDATE wallet_accounts SET pin_hash = :h, pin_failed = 0, pin_locked_until = NULL, '
                      'updated_at = :t WHERE user_id = :u'), {'h': hash_pin(secret, pin), 't': now, 'u': user_id})


def check_pin(conn, user_id, pin, secret, cfg, now):
    """'ok', 'wrong', 'locked' or 'unset'. A wrong PIN is counted; the last allowed one locks the wallet."""
    row = _account(conn, user_id)
    if row is None or not row['pin_hash']:
        return 'unset'
    failed, until = row['pin_failed'], row['pin_locked_until']
    if until is not None:
        if now < until:
            return 'locked'
        failed, until = 0, None  # the lock has run out: a fresh set of tries
    if pin_matches(secret, pin, row['pin_hash']):
        conn.execute(text('UPDATE wallet_accounts SET pin_failed = 0, pin_locked_until = NULL WHERE user_id = :u'),
                     {'u': user_id})
        return 'ok'
    failed += 1
    until = now + timedelta(seconds=cfg.pin_lockout_seconds) if failed >= cfg.pin_max_attempts else None
    conn.execute(text('UPDATE wallet_accounts SET pin_failed = :f, pin_locked_until = :l WHERE user_id = :u'),
                 {'f': failed, 'l': until, 'u': user_id})
    return 'locked' if until else 'wrong'


def change_pin(conn, user_id, old_pin, new_pin, secret, cfg, now):
    """Replace the PIN, needing the old one. 'ok', 'wrong', 'locked' or 'unset'; a weak new PIN raises ValueError."""
    check_pin_format(new_pin, cfg)
    result = check_pin(conn, user_id, old_pin, secret, cfg, now)
    if result == 'ok':
        set_pin(conn, user_id, new_pin, secret, cfg, now)
    return result


# --- the ledger -------------------------------------------------------------------------------------------------

def balance(conn, user_id):
    row = _account(conn, user_id, lock=False)
    return row['balance_rwf'] if row else 0


def history(conn, user_id, limit=50):
    rows = conn.execute(text(
        'SELECT id, kind, amount_rwf, balance_after_rwf, ref, created_at FROM wallet_entries WHERE user_id = :u '
        'ORDER BY created_at DESC, balance_after_rwf DESC LIMIT :n'), {'u': user_id, 'n': limit}).mappings().all()
    return [dict(r) for r in rows]


def _book(conn, user_id, kind, signed, ref, balance_after):
    done = conn.execute(text(
        'INSERT INTO wallet_entries (id, user_id, kind, amount_rwf, balance_after_rwf, ref, created_at) '
        'VALUES (:id, :u, :k, :a, :b, :r, clock_timestamp()) ON CONFLICT ON CONSTRAINT uq_wallet_entries_once '
        'DO NOTHING RETURNING id'),
        {'id': str(uuid.uuid4()), 'u': user_id, 'k': kind, 'a': signed, 'b': balance_after, 'r': ref}).first()
    return done is not None


def _change(conn, user_id, kind, amount, ref, sign):
    _whole(amount, 'amount')
    if not isinstance(ref, str) or not ref:
        raise ValueError('A reference is required')
    if sign > 0:
        if kind not in CREDIT_KINDS:
            raise ValueError(f'A credit must be one of {CREDIT_KINDS}')
        _ensure(conn, user_id)
    elif kind != 'order_payment':
        raise ValueError("A debit must be 'order_payment'")
    row = _account(conn, user_id)  # locks the wallet: the next request waits for this one
    if row is None:
        raise InsufficientFunds('The wallet is empty')
    already = conn.execute(text('SELECT 1 FROM wallet_entries WHERE user_id = :u AND kind = :k AND ref = :r'),
                           {'u': user_id, 'k': kind, 'r': ref}).first()
    if already:
        return False
    new = row['balance_rwf'] + sign * amount
    if new < 0:
        raise InsufficientFunds('Not enough money in the wallet')
    if new > MAX_RWF:
        raise ValueError('The balance would be too large')
    _book(conn, user_id, kind, sign * amount, ref, new)
    conn.execute(text('UPDATE wallet_accounts SET balance_rwf = :b, updated_at = clock_timestamp() '
                      'WHERE user_id = :u'), {'b': new, 'u': user_id})
    return True


def credit(conn, user_id, kind, amount, ref):
    """Add money. Returns False, changing nothing, when this (kind, ref) was already booked."""
    return _change(conn, user_id, kind, amount, ref, 1)


def debit(conn, user_id, kind, amount, ref):
    """Take money. Raises InsufficientFunds (nothing written) when the balance is too low;
    returns False, changing nothing, when this (kind, ref) was already booked."""
    return _change(conn, user_id, kind, amount, ref, -1)


def refund_wallet_order(conn, order_id, now=None):
    """Give back what a cancelled order cost when it was paid from the wallet. Once only. Returns whether it did.
    An order paid some other way is left alone: its refund is still done by hand."""
    paid = conn.execute(text(
        "SELECT p.id, p.amount_rwf, o.customer_id FROM payments p JOIN orders o ON o.id = p.order_id "
        "WHERE p.order_id = :o AND p.provider = 'wallet' AND p.status = 'succeeded' "
        "AND o.payment_status IN ('paid','refund_pending')"), {'o': order_id}).mappings().first()
    if paid is None:
        return False
    if not credit(conn, paid['customer_id'], 'order_refund', paid['amount_rwf'], order_id):
        return False
    conn.execute(text("UPDATE orders SET payment_status = 'refunded' WHERE id = :o"), {'o': order_id})
    from app.audit import record_payment_event
    record_payment_event(conn, paid['id'], 'refunded_to_wallet',
                         now or conn.execute(text('SELECT clock_timestamp()')).scalar())
    return True


# --- top-ups ----------------------------------------------------------------------------------------------------

_TOP_UP_COLUMNS = 'id, user_id, amount_rwf, method, payer_phone, status, provider_ref, idempotency_key, created_at'


def _top_up(row):
    return dict(row) if row else None


def get_top_up(conn, user_id, top_up_id):
    """A top-up, only to the person who asked for it."""
    return _top_up(conn.execute(text(f'SELECT {_TOP_UP_COLUMNS} FROM wallet_top_ups WHERE id = :i AND user_id = :u'),
                                {'i': top_up_id, 'u': user_id}).mappings().first())


def start_top_up(conn, provider, user_id, amount, method, payer_phone, key, cfg, now):
    """Ask the provider to collect `amount` from the payer's mobile money. Adds nothing yet: money arrives when the
    provider reports success (apply_top_up_outcome). The same key again returns the same top-up and charges once."""
    _whole(amount, 'amount', cfg.min_top_up_rwf, cfg.max_top_up_rwf)
    if method not in METHODS:
        raise ValueError('Choose MTN MoMo or Airtel Money. Cards are not available yet.')
    payer = normalize_phone(payer_phone)
    if not isinstance(key, str) or not 0 < len(key) <= 100:
        raise ValueError('A request key is required')
    _ensure(conn, user_id)
    held = _account(conn, user_id)  # one top-up request at a time per person
    same = conn.execute(text(f'SELECT {_TOP_UP_COLUMNS} FROM wallet_top_ups WHERE user_id = :u '
                             'AND idempotency_key = :k'), {'u': user_id, 'k': key}).mappings().first()
    if same:
        if (same['amount_rwf'], same['method'], same['payer_phone']) != (amount, method, payer):
            raise ValueError('This request key was already used for a different top-up')
        return dict(same)
    waiting = conn.execute(text("SELECT COALESCE(SUM(amount_rwf), 0) FROM wallet_top_ups WHERE user_id = :u "
                                "AND status = 'pending'"), {'u': user_id}).scalar()
    if held['balance_rwf'] + waiting + amount > cfg.max_balance_rwf:
        raise ValueError('That would take the wallet over its limit.')
    top_up_id = str(uuid.uuid4())
    provider_ref = provider.charge(payer, amount, top_up_id)
    conn.execute(text(
        'INSERT INTO wallet_top_ups (id, user_id, amount_rwf, method, payer_phone, status, provider_ref, '
        "idempotency_key, created_at, updated_at) VALUES (:i, :u, :a, :m, :p, 'pending', :r, :k, :t, :t)"),
        {'i': top_up_id, 'u': user_id, 'a': amount, 'm': method, 'p': payer, 'r': provider_ref, 'k': key, 't': now})
    return get_top_up(conn, user_id, top_up_id)


def apply_top_up_outcome(conn, top_up_id, result, now):
    """Record what the provider reported. Money is added once, only for a success. Returns
    {'status', 'applied'}. A success that arrives after a timeout is real money and is accepted; any other change
    after a final answer is ignored."""
    if result not in OUTCOMES:
        raise ValueError(f'Outcome must be one of {OUTCOMES}')
    row = conn.execute(text('SELECT user_id, amount_rwf, status FROM wallet_top_ups WHERE id = :i FOR UPDATE'),
                       {'i': top_up_id}).mappings().first()
    if row is None:
        raise WalletError('No such top-up')
    current = row['status']
    reopening = current == 'timed_out' and result == 'succeeded'
    if current == result or (current != 'pending' and not reopening):
        return {'status': current, 'applied': False}
    conn.execute(text('UPDATE wallet_top_ups SET status = :s, updated_at = :t WHERE id = :i'),
                 {'s': result, 't': now, 'i': top_up_id})
    if result == 'succeeded':
        credit(conn, row['user_id'], 'top_up', row['amount_rwf'], top_up_id)
    return {'status': result, 'applied': True}


def stale_top_up_ids(conn, now, seconds):
    """Ids of top-ups still pending after `seconds`, oldest first."""
    return conn.execute(text("SELECT id FROM wallet_top_ups WHERE status = 'pending' AND created_at <= :c "
                             'ORDER BY created_at, id'), {'c': now - timedelta(seconds=seconds)}).scalars().all()


def expire_stale_top_ups(conn, now, seconds):
    """Time out top-ups still pending after `seconds`. Returns their ids, oldest first."""
    return [i for i in stale_top_up_ids(conn, now, seconds) if apply_top_up_outcome(conn, i, 'timed_out', now)['applied']]
