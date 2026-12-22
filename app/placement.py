"""Place an order on Postgres and snapshot its price.

Ported from backend_lab/service.create_order. Same validation, idempotency and
item snapshots, plus distance, tip and the money figures from pricing.py.

Every figure is calculated here, on the server, and copied onto the order row:
delivery fee, courier pay, commission, platform take. Nothing is recalculated
when the order is read, so later changes to config, commission or menu prices
never alter an existing order.

place_order runs inside the caller's transaction. The caller supplies a trusted
customer_id (from authentication) and a distance_m worked out by the server;
neither is ever a client-chosen price.
"""
import hashlib
import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from app import promos
from app.audit import record_order_event
from app.delivery import check_point
from app.service_hours import OrderingClosed
from app.pricing import order_split

CUSTOMER_ROLE = 'customer'


class ItemUnavailable(ValueError):
    """A dish is sold out, does not exist, or belongs to another restaurant."""


class BelowMinimumOrder(ValueError):
    """The food total is under the minimum order."""


class PriceChanged(ValueError):
    """The order now costs something other than the total the customer was shown."""

    def __init__(self, total_rwf, quoted_rwf):
        seen = f' (you saw {quoted_rwf:,} RWF)' if quoted_rwf >= 0 else ''
        super().__init__(f'The price changed while you were checking out: it is now {total_rwf:,} RWF{seen}. '
                         'Nothing was ordered or charged. Check the total and place the order again.')


def normalize_items(items):
    """Check the cart and return it sorted. Only item_id and quantity are accepted."""
    if not isinstance(items, list) or not 1 <= len(items) <= 30:
        raise ValueError('Choose 1 to 30 distinct items')
    normalized, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {'item_id', 'quantity'}:
            raise ValueError('Expected only item_id and quantity')
        item_id, qty = item['item_id'], item['quantity']
        if not isinstance(item_id, str) or type(qty) is not int or not 1 <= qty <= 20:
            raise ValueError('Invalid item or quantity')
        if item_id in seen:
            raise ValueError('Duplicate item; combine quantities')
        seen.add(item_id)
        normalized.append({'item_id': item_id, 'quantity': qty})
    normalized.sort(key=lambda x: x['item_id'])
    return normalized


def check_tip(tip_rwf, max_tip_rwf=None):
    """A tip is whole RWF, 0 or more, and at most max_tip_rwf (from config/delivery.json) when one is given."""
    if type(tip_rwf) is not int or tip_rwf < 0:
        raise ValueError('Tip must be a whole number of RWF, 0 or more')
    if max_tip_rwf is not None and tip_rwf > max_tip_rwf:
        raise ValueError(f'The tip can be at most {max_tip_rwf} RWF')


def _validate(address, key, items, tip_rwf, distance_m, max_tip_rwf=None):
    if not isinstance(address, str) or not 5 <= len(address.strip()) <= 300:
        raise ValueError('Address must be 5 to 300 characters')
    if not isinstance(key, str) or not 8 <= len(key) <= 100:
        raise ValueError('Idempotency key must be 8 to 100 characters')
    check_tip(tip_rwf, max_tip_rwf)
    if type(distance_m) is not int or distance_m < 0:
        raise ValueError('Distance must be whole metres, 0 or more')
    return normalize_items(items)


def price_items(conn, restaurant_id, normalized):
    """Look the dishes up and return (lines, food_total). Prices come from the menu, never the client.

    Raises ItemUnavailable for a sold-out, unknown or other restaurant's dish."""
    lines, subtotal = [], 0
    for item in normalized:
        row = conn.execute(text('SELECT id, restaurant_id, name, price_rwf, available '
                                'FROM menu_items WHERE id = :id'),
                           {'id': item['item_id']}).mappings().first()
        if row is None or row['restaurant_id'] != restaurant_id or not row['available']:
            raise ItemUnavailable('Item unavailable for this restaurant')
        subtotal += row['price_rwf'] * item['quantity']
        lines.append((row['id'], row['name'], row['price_rwf'], item['quantity']))
    return lines, subtotal


def check_minimum(food_rwf, min_order_rwf):
    if food_rwf < min_order_rwf:
        raise BelowMinimumOrder(f'The minimum order is {min_order_rwf} RWF of food')


def place_order(conn, customer_id, restaurant_id, items, address, distance_m, tip_rwf, key, cfg,
                dropoff=None, min_order_rwf=0, max_tip_rwf=None, distance_method='straight', promo_code=None, now=None,
                closed=None, quoted_total_rwf=None):
    """items = [{'item_id': 'm1', 'quantity': 2}]. Returns the order row as a dict.

    quoted_total_rwf, when given, is the total the customer was shown: a new order that now prices differently is
    refused (PriceChanged). It is only compared, never used as a price, and is not part of the request hash, so a retry
    of an order placed before still returns that order.

    closed, when given, is why new orders are not taken now (app/service_hours.py): a new order is refused with it
    (OrderingClosed), while a retry of an order placed before still returns that order.

    promo_code, when given, must be usable by this customer on this food (app/promos.py, else promos.PromoError);
    its discount comes off the total and the platform's take, and the code is part of the request hash.

    distance_method says how distance_m was measured ('road' or 'straight', see app/quoting.py) and is kept on the
    order, so finance can tell which orders were priced by the straight line while road routing was down.

    dropoff is the customer's (lat, lng) pin; it is validated, stored and part of the
    request hash, so retrying with a moved pin is refused."""
    role = conn.execute(text('SELECT role FROM users WHERE id = :id'), {'id': customer_id}).scalar()
    if role != CUSTOMER_ROLE:
        raise PermissionError('Role not permitted')
    normalized = _validate(address, key, items, tip_rwf, distance_m, max_tip_rwf)
    address = address.strip()
    pin = check_point(*dropoff) if dropoff is not None else (None, None)
    code = promos.normalize_code(promo_code) if promo_code else None
    request_hash = hashlib.sha256(json.dumps(
        [restaurant_id, normalized, address, tip_rwf] + ([list(pin)] if dropoff is not None else [])
        + ([['promo', code]] if code else []),
        sort_keys=True).encode()).hexdigest()

    # Serialise retries of the same request: a second transaction with the same
    # key waits here, then finds the first one's order.
    conn.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))'),
                 {'k': f'order:{customer_id}:{key}'})
    existing = conn.execute(text(
        'SELECT * FROM orders WHERE customer_id = :c AND idempotency_key = :k'),
        {'c': customer_id, 'k': key}).mappings().first()
    if existing:
        if existing['request_hash'] != request_hash:
            raise ValueError('Idempotency key reused for different order')
        return dict(existing)
    if closed:
        raise OrderingClosed(closed)

    restaurant = conn.execute(text('SELECT id, commission_bps FROM restaurants WHERE id = :id'),
                              {'id': restaurant_id}).mappings().first()
    if restaurant is None:
        raise ValueError('Unknown restaurant')

    if distance_method not in ('road', 'straight'):
        raise ValueError('distance_method must be road or straight')
    lines, subtotal = price_items(conn, restaurant_id, normalized)
    check_minimum(subtotal, min_order_rwf)

    split = order_split(subtotal, distance_m, tip_rwf, restaurant['commission_bps'], cfg)
    promo = promos.claim(conn, code, customer_id, subtotal, now or datetime.now(timezone.utc)) if code else None
    discount = promo['discount_rwf'] if promo else 0
    if quoted_total_rwf is not None and quoted_total_rwf != split.total_rwf - discount:
        raise PriceChanged(split.total_rwf - discount, quoted_total_rwf)  # rolls back with the promo claim
    order_id = str(uuid.uuid4())
    conn.execute(text(
        'INSERT INTO orders (id, customer_id, restaurant_id, address, subtotal_rwf, delivery_rwf, '
        'commission_rwf, total_rwf, status, idempotency_key, request_hash, '
        'tip_rwf, courier_pay_rwf, platform_take_rwf, distance_m, dropoff_lat, dropoff_lng, distance_method, '
        'discount_rwf, promo_code_id) VALUES '
        "(:id, :customer, :restaurant, :address, :subtotal, :delivery, :commission, :total, 'placed', "
        ':key, :hash, :tip, :pay, :take, :distance, :dlat, :dlng, :method, :discount, :promo)'),
        {'id': order_id, 'customer': customer_id, 'restaurant': restaurant_id, 'address': address,
         'subtotal': split.food_rwf, 'delivery': split.delivery_fee_rwf,
         'commission': split.commission_rwf, 'total': split.total_rwf - discount, 'key': key,
         'hash': request_hash, 'tip': split.tip_rwf, 'pay': split.courier_pay_rwf,
         'take': split.platform_take_rwf - discount, 'distance': distance_m, 'dlat': pin[0], 'dlng': pin[1],
         'method': distance_method, 'discount': discount, 'promo': promo['promo_id'] if promo else None})
    for item_id, name, price, qty in lines:
        conn.execute(text('INSERT INTO order_items (order_id, item_id, name_snapshot, '
                          'unit_price_rwf, quantity) VALUES (:o, :i, :n, :p, :q)'),
                     {'o': order_id, 'i': item_id, 'n': name, 'p': price, 'q': qty})
    record_order_event(conn, order_id, customer_id, 'placed')
    return dict(conn.execute(text('SELECT * FROM orders WHERE id = :id'),
                             {'id': order_id}).mappings().one())
