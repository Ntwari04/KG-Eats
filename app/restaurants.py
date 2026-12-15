"""Restaurant-side changes. For now: where the restaurant is.

A restaurant with no location is not listed and cannot be ordered from, so the
owner sets it here. Only the owner may change it; asking about someone else's
restaurant gets the same answer as asking about one that does not exist.
Orders already placed keep the distance they were priced with.
"""
from sqlalchemy import text

from app.audit import record_catalog_event

from app.delivery import check_point


class RestaurantNotYours(LookupError):
    """No such restaurant, or not owned by this user."""


def set_location(conn, owner_id, restaurant_id, lat, lng):
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')
    lat, lng = check_point(lat, lng)
    row = conn.execute(text('SELECT lat, lng FROM restaurants WHERE id = :r AND owner_id = :o FOR UPDATE'),
                       {'r': restaurant_id, 'o': owner_id}).first()
    if row is None:
        raise RestaurantNotYours('Restaurant not found')
    conn.execute(text('UPDATE restaurants SET lat = :a, lng = :b WHERE id = :r'),
                 {'a': lat, 'b': lng, 'r': restaurant_id})
    if (row[0], row[1]) != (lat, lng):
        old = None if row[0] is None else f'{row[0]},{row[1]}'
        record_catalog_event(conn, owner_id, 'restaurant', restaurant_id, 'location_changed', old,
                             f'{lat},{lng}', log_values=False)
    return {'id': restaurant_id, 'lat': lat, 'lng': lng}


def list_owned(conn, owner_id):
    """The restaurants this user owns, with where each one is (lat/lng are None until set)."""
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')
    rows = conn.execute(text('SELECT id, name, lat, lng FROM restaurants WHERE owner_id = :o ORDER BY id'),
                        {'o': owner_id}).mappings().all()
    return [dict(r) for r in rows]
