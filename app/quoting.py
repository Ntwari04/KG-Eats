"""Quotes, the nearby-restaurants list and menus. Read-only; nothing is written.

A quote is exactly what placing the same order would charge: it uses the same
dish lookup, the same distance rule and the same pricing functions. It never
shows commission or courier pay. The client sends a pin, items and a tip; every
money figure and the distance come back from here.
"""
from datetime import datetime, timezone

from sqlalchemy import text

from app import promos

from app.delivery import billed_distance_m, billed_road_m, check_point, check_range, haversine_m
from app.delivery import OutOfDeliveryRange
from app.placement import check_minimum, check_tip, normalize_items, price_items
from app.pricing import delivery_fee_rwf


class RestaurantNotFound(LookupError):
    """No such restaurant."""


def _restaurant(conn, restaurant_id):
    row = conn.execute(text('SELECT id, name, lat, lng FROM restaurants WHERE id = :i'),
                       {'i': restaurant_id}).mappings().first()
    if row is None:
        raise RestaurantNotFound('Restaurant not found')
    return row


def measure(origins, lat, lng, delivery_cfg, router=None):
    """[(billed metres, 'road' or 'straight')] from each (lat, lng) origin to the pin, in order, before any range check.

    With a router, every origin that could be in range is asked about in one request. An origin the router cannot
    answer for (no router, an outage, no road found) is billed by the straight line plus its margin."""
    lat, lng = check_point(lat, lng)
    straight = [haversine_m(o[0], o[1], lat, lng) for o in origins]
    road = {}
    if router is not None:
        # a road is never shorter than the straight line, so anything already too far is not worth asking about
        ask = [i for i, s in enumerate(straight) if s <= delivery_cfg.max_delivery_distance_m]
        answered = router.road_metres([origins[i] for i in ask], (lat, lng)) if ask else None
        if answered is not None:
            road = {i: metres for i, metres in zip(ask, answered) if metres is not None}
    return [(billed_road_m(road[i], s, delivery_cfg), 'road') if i in road
            else (billed_distance_m(s, delivery_cfg), 'straight') for i, s in enumerate(straight)]


def restaurant_distance(conn, restaurant_id, lat, lng, delivery_cfg, router=None):
    """(billed metres, 'road' or 'straight') from this restaurant to the pin, refusing anything out of range.
    Used by quotes and by order placement, so both charge for the same distance."""
    check_point(lat, lng)
    restaurant = _restaurant(conn, restaurant_id)
    if restaurant['lat'] is None:
        raise ValueError('This restaurant is not taking delivery orders yet')
    [(metres, method)] = measure([(restaurant['lat'], restaurant['lng'])], lat, lng, delivery_cfg, router)
    return check_range(metres, delivery_cfg), method


def restaurant_distance_m(conn, restaurant_id, lat, lng, delivery_cfg, router=None):
    """Billed metres from this restaurant to the pin (see restaurant_distance)."""
    return restaurant_distance(conn, restaurant_id, lat, lng, delivery_cfg, router)[0]


def quote(conn, restaurant_id, items, lat, lng, tip_rwf, pricing_cfg, delivery_cfg, router=None, promo_code=None,
          customer_id=None, now=None):
    """The price of a cart delivered to this pin. With promo_code, the discount this customer would get
    (app/promos.py; promos.PromoError when the code cannot be used)."""
    normalized = normalize_items(items)
    check_tip(tip_rwf, delivery_cfg.max_tip_rwf)
    distance = restaurant_distance_m(conn, restaurant_id, lat, lng, delivery_cfg, router)
    _, food = price_items(conn, restaurant_id, normalized)
    check_minimum(food, delivery_cfg.min_order_rwf)
    fee = delivery_fee_rwf(distance, pricing_cfg)
    promo = (promos.preview(conn, promo_code, customer_id, food, now or datetime.now(timezone.utc))
             if promo_code else None)
    discount = promo['discount_rwf'] if promo else 0
    return {'restaurant_id': restaurant_id, 'food_rwf': food, 'delivery_fee_rwf': fee,
            'tip_rwf': tip_rwf, 'discount_rwf': discount, 'promo_code': promo['code'] if promo else None,
            'total_rwf': food + fee + tip_rwf - discount, 'distance_m': distance}


def list_nearby(conn, lat, lng, pricing_cfg, delivery_cfg, router=None):
    """Restaurants we can deliver from to this pin, nearest first, with the delivery fee."""
    check_point(lat, lng)
    rows = conn.execute(text('SELECT id, name, lat, lng FROM restaurants '
                             'WHERE lat IS NOT NULL AND lng IS NOT NULL ORDER BY id')).mappings().all()
    measured = measure([(r['lat'], r['lng']) for r in rows], lat, lng, delivery_cfg, router)
    found = []
    for r, (billed, _) in zip(rows, measured):
        try:
            check_range(billed, delivery_cfg)
        except OutOfDeliveryRange:
            continue
        found.append({'id': r['id'], 'name': r['name'], 'distance_m': billed,
                      'delivery_fee_rwf': delivery_fee_rwf(billed, pricing_cfg)})
    found.sort(key=lambda x: (x['distance_m'], x['id']))
    return found


def menu(conn, restaurant_id):
    _restaurant(conn, restaurant_id)
    rows = conn.execute(text('SELECT id, name, price_rwf, available FROM menu_items '
                             'WHERE restaurant_id = :r ORDER BY id'), {'r': restaurant_id}).mappings().all()
    return [dict(r) for r in rows]


def cart_lines(conn, restaurant_id, items):
    """Price a cart for display. items = [{'item_id', 'quantity'}] kept by the client.

    Prices always come from the menu. Items that do not exist, or belong to another
    restaurant, are dropped. Sold-out items are kept but flagged, and are not charged
    in food_rwf. Raises RestaurantNotFound."""
    restaurant = _restaurant(conn, restaurant_id)
    lines, food = [], 0
    for item in items:
        row = conn.execute(text('SELECT id, name, price_rwf, available FROM menu_items '
                                'WHERE id = :i AND restaurant_id = :r'),
                           {'i': item['item_id'], 'r': restaurant_id}).mappings().first()
        if row is None:
            continue
        line = row['price_rwf'] * item['quantity']
        lines.append({'item_id': row['id'], 'name': row['name'], 'unit_price_rwf': row['price_rwf'],
                      'quantity': item['quantity'], 'line_rwf': line, 'available': row['available']})
        if row['available']:
            food += line
    return {'restaurant_id': restaurant_id, 'restaurant_name': restaurant['name'], 'lines': lines,
            'food_rwf': food}
