"""Money owed back to customers, and the record that it was sent (migration 0034).

Owed: the successful payment of a paid order that was cancelled (payment_status refund_pending), and a payment that
arrived late while another attempt was active (payments status refund_due). Wallet orders refund themselves
(app/wallet.py) and never wait here. Until a real mobile money provider is connected an admin sends the money by hand,
then records it: once per payment, always the full amount the server holds. Recording sends nothing.
"""
import unicodedata

from sqlalchemy import text

from app import notifications
from app.audit import record_payment_event

REASON_LENGTH = (5, 300)
REFERENCE_LENGTH = (3, 100)

_OWED = ("((p.status = 'succeeded' AND o.payment_status = 'refund_pending') OR p.status = 'refund_due') "
         'AND NOT EXISTS (SELECT 1 FROM refunds f WHERE f.payment_id = p.id)')


class PaymentNotFound(LookupError):
    """There is no such payment."""


class RefundStateError(ValueError):
    """Nothing is owed back on this payment, or the refund is already recorded."""


def _require_admin(conn, admin_id):
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': admin_id}).scalar() != 'admin':
        raise PermissionError('Admin only')


def _plain(value, limits, label):
    value = (value or '').strip()
    if any(unicodedata.category(c)[0] == 'C' or unicodedata.category(c) in ('Zl', 'Zp') for c in value):
        raise ValueError(f'{label}: write it on one line, without invisible characters.')
    low, high = limits
    if not low <= len(value) <= high:
        raise ValueError(f'{label}: write {low} to {high} characters.')
    return value


def due(conn, admin_id):
    """Payments still owed back, oldest first."""
    _require_admin(conn, admin_id)
    return [dict(r) for r in conn.execute(text(
        'SELECT p.id AS payment_id, p.order_id, p.amount_rwf, p.payer_phone, p.status AS payment_status, '
        'p.updated_at AS since, r.name AS restaurant_name FROM payments p JOIN orders o ON o.id = p.order_id '
        f'JOIN restaurants r ON r.id = o.restaurant_id WHERE {_OWED} ORDER BY p.updated_at, p.seq')).mappings()]


def recent(conn, admin_id, limit=50):
    """The newest refunds recorded."""
    _require_admin(conn, admin_id)
    return [dict(r) for r in conn.execute(text(
        'SELECT order_id, amount_rwf, reason, reference, created_at FROM refunds ORDER BY id DESC LIMIT :n'),
        {'n': limit}).mappings()]


def record(conn, admin_id, payment_id, reason, reference, now):
    """Record that the money of `payment_id` was sent back. All in the caller's transaction."""
    _require_admin(conn, admin_id)
    order_id = conn.execute(text('SELECT order_id FROM payments WHERE id = :p'), {'p': payment_id}).scalar()
    if order_id is None:
        raise PaymentNotFound('No such payment')
    # the order first, then its payment: the lock order used everywhere, so two admins take turns
    order = conn.execute(text('SELECT customer_id, payment_status FROM orders WHERE id = :o FOR UPDATE'),
                         {'o': order_id}).mappings().one()
    conn.execute(text('SELECT 1 FROM payments WHERE id = :p FOR UPDATE'), {'p': payment_id})
    if conn.execute(text('SELECT 1 FROM refunds WHERE payment_id = :p'), {'p': payment_id}).first():
        raise RefundStateError('That refund is already recorded.')
    owed = conn.execute(text(f'SELECT p.amount_rwf, p.status FROM payments p JOIN orders o ON o.id = p.order_id '
                             f'WHERE p.id = :p AND {_OWED}'), {'p': payment_id}).mappings().first()
    if owed is None:
        raise RefundStateError('Nothing is owed back on that payment.')
    reason = _plain(reason, REASON_LENGTH, 'Reason')
    reference = _plain(reference, REFERENCE_LENGTH, 'Transaction reference')
    conn.execute(text(
        'INSERT INTO refunds (payment_id, order_id, amount_rwf, reason, reference, recorded_by, created_at) '
        'VALUES (:p, :o, :a, :why, :ref, :by, :t)'),
        {'p': payment_id, 'o': order_id, 'a': owed['amount_rwf'], 'why': reason, 'ref': reference, 'by': admin_id,
         't': now})
    if owed['status'] == 'succeeded':  # a late second payment leaves the order paid by the first
        conn.execute(text("UPDATE orders SET payment_status = 'refunded' WHERE id = :o"), {'o': order_id})
    record_payment_event(conn, payment_id, 'refunded', now)
    notifications.refund_sent(conn, order['customer_id'], order_id, owed['amount_rwf'])
