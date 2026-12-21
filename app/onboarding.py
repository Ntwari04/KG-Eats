"""Restaurants applying to join (table restaurant_applications, migration 0025).

    (none) or rejected -> pending     the owner applies (again)
    pending            -> approved    an admin approves, choosing the commission; the restaurant is created
    pending            -> rejected    an admin rejects, with a reason

An application gives the restaurant's name, the owner's full name, where it is and the mobile-money number its
payouts go to. No documents: the admin checks the business before approving. The applicant is a customer until
approved; approval makes them a restaurant owner, so they lose the customer screens, as an approved courier does.

The commission is stored on the restaurant in basis points (1500 = 15%). config/onboarding.json sets the
suggestion the admin's form starts from and the most an admin may set.

Every function runs inside the caller's transaction and raises before writing anything.
"""
import json
import os
import uuid
from dataclasses import dataclass, fields
from pathlib import Path

from app import delivery, notifications
from app.audit import record_catalog_event
from app.auth import normalize_phone, text

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'onboarding.json'
ENV_CONFIG_PATH = 'KE_ONBOARDING_CONFIG'
STATUSES = ('pending', 'approved', 'rejected')
NAME_MIN, RESTAURANT_NAME_MAX, OWNER_NAME_MAX = 2, 60, 100
REASON_MAX = 300


class ApplicationStateError(ValueError):
    """The application is not in a state that allows this."""


class ApplicationNotFound(LookupError):
    """No application from this person."""


@dataclass(frozen=True)
class OnboardingConfig:
    default_commission_bps: int
    max_commission_bps: int

    def __post_init__(self):
        top = self.max_commission_bps
        if type(top) is not int or not 0 < top <= 10_000:
            raise ValueError(f'max_commission_bps must be a whole number from 1 to 10000, got {top!r}')
        start = self.default_commission_bps
        if type(start) is not int or not 0 <= start <= top:
            raise ValueError(f'default_commission_bps must be a whole number from 0 to {top}, got {start!r}')


def load_onboarding_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(OnboardingConfig)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError(f'{path}: keys must be exactly {sorted(expected)}')
    return OnboardingConfig(**data)


def parse_percent(raw, cfg):
    """'15' or '12.5' (percent, at most 2 decimals) -> basis points, within 0 and the configured maximum."""
    raw = (raw or '').strip()
    whole, _, part = raw.partition('.')
    if not raw or not whole.isascii() or not whole.isdigit() or len(whole) > 3 or (
            part and not (part.isascii() and part.isdigit() and len(part) <= 2)):
        raise ValueError('Enter the commission as a percentage, for example 15 or 12.5.')
    bps = int(whole) * 100 + int(part.ljust(2, '0') or 0)
    if bps > cfg.max_commission_bps:
        raise ValueError(f'The commission can be at most {percent_text(cfg.max_commission_bps)}.')
    return bps


def percent_text(bps):
    """1500 -> '15%', 1250 -> '12.5%'."""
    return f'{bps / 100:g}%'


def _name(value, label, top):
    if not isinstance(value, str) or any(ord(ch) < 32 for ch in value):
        raise ValueError(f'Enter {label}.')
    value = ' '.join(value.split())
    if not NAME_MIN <= len(value) <= top:
        raise ValueError(f'{label[0].upper()}{label[1:]} must be {NAME_MIN} to {top} characters.')
    return value


def _role(conn, user_id):
    return conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': user_id}).scalar()


def _require_admin(conn, admin_id):
    if _role(conn, admin_id) != 'admin':
        raise PermissionError('Admin only')


def submit_application(conn, user_id, restaurant_name, owner_name, lat, lng, payout_phone, now):
    """Apply (or apply again after a rejection). Returns {'user_id', 'status'}."""
    name = _name(restaurant_name, 'the restaurant name', RESTAURANT_NAME_MAX)
    owner = _name(owner_name, 'your full name', OWNER_NAME_MAX)
    try:
        payout = normalize_phone(payout_phone)
    except ValueError:
        raise ValueError('Enter the mobile-money number as a Rwandan number, for example 0788 123 456.') from None
    lat, lng = delivery.check_point(lat, lng)
    if _role(conn, user_id) != 'customer':
        raise PermissionError('Only a customer account can apply to add a restaurant')
    existing = conn.execute(text('SELECT status FROM restaurant_applications WHERE user_id = :u FOR UPDATE'),
                            {'u': user_id}).scalar()
    if existing in ('pending', 'approved'):
        raise ApplicationStateError(f'You already have an application ({existing}).')
    params = {'u': user_id, 'n': name, 'o': owner, 'a': lat, 'g': lng, 'p': payout, 't': now}
    if existing is None:
        conn.execute(text(
            'INSERT INTO restaurant_applications (user_id, restaurant_name, owner_name, lat, lng, payout_phone, '
            "status, submitted_at) VALUES (:u, :n, :o, :a, :g, :p, 'pending', :t)"), params)
    else:
        conn.execute(text(
            'UPDATE restaurant_applications SET restaurant_name = :n, owner_name = :o, lat = :a, lng = :g, '
            "payout_phone = :p, status = 'pending', submitted_at = :t, decided_at = NULL, decided_by = NULL, "
            'decision_reason = NULL WHERE user_id = :u'), params)
    return {'user_id': user_id, 'status': 'pending'}


_COLUMNS = ('a.user_id, a.restaurant_name, a.owner_name, a.lat, a.lng, a.payout_phone, a.status, a.submitted_at, '
            'a.decided_at, a.decision_reason, a.restaurant_id')


def get_application(conn, user_id):
    """The person's own application, or None."""
    row = conn.execute(text(f'SELECT {_COLUMNS} FROM restaurant_applications a WHERE a.user_id = :u'),
                       {'u': user_id}).mappings().first()
    return None if row is None else dict(row)


def list_applications(conn, admin_id, status=None):
    """The review queue, oldest first, with the applicant's sign-in number. Admin only."""
    _require_admin(conn, admin_id)
    if status is not None and status not in STATUSES:
        raise ValueError(f'Unknown status: {status!r}')
    rows = conn.execute(text(
        f'SELECT {_COLUMNS}, u.phone, r.commission_bps FROM restaurant_applications a '
        'JOIN users u ON u.id = a.user_id LEFT JOIN restaurants r ON r.id = a.restaurant_id '
        'WHERE (CAST(:s AS text) IS NULL OR a.status = :s) ORDER BY a.submitted_at, a.user_id'),
        {'s': status}).mappings().all()
    return [dict(r) for r in rows]


def count_pending(conn):
    return conn.execute(text("SELECT count(*) FROM restaurant_applications WHERE status = 'pending'")).scalar()


def _pending(conn, user_id):
    row = conn.execute(text('SELECT * FROM restaurant_applications WHERE user_id = :u FOR UPDATE'),
                       {'u': user_id}).mappings().first()
    if row is None:
        raise ApplicationNotFound('No such application')
    if row['status'] != 'pending':
        raise ApplicationStateError(f'This application is already {row["status"]}.')
    return row


def approve(conn, admin_id, user_id, commission_bps, cfg, now):
    """Create the restaurant, owned by the applicant, and make them a restaurant owner. Returns the restaurant id."""
    _require_admin(conn, admin_id)
    if type(commission_bps) is not int or not 0 <= commission_bps <= cfg.max_commission_bps:
        raise ValueError(f'The commission can be at most {percent_text(cfg.max_commission_bps)}.')
    row = _pending(conn, user_id)
    if _role(conn, user_id) != 'customer':
        raise ApplicationStateError('This person is no longer a customer, so they cannot become a restaurant owner.')
    restaurant_id = 'r-' + uuid.uuid4().hex[:12]
    conn.execute(text(
        'INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng, payout_phone) '
        'VALUES (:i, :o, :n, :c, :a, :g, :p)'),
        {'i': restaurant_id, 'o': user_id, 'n': row['restaurant_name'], 'c': commission_bps, 'a': row['lat'],
         'g': row['lng'], 'p': row['payout_phone']})
    conn.execute(text("UPDATE users SET role = 'restaurant' WHERE id = :u AND role = 'customer'"), {'u': user_id})
    conn.execute(text(
        "UPDATE restaurant_applications SET status = 'approved', decided_at = :t, decided_by = :a, "
        'restaurant_id = :r WHERE user_id = :u'), {'t': now, 'a': admin_id, 'r': restaurant_id, 'u': user_id})
    record_catalog_event(conn, admin_id, 'restaurant', restaurant_id, 'restaurant_approved', None,
                         f'commission_bps={commission_bps}')
    notifications.restaurant_decided(conn, user_id, True, row['restaurant_name'])
    return restaurant_id


def reject(conn, admin_id, user_id, reason, now):
    _require_admin(conn, admin_id)
    reason = reason.strip() if isinstance(reason, str) else ''
    if not reason:
        raise ValueError('Say why, so the restaurant knows what to fix.')
    if len(reason) > REASON_MAX:
        raise ValueError(f'Keep the reason to {REASON_MAX} characters or fewer.')
    row = _pending(conn, user_id)
    conn.execute(text(
        "UPDATE restaurant_applications SET status = 'rejected', decided_at = :t, decided_by = :a, "
        'decision_reason = :r WHERE user_id = :u'), {'t': now, 'a': admin_id, 'r': reason, 'u': user_id})
    notifications.restaurant_decided(conn, user_id, False, row['restaurant_name'], reason)
