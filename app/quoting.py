"""Quotes, the nearby-restaurants list and menus. Read-only; nothing is written.

A quote is exactly what placing the same order would charge: it uses the same
dish lookup, the same distance rule and the same pricing functions. It never
shows commission or courier pay. The client sends a pin, items and a tip; every
money figure and the distance come back from here.
"""
from sqlalchemy import text

from app.delivery import check_point, delivery_distance_m, haversine_m, billed_distance_m, check_range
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


def restaurant_distance_m(conn, restaurant_id, lat, lng, delivery_cfg):
    """Billed metres from this restaurant to the pin. Used by quotes and by order placement."""
    check_point(lat, lng)
    restaurant = _restaurant(conn, restaurant_id)
    if restaurant['lat'] is None:
        raise ValueError('This restaurant is not taking delivery orders yet')
    return delivery_distance_m(restaurant['lat'], restaurant['lng'], lat, lng, delivery_cfg)


def quote(conn, restaurant_id, items, lat, lng, tip_rwf, pricing_cfg, delivery_cfg):
    normalized = normalize_items(items)
    check_tip(tip_rwf, delivery_cfg.max_tip_rwf)
    distance = restaurant_distance_m(conn, restaurant_id, lat, lng, delivery_cfg)
    _, food = price_items(conn, restaurant_id, normalized)
    check_minimum(food, delivery_cfg.min_order_rwf)
    fee = delivery_fee_rwf(distance, pricing_cfg)
    return {'restaurant_id': restaurant_id, 'food_rwf': food, 'delivery_fee_rwf': fee,
            'tip_rwf': tip_rwf, 'total_rwf': food + fee + tip_rwf, 'distance_m': distance}


def list_nearby(conn, lat, lng, pricing_cfg, delivery_cfg):
    """Restaurants we can deliver from to this pin, nearest first, with the delivery fee."""
    check_point(lat, lng)
    rows = conn.execute(text('SELECT id, name, lat, lng FROM restaurants '
                             'WHERE lat IS NOT NULL AND lng IS NOT NULL')).mappings().all()
    found = []
    for r in rows:
        billed = billed_distance_m(haversine_m(r['lat'], r['lng'], lat, lng), delivery_cfg)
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
