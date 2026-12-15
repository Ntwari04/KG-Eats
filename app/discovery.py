"""Dish discovery: every dish we can deliver to a pin, searchable by name and filterable by category.

Only available dishes of restaurants in delivery range are shown. "Popular" is what customers really ordered:
the dishes with the most units in orders that were paid and not cancelled. Nothing here is priced for the
customer beyond the menu price shown on the card; the server prices every order at checkout.
"""
from sqlalchemy import bindparam, text

POPULAR_LIMIT = 6


def _in_range(sql, ids):
    return text(sql).bindparams(bindparam('ids', expanding=True)), {'ids': list(ids)}


def categories(conn, restaurant_ids):
    """Distinct categories of the available dishes, in alphabetical order."""
    if not restaurant_ids:
        return []
    stmt, params = _in_range('SELECT DISTINCT category FROM menu_items WHERE restaurant_id IN :ids '
                             'AND available = true AND category <> \'\'', restaurant_ids)
    return sorted((r[0] for r in conn.execute(stmt, params)), key=str.casefold)


def dishes(conn, restaurant_ids, q='', category=None):
    """Available dishes, by name. q is a case-insensitive part of the name."""
    if not restaurant_ids:
        return []
    stmt, params = _in_range(
        'SELECT m.id, m.name, m.price_rwf, m.category, m.restaurant_id, r.name AS restaurant_name '
        'FROM menu_items m JOIN restaurants r ON r.id = m.restaurant_id '
        'WHERE m.restaurant_id IN :ids AND m.available = true ORDER BY m.name, m.id', restaurant_ids)
    rows = [dict(r) for r in conn.execute(stmt, params).mappings()]
    if q:
        rows = [r for r in rows if q.casefold() in r['name'].casefold()]
    if category:
        rows = [r for r in rows if r['category'] == category]
    return rows


def popular(conn, restaurant_ids, limit=POPULAR_LIMIT):
    """The most ordered available dishes. Empty until something has been ordered and paid."""
    if not restaurant_ids:
        return []
    stmt, params = _in_range(
        'SELECT m.id, m.name, m.price_rwf, m.category, m.restaurant_id, r.name AS restaurant_name, '
        'SUM(oi.quantity) AS units '
        'FROM order_items oi JOIN orders o ON o.id = oi.order_id '
        'JOIN menu_items m ON m.id = oi.item_id JOIN restaurants r ON r.id = m.restaurant_id '
        "WHERE m.restaurant_id IN :ids AND m.available = true AND o.payment_status = 'paid' "
        "AND o.status <> 'cancelled' "
        'GROUP BY m.id, m.name, m.price_rwf, m.category, m.restaurant_id, r.name '
        'ORDER BY units DESC, m.name, m.id', restaurant_ids)
    return [dict(r) for r in conn.execute(stmt, params).mappings()][:limit]
