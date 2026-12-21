"""Live courier location: the latest position of each courier.

A courier's phone sends its position while the courier is online or holds a delivery (claimed, so ready or picked
up). courier_positions keeps one row per courier, replaced each time, with no history. The row is removed when the
courier goes offline with no delivery, when their last delivery ends while they are offline (release, called from
availability.set_online and order_flow.move_order), and by the retention purge after courier_positions_hours.

Who may see it is decided by the caller, not here: the customer only once the order is picked up, the restaurant
from the claim, admins for every online courier and every courier on a delivery. order_map takes show_courier so
each caller says which it is.

A position older than FRESH_SECONDS is shown as out of date; older than GIVE_UP_SECONDS it is not shown at all.
Coordinates leave this module rounded to six decimals (about 10 cm), which is more than a phone can measure.
"""
import math
from collections import OrderedDict

from app.auth import text

SHARING_STATES = ('ready', 'picked_up')  # claimed and not yet delivered
FRESH_SECONDS = 60  # the courier app repeats its position every 15 s, so a minute of silence means paused
GIVE_UP_SECONDS = 1800
MAX_ACCURACY_M = 100_000
DECIMALS = 6


class NotYourDelivery(LookupError):
    """No such order. Callers have already checked that the viewer may see an order that exists."""


class NotSharing(Exception):
    """The courier is neither online nor on a delivery, so no location may be kept for them."""


def _number(value, limit, name):
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > limit:
        raise ValueError(f'{name} must be a number between {-limit} and {limit}')
    return float(value)


def _accuracy(value):
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= MAX_ACCURACY_M:
        raise ValueError(f'accuracy must be a whole number of metres from 0 to {MAX_ACCURACY_M}')
    return value


def _on_a_delivery(conn, courier_id):
    return conn.execute(text(
        'SELECT 1 FROM orders WHERE courier_id = :c AND status IN (\'ready\', \'picked_up\') LIMIT 1'),
        {'c': courier_id}).first() is not None


def record_position(conn, courier_id, lat, lng, accuracy_m, now):
    """Keep this courier's latest position. Raises ValueError (bad numbers) or NotSharing (offline, with no
    delivery). The courier row is share-locked, and set_online and release take it exclusively, so a position can
    never be written after the courier went offline or after their last delivery ended."""
    lat, lng = _number(lat, 90, 'lat'), _number(lng, 180, 'lng')
    accuracy_m = _accuracy(accuracy_m)
    row = conn.execute(text('SELECT online FROM couriers WHERE user_id = :c FOR SHARE'),
                       {'c': courier_id}).mappings().first()
    if row is None or not (row['online'] or _on_a_delivery(conn, courier_id)):
        raise NotSharing('This courier is not sharing a location')
    conn.execute(text(
        'INSERT INTO courier_positions (courier_id, lat, lng, accuracy_m, recorded_at) '
        'VALUES (:c, :lat, :lng, :acc, :t) ON CONFLICT (courier_id) DO UPDATE SET '
        'lat = EXCLUDED.lat, lng = EXCLUDED.lng, accuracy_m = EXCLUDED.accuracy_m, recorded_at = EXCLUDED.recorded_at'),
        {'c': courier_id, 'lat': lat, 'lng': lng, 'acc': accuracy_m, 't': now})


def release(conn, courier_id):
    """Remove the courier's location if nothing keeps it: they are offline and hold no delivery. Safe to call
    for no courier at all (an order nobody had claimed)."""
    if courier_id is None:
        return
    row = conn.execute(text('SELECT online FROM couriers WHERE user_id = :c FOR UPDATE'),
                       {'c': courier_id}).mappings().first()
    if row is None or row['online'] or _on_a_delivery(conn, courier_id):
        return
    conn.execute(text('DELETE FROM courier_positions WHERE courier_id = :c'), {'c': courier_id})


def _age(recorded_at, now):
    return max(0, int((now - recorded_at).total_seconds()))  # a clock that ran ahead counts as brand new


def _courier(row, now, label):
    age = _age(row['recorded_at'], now)
    return {'lat': round(row['lat'], DECIMALS), 'lng': round(row['lng'], DECIMALS), 'age_s': age,
            'stale': age > FRESH_SECONDS, 'accuracy_m': row['accuracy_m'], 'label': label}


def _pin(kind, label, lat, lng):
    return {'kind': kind, 'label': label, 'lat': round(lat, DECIMALS), 'lng': round(lng, DECIMALS)}


def _pins(row):
    pins = []
    if row['rlat'] is not None:
        pins.append(_pin('shop', row['restaurant_name'], row['rlat'], row['rlng']))
    if row['dropoff_lat'] is not None:
        pins.append(_pin('home', 'Delivery spot', row['dropoff_lat'], row['dropoff_lng']))
    return pins


def order_map(conn, order_id, now, show_courier, label='Courier', show_dropoff=True):
    """What a map of one order needs: {'status', 'pins': [shop, home], 'couriers': [0 or 1]}. The caller has
    already checked that the viewer may see this order. A pin whose place is unknown is left out, and so is the
    delivery spot when show_dropoff is False (the restaurant never learns where the customer is)."""
    row = conn.execute(text(
        'SELECT o.status, o.dropoff_lat, o.dropoff_lng, r.name AS restaurant_name, r.lat AS rlat, r.lng AS rlng, '
        'p.lat, p.lng, p.accuracy_m, p.recorded_at FROM orders o JOIN restaurants r ON r.id = o.restaurant_id '
        'LEFT JOIN courier_positions p ON p.courier_id = o.courier_id WHERE o.id = :o'),
        {'o': order_id}).mappings().first()
    if row is None:
        raise NotYourDelivery('Order not found')
    couriers = []
    if (show_courier and row['status'] in SHARING_STATES and row['recorded_at'] is not None
            and _age(row['recorded_at'], now) <= GIVE_UP_SECONDS):
        couriers.append(_courier(row, now, label))
    pins = [p for p in _pins(row) if show_dropoff or p['kind'] != 'home']
    return {'status': row['status'], 'pins': pins, 'couriers': couriers}


def live_map(conn, now):
    """Every courier the admin map shows: each online courier and each courier on a delivery, with a position
    that is not too old. A courier on a delivery carries the order and restaurant; the shop and delivery pins
    of those orders come too (each place once). status is 'available' for a courier with no delivery."""
    rows = conn.execute(text(
        'SELECT p.courier_id, c.full_name, p.lat, p.lng, p.accuracy_m, p.recorded_at, o.id AS order_id, o.status, '
        'o.dropoff_lat, o.dropoff_lng, r.name AS restaurant_name, r.lat AS rlat, r.lng AS rlng '
        'FROM courier_positions p JOIN couriers c ON c.user_id = p.courier_id '
        "LEFT JOIN orders o ON o.courier_id = p.courier_id AND o.status IN ('ready', 'picked_up') "
        'LEFT JOIN restaurants r ON r.id = o.restaurant_id '
        'WHERE c.online OR o.id IS NOT NULL ORDER BY p.recorded_at DESC, p.courier_id, o.id')).mappings().all()
    couriers, pins, seen = [], OrderedDict(), set()
    for row in rows:
        if _age(row['recorded_at'], now) > GIVE_UP_SECONDS:
            continue
        if row['courier_id'] not in seen:  # one dot per courier, even if they somehow hold two orders
            seen.add(row['courier_id'])
            short = row['order_id'][:8] if row['order_id'] else None
            label = f"{row['full_name']} · order #{short}" if short else row['full_name']
            couriers.append({**_courier(row, now, label), 'id': row['courier_id'][:8], 'order': short,
                             'status': row['status'] or 'available', 'restaurant': row['restaurant_name']})
        for pin in _pins(row):
            pins[(pin['kind'], pin['lat'], pin['lng'], pin['label'])] = pin
    return {'couriers': couriers, 'pins': list(pins.values())}
