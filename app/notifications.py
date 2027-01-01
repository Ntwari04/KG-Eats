"""The in-app inbox: a note for one person when something happens that concerns them (migration 0030).

Notes are written in the same transaction as the change they report, so a change that is rolled back leaves no note.
Nobody is told about their own action: a customer who cancels gets no "Order cancelled", a kitchen that accepts gets
no "Order accepted". Nothing here sends an SMS or a push: people read the inbox on their site (a bell with the
unread count, and a list). Old notes are removed by app/retention.py.
"""
from sqlalchemy import text

from app import i18n

LIST_LIMIT = 50
_BODY_MAX = 300

# where each site's inbox and pages are
CUSTOMER_INBOX, RESTAURANT_INBOX, COURIER_INBOX = '/app/notifications', '/app/restaurant/notifications', \
    '/app/courier/notifications'


def notify(conn, user_id, kind, title, body, link=None):
    if not user_id:
        return
    conn.execute(text('INSERT INTO notifications (user_id, kind, title, body, link) VALUES (:u, :k, :t, :b, :l)'),
                 {'u': user_id, 'k': kind, 't': title, 'b': body[:_BODY_MAX], 'l': link})


def _words_for(conn, user_id):
    """tr() in the language this person picked, for a note only a customer reads."""
    return i18n.phrases(conn.execute(text('SELECT language FROM users WHERE id = :u'), {'u': user_id}).scalar())


def unread_count(conn, user_id):
    return conn.execute(text('SELECT count(*) FROM notifications WHERE user_id = :u AND read_at IS NULL'),
                        {'u': user_id}).scalar()


def listed(conn, user_id, limit=LIST_LIMIT):
    """The newest notes first: {'id', 'kind', 'title', 'body', 'link', 'created_at', 'read'}."""
    rows = conn.execute(text('SELECT id, kind, title, body, link, created_at, read_at FROM notifications '
                             'WHERE user_id = :u ORDER BY id DESC LIMIT :n'), {'u': user_id, 'n': limit}).mappings()
    return [{'id': r['id'], 'kind': r['kind'], 'title': r['title'], 'body': r['body'], 'link': r['link'],
             'created_at': r['created_at'], 'read': r['read_at'] is not None} for r in rows]


def mark_read(conn, user_id):
    conn.execute(text('UPDATE notifications SET read_at = now() WHERE user_id = :u AND read_at IS NULL'),
                 {'u': user_id})


# --- what happened ------------------------------------------------------------------------------------------
_CUSTOMER_STEPS = {
    'accepted': ('order_accepted', 'Order accepted', '{r} accepted your order and will start cooking soon.'),
    'ready': ('order_ready', 'Order ready', '{r} has your order ready. A courier will pick it up.'),
    'picked_up': ('order_picked_up', 'On its way', 'A courier picked up your order from {r}. It is on its way.'),
    'delivered': ('order_delivered', 'Delivered', 'Your order from {r} was delivered. Enjoy, and rate it when '
                                                  'you are ready.'),
}


def order_moved(conn, row, target, actor_id):
    """After an order moved to `target`. row: the order as it was, with owner_id and restaurant_name."""
    restaurant = row['restaurant_name']
    link = f"/app/orders/{row['id']}"
    if target in _CUSTOMER_STEPS and actor_id != row['customer_id']:
        kind, title, body = _CUSTOMER_STEPS[target]
        tr = _words_for(conn, row['customer_id'])
        notify(conn, row['customer_id'], kind, tr(title), tr(body, r=restaurant), link)
    if target != 'cancelled':
        return
    paid = row['payment_status'] == 'paid'
    if actor_id != row['customer_id']:
        tr = _words_for(conn, row['customer_id'])
        body = tr('Your order from {r} was cancelled.', r=restaurant)
        if paid:
            body += ' ' + tr('Your payment will be refunded.')
        notify(conn, row['customer_id'], 'order_cancelled', tr('Order cancelled'), body, link)
    if paid and actor_id != row['owner_id']:  # the kitchen only ever saw paid orders
        notify(conn, row['owner_id'], 'order_cancelled', 'Order cancelled',
               f"Order #{row['id'][:8]} was cancelled. Do not cook it.", '/app/restaurant/orders')


def refund_sent(conn, customer_id, order_id, amount_rwf):
    tr = _words_for(conn, customer_id)
    notify(conn, customer_id, 'refund_sent', tr('Refund sent'),
           tr('We sent {amount} RWF back to the number you paid from, for order #{order}.', amount=f'{amount_rwf:,}',
              order=order_id[:8]),
           f'/app/orders/{order_id}')


def order_paid(conn, order_id):
    row = conn.execute(text(
        'SELECT r.owner_id, (SELECT COALESCE(sum(quantity), 0) FROM order_items WHERE order_id = o.id) AS items '
        'FROM orders o JOIN restaurants r ON r.id = o.restaurant_id WHERE o.id = :o'), {'o': order_id}).mappings().one()
    n = int(row['items'])
    notify(conn, row['owner_id'], 'order_new', 'New order',
           f"Order #{order_id[:8]}: {n} item{'' if n == 1 else 's'}, paid. Accept it on the orders board.",
           '/app/restaurant/orders')


def payment_failed(conn, order_id):
    row = conn.execute(text('SELECT o.customer_id, r.name FROM orders o JOIN restaurants r ON r.id = o.restaurant_id '
                            'WHERE o.id = :o'), {'o': order_id}).one()
    tr = _words_for(conn, row[0])
    notify(conn, row[0], 'payment_failed', tr('Payment did not go through'),
           tr('Your payment for the order from {r} did not go through. Try again from the order page.', r=row[1]),
           f'/app/orders/{order_id}')


def payout_settled(conn, payout):
    """A payout was paid or failed. payout: app/payouts.get()."""
    if payout['payee_kind'] == 'restaurant':
        user_id = conn.execute(text('SELECT owner_id FROM restaurants WHERE id = :r'),
                               {'r': payout['restaurant_id']}).scalar()
        link = '/app/restaurant/payouts'
    else:
        user_id, link = payout['courier_id'], '/app/courier/earnings'
    amount = f"{payout['amount_rwf']:,} RWF"
    if payout['status'] == 'paid':
        notify(conn, user_id, 'payout_paid', 'Payout sent', f'{amount} was sent to your mobile money.', link)
    elif payout['status'] == 'failed':
        notify(conn, user_id, 'payout_failed', 'Payout failed',
               f'Sending you {amount} did not work. It is still owed to you, and Kigali Eats will try again.', link)


def restaurant_decided(conn, user_id, approved, name, reason=None):
    if approved:
        notify(conn, user_id, 'restaurant_approved', 'Restaurant approved',
               f'{name} is on Kigali Eats. Add your dishes to start taking orders.', '/app/restaurant/dashboard')
    else:
        notify(conn, user_id, 'restaurant_rejected', 'Application not approved',
               f'Your application for {name} was not approved. Reason: {reason}', None)


def new_offer(conn, courier_id, restaurant, earns_rwf):
    notify(conn, courier_id, 'offer_new', 'New delivery',
           f'{restaurant} has an order ready near you. You earn {earns_rwf:,} RWF.', '/app/courier/offers')


def courier_decided(conn, courier_id, target, reason=None):
    if target == 'approved':
        notify(conn, courier_id, 'courier_approved', 'You can deliver now',
               'Your courier application was approved. Go online to see delivery offers.', '/app/courier/offers')
    elif target == 'rejected':
        notify(conn, courier_id, 'courier_rejected', 'Application not approved',
               f'Your courier application was not approved. Reason: {reason}', None)
    elif target == 'suspended':
        notify(conn, courier_id, 'courier_suspended', 'Account suspended',
               f'Your courier account was suspended. Reason: {reason}', None)
