"""Order a past order again: which of its dishes can go back in the cart.

Only a finished order (delivered or cancelled) is offered again. A dish goes back only if the restaurant still sells
it and it is not sold out; the rest are named so the customer knows. Prices are today's menu prices: nothing here is
charged, because checkout prices the cart as for any other order.
"""
from app.auth import text

FINISHED = ('delivered', 'cancelled')


class OrderNotFound(Exception):
    pass


class NotFinished(Exception):
    pass


class NothingAvailable(Exception):
    pass


def again(conn, customer_id, order_id):
    """{'restaurant_id', 'items': [{'item_id', 'name', 'quantity', 'price_rwf'}], 'unavailable': [names]}."""
    order = conn.execute(text('SELECT restaurant_id, status FROM orders WHERE id = :o AND customer_id = :u'),
                         {'o': order_id, 'u': customer_id}).mappings().first()
    if order is None:
        raise OrderNotFound('Order not found')
    if order['status'] not in FINISHED:
        raise NotFinished('This order is still on its way')
    rows = conn.execute(text(
        'SELECT oi.item_id, MIN(oi.name_snapshot) AS ordered_name, SUM(oi.quantity) AS quantity, '
        'm.name, m.price_rwf, m.available FROM order_items oi '
        'LEFT JOIN menu_items m ON m.id = oi.item_id AND m.restaurant_id = :r '
        'WHERE oi.order_id = :o GROUP BY oi.item_id, m.name, m.price_rwf, m.available ORDER BY MIN(oi.name_snapshot)'),
        {'o': order_id, 'r': order['restaurant_id']}).mappings().all()
    items, unavailable = [], []
    for row in rows:
        if row['name'] is not None and row['available']:
            items.append({'item_id': row['item_id'], 'name': row['name'], 'quantity': int(row['quantity']),
                          'price_rwf': row['price_rwf']})
        else:
            unavailable.append(row['ordered_name'])
    if not items:
        raise NothingAvailable('None of the dishes from this order are on sale right now')
    return {'restaurant_id': order['restaurant_id'], 'items': items, 'unavailable': unavailable}
