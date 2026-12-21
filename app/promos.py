"""Promo codes: the discount a code gives, whether a customer may use it, and the admin's form.

Money rules (docs/open-decisions.md):
- The platform pays: the discount comes off the food only, never the delivery fee or the tip, and lowers the order
  total and the platform's take by the same amount. The restaurant's share and the courier's pay do not change.
- 'amount' codes take a whole number of RWF off; 'percent' codes take basis points of the food, rounded half up to a
  whole RWF once, at most max_discount_rwf. Neither takes more than the food.
- The ceilings an admin may set come from config/promos.json (or $KE_PROMOS_CONFIG), never from this module.

When a code may be used:
- active, and now within [starts_at, ends_at), and the food is at least min_food_rwf;
- first_order_only: the customer has no paid order yet;
- fewer than max_uses orders hold it, and none of them is this customer's. An order holds its code while it is not
  cancelled and its payment has not failed (a failed or timed-out payment gives the use back). Paying such an order
  again checks the uses again (reclaim).

Every claim locks the code's row, so two customers cannot both take its last use.
"""
import json
import os
import re
import uuid
from dataclasses import dataclass, fields
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.auth import text

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'promos.json'
ENV_CONFIG_PATH = 'KE_PROMOS_CONFIG'
_BPS = 10_000
_CODE = re.compile(r'^[A-Z0-9]{4,20}$')
_LIVE = "o.status <> 'cancelled' AND o.payment_status <> 'failed'"


class PromoError(ValueError):
    """The code cannot be used here; the message says why, in words a customer understands."""


class PromoNotFound(Exception):
    pass


class DuplicateCode(ValueError):
    pass


@dataclass(frozen=True)
class PromosConfig:
    max_percent_bps: int   # the largest percentage an admin may give, in basis points
    max_discount_rwf: int  # the largest fixed amount, and the largest cap on a percentage

    def __post_init__(self):
        for f in fields(self):
            if type(getattr(self, f.name)) is not int:
                raise ValueError(f'{f.name} must be a whole number')
        if not 1 <= self.max_percent_bps <= _BPS:
            raise ValueError('max_percent_bps must be 1 to 10000')
        if self.max_discount_rwf < 1:
            raise ValueError('max_discount_rwf must be at least 1')


def load_promos_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(PromosConfig)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError(f'{path}: expected exactly the keys {sorted(expected)}')
    return PromosConfig(**data)


def normalize_code(raw):
    code = (raw or '').strip().upper()
    if not code.isascii() or not _CODE.match(code):
        raise PromoError('We do not know that promo code. Check it and try again.')
    return code


def discount_for(promo, food_rwf):
    """Whole RWF the code takes off this much food (never more than the food)."""
    if type(food_rwf) is not int or food_rwf < 0:
        raise TypeError('food_rwf must be a whole number of RWF')
    if promo['kind'] == 'amount':
        off = promo['amount_rwf']
    else:
        off = min((food_rwf * promo['percent_bps'] + _BPS // 2) // _BPS, promo['max_discount_rwf'])
    return min(off, food_rwf)


def _uses(conn, promo_id, customer_id=None, exclude_order=None):
    sql = f'SELECT COUNT(*) FROM orders o WHERE o.promo_code_id = :p AND {_LIVE}'
    params = {'p': promo_id}
    if customer_id is not None:
        sql += ' AND o.customer_id = :c'
        params['c'] = customer_id
    if exclude_order is not None:
        sql += ' AND o.id <> :x'
        params['x'] = exclude_order
    return conn.execute(text(sql), params).scalar()


def _check_uses(conn, promo, customer_id, exclude_order=None):
    if _uses(conn, promo['id'], customer_id, exclude_order):
        raise PromoError('You have already used this promo code.')
    if _uses(conn, promo['id'], exclude_order=exclude_order) >= promo['max_uses']:
        raise PromoError('This promo code has been used up.')


def _check(conn, promo, customer_id, food_rwf, now):
    if promo is None:
        raise PromoError('We do not know that promo code. Check it and try again.')
    if not promo['active']:
        raise PromoError('This promo code is no longer available.')
    if now < promo['starts_at']:
        raise PromoError('This promo code is not valid yet.')
    if now >= promo['ends_at']:
        raise PromoError('This promo code has expired.')
    if food_rwf < promo['min_food_rwf']:
        raise PromoError(f'This promo code needs at least {promo["min_food_rwf"]:,} RWF of food.')
    if promo['first_order_only'] and conn.execute(text(
            "SELECT 1 FROM orders WHERE customer_id = :c AND payment_status = 'paid' LIMIT 1"),
            {'c': customer_id}).first():
        raise PromoError('This promo code is only for your first order.')
    _check_uses(conn, promo, customer_id)
    return {'promo_id': promo['id'], 'code': promo['code'], 'discount_rwf': discount_for(promo, food_rwf)}


def _find(conn, code, lock):
    return conn.execute(text('SELECT * FROM promo_codes WHERE code = :c' + (' FOR UPDATE' if lock else '')),
                        {'c': code}).mappings().first()


def preview(conn, raw_code, customer_id, food_rwf, now):
    """{'promo_id', 'code', 'discount_rwf'} if the customer may use the code on this much food, else PromoError."""
    code = normalize_code(raw_code)
    return _check(conn, _find(conn, code, lock=False), customer_id, food_rwf, now)


def claim(conn, raw_code, customer_id, food_rwf, now):
    """Like preview, but locks the code until the caller's transaction ends: call it while placing the order."""
    code = normalize_code(raw_code)
    return _check(conn, _find(conn, code, lock=True), customer_id, food_rwf, now)


def reclaim(conn, order_id):
    """Before paying an order again after its payment failed: its code's use was given back, so take it again if
    the code still has one for this customer. Dates and the minimum were met when the order was placed."""
    order = conn.execute(text('SELECT customer_id, promo_code_id FROM orders WHERE id = :o'),
                         {'o': order_id}).mappings().first()
    if order is None or order['promo_code_id'] is None:
        return
    promo = conn.execute(text('SELECT * FROM promo_codes WHERE id = :p FOR UPDATE'),
                         {'p': order['promo_code_id']}).mappings().one()
    try:
        _check_uses(conn, promo, order['customer_id'], exclude_order=order_id)
    except PromoError:
        raise PromoError('The promo code on this order can no longer be used. Place the order again without it.')


# --- the admin's side ---------------------------------------------------------------------------------------------
def _whole(raw, label, minimum, maximum=None, blank=None):
    raw = (raw or '').strip().replace(',', '')
    if not raw and blank is not None:
        return blank
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 9:
        raise ValueError(f'{label} must be a whole number.')
    value = int(raw)
    if value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f'{label} must be {minimum:,} to {maximum:,}.' if maximum is not None
                         else f'{label} must be at least {minimum:,}.')
    return value


def _percent_bps(raw, cfg):
    raw = (raw or '').strip()
    if not re.fullmatch(r'\d{1,3}(\.\d{1,2})?', raw):
        raise ValueError('The percentage must be a number like 20 or 12.5.')
    whole, _, part = raw.partition('.')
    bps = int(whole) * 100 + int((part + '00')[:2])
    if not 1 <= bps <= cfg.max_percent_bps:
        raise ValueError(f'The percentage must be more than 0 and at most {cfg.max_percent_bps / 100:g}%.')
    return bps


def _day(raw, label):
    try:
        return date.fromisoformat((raw or '').strip())
    except ValueError:
        raise ValueError(f'{label} must be a date.')


def parse_form(form, cfg, utc_offset_minutes):
    """The admin's form as a promo code's fields, or ValueError saying what is wrong. Dates are local days: the code
    starts at the beginning of the first and ends at the end of the last."""
    code = (form.get('code') or '').strip().upper()
    if not code.isascii() or not _CODE.match(code):
        raise ValueError('The code must be 4 to 20 letters or digits, with no spaces.')
    kind = form.get('kind')
    if kind not in ('amount', 'percent'):
        raise ValueError('Choose a fixed amount or a percentage.')
    amount = percent = cap = None
    if kind == 'amount':
        amount = _whole(form.get('amount'), 'The amount off', 1, cfg.max_discount_rwf)
    else:
        percent = _percent_bps(form.get('percent'), cfg)
        cap = _whole(form.get('max_discount'), 'The most a percentage takes off', 1, cfg.max_discount_rwf)
    min_food = _whole(form.get('min_food'), 'The minimum food amount', 0, 10_000_000, blank=0)
    first, last = _day(form.get('starts'), 'The first day'), _day(form.get('ends'), 'The last day')
    if last < first:
        raise ValueError('The last day must be on or after the first day.')
    offset = timedelta(minutes=utc_offset_minutes)
    starts = datetime(first.year, first.month, first.day, tzinfo=timezone.utc) - offset
    ends = datetime(last.year, last.month, last.day, tzinfo=timezone.utc) + timedelta(days=1) - offset
    max_uses = _whole(form.get('max_uses'), 'The number of uses', 1, 1_000_000)
    return {'code': code, 'kind': kind, 'amount_rwf': amount, 'percent_bps': percent, 'max_discount_rwf': cap,
            'min_food_rwf': min_food, 'starts_at': starts, 'ends_at': ends, 'max_uses': max_uses,
            'first_order_only': bool(form.get('first_order'))}


def _require_admin(conn, admin_id):
    if conn.execute(text('SELECT role FROM users WHERE id = :u'), {'u': admin_id}).scalar() != 'admin':
        raise PermissionError('Admins only')


def create(conn, admin_id, fields_):
    _require_admin(conn, admin_id)
    if conn.execute(text('SELECT 1 FROM promo_codes WHERE code = :c'), {'c': fields_['code']}).first():
        raise DuplicateCode(f'The code {fields_["code"]} already exists.')
    promo_id = str(uuid.uuid4())
    conn.execute(text(
        'INSERT INTO promo_codes (id, code, kind, amount_rwf, percent_bps, max_discount_rwf, min_food_rwf, '
        'starts_at, ends_at, max_uses, first_order_only, created_by) VALUES (:id, :code, :kind, :amount_rwf, '
        ':percent_bps, :max_discount_rwf, :min_food_rwf, :starts_at, :ends_at, :max_uses, :first_order_only, :by)'),
        {**fields_, 'id': promo_id, 'by': admin_id})
    return promo_id


def set_active(conn, admin_id, promo_id, active):
    _require_admin(conn, admin_id)
    if conn.execute(text('UPDATE promo_codes SET active = :a WHERE id = :p'),
                    {'a': active, 'p': promo_id}).rowcount != 1:
        raise PromoNotFound(promo_id)


def listed(conn, admin_id, now):
    """Every code, newest first, with how many orders hold it and its state:
    'on', 'scheduled', 'expired', 'used_up' or 'off'."""
    _require_admin(conn, admin_id)
    rows = [dict(r) for r in conn.execute(text(
        f'SELECT p.*, (SELECT COUNT(*) FROM orders o WHERE o.promo_code_id = p.id AND {_LIVE}) AS uses, '
        f'(SELECT COALESCE(SUM(o.discount_rwf), 0) FROM orders o WHERE o.promo_code_id = p.id '
        f"AND o.payment_status = 'paid') AS given_rwf "
        'FROM promo_codes p ORDER BY p.created_at DESC, p.code')).mappings()]
    for row in rows:
        if not row['active']:
            row['state'] = 'off'
        elif now >= row['ends_at']:
            row['state'] = 'expired'
        elif row['uses'] >= row['max_uses']:
            row['state'] = 'used_up'
        elif now < row['starts_at']:
            row['state'] = 'scheduled'
        else:
            row['state'] = 'on'
    return rows
