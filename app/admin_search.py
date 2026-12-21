"""Admin search: one query across orders, restaurants, couriers and promo codes.

Orders match on the start of their id (what staff read off a screen or a customer reads out, with or without '#').
Restaurants and couriers match on any part of their name, couriers also on the digits of their phone, and promo
codes on any part of the code. Customers are deliberately not searchable: the admin pages show nothing about them.

The query is plain text: % and _ are matched as themselves, never as LIKE wildcards. Callers check it is an admin.
"""
import re

from app.auth import text

MIN_LENGTH = 2
MAX_LENGTH = 60
LIMIT = 8
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
_ID_START = re.compile(r'[0-9a-f-]{4,36}')


class SearchError(ValueError):
    """The query cannot be searched; the message says why."""


def clean(raw):
    """The query to search for, or '' when it is too short to search. Raises SearchError for unusable input."""
    q = (raw or '').strip()
    if _CONTROL.search(q):
        raise SearchError('Search for letters, numbers or an order number.')
    if len(q) > MAX_LENGTH:
        raise SearchError(f'Keep the search to {MAX_LENGTH} characters or fewer.')
    return q if len(q) >= MIN_LENGTH else ''


def _like(q):
    return '%' + q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def search(conn, q, limit=LIMIT):
    """Results grouped by kind. `q` comes from clean(); an empty one finds nothing."""
    found = {'orders': [], 'restaurants': [], 'couriers': [], 'promos': []}
    if not q:
        return found
    pattern = _like(q)
    start = q.lstrip('#').lower()
    if _ID_START.fullmatch(start):
        found['orders'] = [dict(r) for r in conn.execute(text(
            'SELECT o.id, o.status, o.payment_status, o.total_rwf, o.created_at, r.name AS restaurant_name, '
            'c.full_name AS courier_name FROM orders o JOIN restaurants r ON r.id = o.restaurant_id '
            'LEFT JOIN couriers c ON c.user_id = o.courier_id '
            "WHERE o.id LIKE :start ESCAPE '\\' ORDER BY o.created_at DESC, o.id LIMIT :n"),
            {'start': start.replace('_', '\\_').replace('%', '\\%') + '%', 'n': limit}).mappings().all()]
    found['restaurants'] = [dict(r) for r in conn.execute(text(
        "SELECT r.id, r.name, r.commission_bps, "
        "(SELECT COUNT(*) FROM orders o WHERE o.restaurant_id = r.id AND o.status = 'delivered') AS delivered "
        "FROM restaurants r WHERE r.name ILIKE :p ESCAPE '\\' ORDER BY r.name, r.id LIMIT :n"),
        {'p': pattern, 'n': limit}).mappings().all()]
    digits = re.sub(r'\D', '', q)
    found['couriers'] = [dict(r) for r in conn.execute(text(
        "SELECT c.user_id AS id, c.full_name, c.status, c.online, c.vehicle FROM couriers c "
        "JOIN users u ON u.id = c.user_id "
        "WHERE c.full_name ILIKE :p ESCAPE '\\' OR (CAST(:d AS text) <> '' AND length(:d) >= 4 AND u.phone LIKE :dp) "
        'ORDER BY c.full_name, c.user_id LIMIT :n'),
        {'p': pattern, 'd': digits, 'dp': '%' + digits + '%', 'n': limit}).mappings().all()]
    found['promos'] = [dict(r) for r in conn.execute(text(
        "SELECT id, code, kind, active, ends_at FROM promo_codes WHERE code ILIKE :p ESCAPE '\\' "
        'ORDER BY code LIMIT :n'), {'p': pattern, 'n': limit}).mappings().all()]
    return found


def order_timeline(conn, order_id):
    """What happened to an order and when, oldest first: its steps and courier changes (who did it is not shown)."""
    return [dict(r) for r in conn.execute(text(
        'SELECT event, created_at FROM order_events WHERE order_id = :o ORDER BY created_at, id'),
        {'o': order_id}).mappings().all()]
