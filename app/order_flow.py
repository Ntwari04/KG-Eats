"""Reading and moving orders on Postgres, with the right person checks.

Ported from backend_lab/service.get_order and transition. The pure rules (which
status may follow which, and which role may make each move) live in orders.py;
this module adds the database and the "is this your order?" checks:

- A customer sees their own orders, a restaurant owner their restaurant's,
  a courier the one they claimed, an admin any. Anyone else gets "not found",
  the same answer as for an order that does not exist.
- Each role is shown only the fields it needs. A customer never sees the
  commission or the platform's take; a restaurant never sees the delivery
  address; a courier never sees the food total.

- A restaurant sees an order only once it is paid (or has been paid and then
  cancelled), so it never prepares food nobody has paid for.
- Cancelling a paid order marks the payment refund_pending: the money is owed
  back. Paying the refund out is not built yet.

Every function runs in the caller's transaction and raises before writing.
"""
from app import handover, kyc, notifications, orders, tracking, wallet
from app.audit import record_order_event
from app.auth import text


class OrderNotFound(LookupError):
    """No such order, or not yours. Deliberately the same answer for both."""


_LOAD = ('SELECT o.*, r.owner_id, r.name AS restaurant_name, r.lat AS restaurant_lat, r.lng AS restaurant_lng, '
         'p.code AS promo_code FROM orders o '
         'JOIN restaurants r ON r.id = o.restaurant_id LEFT JOIN promo_codes p ON p.id = o.promo_code_id '
         'WHERE o.id = :id')


def _actor_role(conn, actor_id):
    return conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': actor_id}).scalar()


PAID_STATES = ('paid', 'refund_pending', 'refunded')


def _is_party(role, actor_id, row):
    return (role == 'admin'
            or (role == 'customer' and row['customer_id'] == actor_id)
            or (role == 'restaurant' and row['owner_id'] == actor_id
                and row['payment_status'] in PAID_STATES)
            or (role == 'courier' and row['courier_id'] == actor_id))


def _load(conn, actor_id, order_id, lock=False):
    role = _actor_role(conn, actor_id)
    row = conn.execute(text(_LOAD + (' FOR UPDATE OF o' if lock else '')),
                       {'id': order_id}).mappings().first()
    if role is None or row is None or not _is_party(role, actor_id, row):
        raise OrderNotFound('Order not found')
    return role, row


def _items(conn, order_id):
    rows = conn.execute(text('SELECT item_id, name_snapshot, unit_price_rwf, quantity, unit_price_rwf * quantity '
                             'FROM order_items WHERE order_id = :o ORDER BY item_id'), {'o': order_id}).all()
    return [{'item_id': i, 'name': n, 'unit_price_rwf': p, 'quantity': q, 'line_rwf': line}
            for i, n, p, q, line in rows]


def _point(lat, lng):
    # 5 decimals is about a metre: enough for a map app to route to, and no more than the courier needs
    return None if lat is None or lng is None else {'lat': round(lat, 5), 'lng': round(lng, 5)}


# who is shown which code, and only while it is still to be used
_CODE_STATES = {'pickup': ('accepted', 'preparing', 'ready'),
                'delivery': ('placed', 'accepted', 'preparing', 'ready', 'picked_up')}


def _code(conn, row, step):
    if row['status'] not in _CODE_STATES[step] or row.get('payment_status', 'paid') != 'paid':
        return {}
    return {f'{step}_code': handover.codes(conn, row['id'])[f'{step}_code']}


def _view(conn, role, row):
    base = {'id': row['id'], 'status': row['status'], 'created_at': row['created_at']}
    if role == 'customer':
        return {**base, 'payment_status': row['payment_status'], 'restaurant_id': row['restaurant_id'],
                'restaurant_name': row['restaurant_name'], 'address': row['address'],
                'subtotal_rwf': row['subtotal_rwf'], 'delivery_rwf': row['delivery_rwf'],
                'tip_rwf': row['tip_rwf'], 'discount_rwf': row['discount_rwf'], 'promo_code': row['promo_code'],
                'total_rwf': row['total_rwf'], 'items': _items(conn, row['id']),
                **_code(conn, row, 'delivery')}
    if role == 'restaurant':
        return {**base, **_code(conn, row, 'pickup'), 'subtotal_rwf': row['subtotal_rwf'], 'commission_rwf': row['commission_rwf'],
                'courier_assigned': row['courier_id'] is not None,
                'restaurant_receives_rwf': row['subtotal_rwf'] - row['commission_rwf'],
                'items': _items(conn, row['id'])}
    if role == 'courier':  # where to go and what to collect, only while the courier is carrying the order
        active = row['status'] in ('ready', 'picked_up')
        return {**base, 'restaurant_name': row['restaurant_name'], 'address': row['address'] if active else None,
                'distance_m': row['distance_m'], 'courier_pay_rwf': row['courier_pay_rwf'],
                'tip_rwf': row['tip_rwf'],
                'items': [{'name': i['name'], 'quantity': i['quantity']} for i in _items(conn, row['id'])]
                if active else None,
                # .get: the courier's order list loads fewer columns, and then has no points to show
                'pickup': _point(row.get('restaurant_lat'), row.get('restaurant_lng')) if active else None,
                'dropoff': _point(row.get('dropoff_lat'), row.get('dropoff_lng')) if active else None}
    return {**dict(row), 'items': _items(conn, row['id'])}  # admin sees everything


def get_order(conn, actor_id, order_id):
    role, row = _load(conn, actor_id, order_id)
    return _view(conn, role, row)


class CallNotAvailable(Exception):
    """The courier may call the customer only while carrying the order: after pickup, before delivery."""


def customer_number_for_call(conn, courier_id, order_id):
    """The customer's phone for the courier carrying this order, and the call goes on the order's timeline.

    Only between pickup and delivery; the courier's pages never show the number, only the phone's dialer gets it.
    Raises OrderNotFound (not your delivery) or CallNotAvailable (not on the way right now)."""
    role, row = _load(conn, courier_id, order_id)
    if role != 'courier':
        raise OrderNotFound('Order not found')
    if row['status'] != 'picked_up':
        raise CallNotAvailable('You can call the customer once you have picked the order up.')
    phone = conn.execute(text('SELECT phone FROM users WHERE id = :i'), {'i': row['customer_id']}).scalar()
    record_order_event(conn, order_id, courier_id, 'customer_called')
    return phone


def tell_couriers(conn, order_id, now, radius_m):
    """A note to each nearby courier who could take this order now. Those further away see it in their offers list
    once it has waited (kyc.list_offers), without a note."""
    found = kyc.couriers_near(conn, order_id, now, radius_m)
    if found:
        restaurant, earns, couriers = found
        for courier_id in couriers:
            notifications.new_offer(conn, courier_id, restaurant, earns)


def move_order(conn, actor_id, order_id, target, code=None, require_code=True):
    """Move an order to `target` if this actor may. Returns the actor's view of it.

    A courier needs the restaurant's code to mark an order picked up and the customer's to mark it delivered
    (handover.py), unless require_code is False.

    Raises OrderNotFound (not your order), InvalidTransition (no such move from
    here), RoleNotAllowed (the move exists, but not for your role) or handover.CodeRefused (catch that one inside
    the transaction, so the wrong try stays counted).
    """
    role, row = _load(conn, actor_id, order_id, lock=True)
    orders.require_transition(row['status'], target, role)
    if require_code and role == 'courier' and target in handover.STEPS:
        handover.verify(conn, order_id, target, code)
    _apply(conn, row, actor_id, order_id, target)
    return _view(conn, role, {**row, 'status': target})


def complete_without_code(conn, admin_id, order_id, reason):
    """An admin marks a claimed order picked up, or a picked up one delivered, when the code cannot be had. The
    reason is kept and both steps show on the timeline. Returns the new status."""
    role, row = _load(conn, admin_id, order_id, lock=True)
    if role != 'admin':
        raise OrderNotFound('Order not found')
    target = {'ready': 'picked_up', 'picked_up': 'delivered'}.get(row['status'])
    if target is None or row['courier_id'] is None:
        raise orders.InvalidTransition('There is no pickup or delivery to complete on this order.')
    reason = ' '.join(str(reason or '').split())
    if not 5 <= len(reason) <= 300 or not reason.isprintable():
        raise ValueError('Give a reason of 5 to 300 characters.')
    handover.codes(conn, order_id)
    column = f'{handover.STEPS[target]}_override_reason'
    conn.execute(text(f'UPDATE order_handovers SET {column} = :r WHERE order_id = :o'), {'r': reason, 'o': order_id})
    record_order_event(conn, order_id, admin_id, 'handover_by_admin')
    _apply(conn, row, admin_id, order_id, target)
    return target


def _apply(conn, row, actor_id, order_id, target):
    """Write a move that has already been allowed."""
    conn.execute(text('UPDATE orders SET status = :t WHERE id = :id'), {'t': target, 'id': order_id})
    if target in ('delivered', 'cancelled'):
        tracking.release(conn, row['courier_id'])  # an offline courier's location goes with their last delivery
    if target == 'cancelled' and row['payment_status'] == 'paid':
        conn.execute(text("UPDATE orders SET payment_status = 'refund_pending' WHERE id = :id"), {'id': order_id})
        wallet.refund_wallet_order(conn, order_id)  # paid from the wallet: the money goes straight back
    record_order_event(conn, order_id, actor_id, target)
    notifications.order_moved(conn, row, target, actor_id)


def list_restaurant_orders(conn, owner_id, status=None):
    """Orders for every restaurant this user owns, oldest first (the kitchen board)."""
    if _actor_role(conn, owner_id) != 'restaurant':
        raise PermissionError('Restaurant owners only')
    if status is not None and status not in orders.STATUSES:
        raise ValueError(f'Unknown status: {status!r}')
    rows = conn.execute(text(
        'SELECT o.*, r.owner_id, r.name AS restaurant_name FROM orders o '
        'JOIN restaurants r ON r.id = o.restaurant_id '
        "WHERE r.owner_id = :u AND o.payment_status IN ('paid','refund_pending','refunded') "
        'AND (CAST(:s AS text) IS NULL OR o.status = :s) '
        'ORDER BY o.created_at, o.id'), {'u': owner_id, 's': status}).mappings().all()
    return [_view(conn, 'restaurant', r) for r in rows]


def list_courier_orders(conn, courier_id):
    """Orders this courier has claimed and not yet delivered, oldest first (the "current delivery")."""
    if _actor_role(conn, courier_id) != 'courier':
        raise PermissionError('Couriers only')
    rows = conn.execute(text(
        'SELECT o.*, r.owner_id, r.name AS restaurant_name FROM orders o '
        'JOIN restaurants r ON r.id = o.restaurant_id '
        "WHERE o.courier_id = :c AND o.status IN ('ready', 'picked_up') ORDER BY o.created_at, o.id"),
        {'c': courier_id}).mappings().all()
    return [_view(conn, 'courier', r) for r in rows]


def list_customer_orders(conn, customer_id):
    """This customer's orders, newest first, each with the few facts the orders screen shows."""
    if _actor_role(conn, customer_id) != 'customer':
        raise PermissionError('Customers only')
    rows = conn.execute(text(
        'SELECT o.id, r.name AS restaurant_name, o.status, o.payment_status, o.total_rwf, o.created_at, '
        '(SELECT COALESCE(SUM(quantity), 0) FROM order_items i WHERE i.order_id = o.id) AS item_count '
        'FROM orders o JOIN restaurants r ON r.id = o.restaurant_id WHERE o.customer_id = :c '
        'ORDER BY o.created_at DESC, o.id DESC'), {'c': customer_id}).mappings().all()
    return [{**dict(r), 'item_count': int(r['item_count'])} for r in rows]
