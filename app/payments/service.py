"""Starting payments, applying their outcomes, and placing an order with one payment.

Order and payment status stay separate fields. This module is the only thing
that changes orders.payment_status:

    start            unpaid/failed -> pending
    success          pending -> paid          (cancelled order -> refund_pending)
    failure/timeout  pending -> failed        (order stays 'placed', so the customer can retry)
    cancel of a paid order -> refund_pending  (done in order_flow.move_order)

Outcomes are applied exactly once. A repeat of the same outcome changes nothing.
A different outcome after a final one is ignored and recorded as a conflict,
with one exception: a success that arrives after a timeout is real money, so it
is accepted. If another attempt is already active by then, the late payment is
marked refund_due instead, so an order is never charged twice without a trace.

Every function runs in the caller's transaction and raises before writing.
"""
import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from app import notifications, promos, wallet
from app.audit import record_payment_event
from app.auth import normalize_phone, text
from app.order_flow import OrderNotFound
from app.placement import place_order

OUTCOMES = ('succeeded', 'failed', 'timed_out')
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / 'config' / 'payments.json'
ENV_CONFIG_PATH = 'KE_PAYMENTS_CONFIG'


class PaymentStateError(ValueError):
    """The payment or order is not in a state that allows this."""


@dataclass(frozen=True)
class PaymentsConfig:
    payment_timeout_seconds: int

    def __post_init__(self):
        value = self.payment_timeout_seconds
        if type(value) is not int or value < 1:
            raise ValueError(f'payment_timeout_seconds must be a whole number of at least 1, got {value!r}')


def load_payments_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or set(data) != {'payment_timeout_seconds'}:
        raise ValueError(f'{path}: keys must be exactly ["payment_timeout_seconds"]')
    return PaymentsConfig(**data)


def _event(conn, payment_id, event, now):
    record_payment_event(conn, payment_id, event, now)


def _payment_dict(row, created):
    return {'id': row['id'], 'order_id': row['order_id'], 'status': row['status'],
            'amount_rwf': row['amount_rwf'], 'provider_ref': row['provider_ref'],
            'payer_phone': row['payer_phone'], 'created': created}


_COLUMNS = 'id, order_id, status, amount_rwf, provider_ref, payer_phone'


def _active_payment(conn, order_id):
    return conn.execute(text(
        f"SELECT {_COLUMNS} FROM payments WHERE order_id = :o AND status IN ('pending','succeeded')"),
        {'o': order_id}).mappings().first()


def start_payment(conn, provider, customer_id, order_id, payer_phone, now):
    """Ask the provider to collect the order total. Safe to call twice: an active
    payment is returned as it is, without a second charge."""
    payer = normalize_phone(payer_phone)
    order = conn.execute(text('SELECT customer_id, status, payment_status, total_rwf FROM orders '
                              'WHERE id = :o FOR UPDATE'), {'o': order_id}).mappings().first()
    if order is None or order['customer_id'] != customer_id:
        raise OrderNotFound('Order not found')
    active = _active_payment(conn, order_id)
    if active:
        return _payment_dict(active, False)
    if order['status'] != 'placed':
        raise PaymentStateError('This order can no longer be paid')
    _reclaim_promo(conn, order_id, order['payment_status'])
    payment_id = str(uuid.uuid4())
    provider_ref = provider.charge(payer, order['total_rwf'], payment_id)
    conn.execute(text(
        'INSERT INTO payments (id, order_id, provider, provider_ref, payer_phone, amount_rwf, status, '
        "created_at, updated_at) VALUES (:id, :o, :prov, :ref, :payer, :amount, 'pending', :t, :t)"),
        {'id': payment_id, 'o': order_id, 'prov': provider.name, 'ref': provider_ref, 'payer': payer,
         'amount': order['total_rwf'], 't': now})
    conn.execute(text("UPDATE orders SET payment_status = 'pending' WHERE id = :o"), {'o': order_id})
    _event(conn, payment_id, 'started', now)
    return {'id': payment_id, 'order_id': order_id, 'status': 'pending', 'amount_rwf': order['total_rwf'],
            'provider_ref': provider_ref, 'payer_phone': payer, 'created': True}


def pay_with_wallet(conn, customer_id, order_id, now):
    """Pay the order total from the customer's wallet, in this one transaction: lock the order, take the money (raises
    wallet.InsufficientFunds, with nothing written, when there is not enough), record a 'wallet' payment and mark it
    succeeded like any other. Safe to call twice: an order already paid this way returns that payment, and the money is
    taken once. An order with a mobile money payment under way cannot also be paid from the wallet."""
    order = conn.execute(text('SELECT customer_id, status, total_rwf FROM orders WHERE id = :o FOR UPDATE'),
                         {'o': order_id}).mappings().first()
    if order is None or order['customer_id'] != customer_id:
        raise OrderNotFound('Order not found')
    active = _active_payment(conn, order_id)
    if active:
        if conn.execute(text('SELECT provider FROM payments WHERE id = :p'), {'p': active['id']}).scalar() == 'wallet' \
                and active['status'] == 'succeeded':
            return _payment_dict(active, False)
        raise PaymentStateError('A payment for this order is already under way')
    if order['status'] != 'placed':
        raise PaymentStateError('This order can no longer be paid')
    _reclaim_promo(conn, order_id, conn.execute(text('SELECT payment_status FROM orders WHERE id = :o'),
                                                {'o': order_id}).scalar())
    if not wallet.debit(conn, customer_id, 'order_payment', order['total_rwf'], order_id):
        raise PaymentStateError('This order was already paid from the wallet')
    payment_id = str(uuid.uuid4())
    payer = conn.execute(text('SELECT phone FROM users WHERE id = :u'), {'u': customer_id}).scalar()
    conn.execute(text(
        'INSERT INTO payments (id, order_id, provider, provider_ref, payer_phone, amount_rwf, status, created_at, '
        "updated_at) VALUES (:id, :o, 'wallet', :ref, :payer, :amount, 'pending', :t, :t)"),
        {'id': payment_id, 'o': order_id, 'ref': 'wallet:' + order_id, 'payer': payer,
         'amount': order['total_rwf'], 't': now})
    conn.execute(text("UPDATE orders SET payment_status = 'pending' WHERE id = :o"), {'o': order_id})
    _event(conn, payment_id, 'started', now)
    apply_outcome(conn, payment_id, 'succeeded', now)
    return _payment_dict(conn.execute(text(f'SELECT {_COLUMNS} FROM payments WHERE id = :p'),
                                      {'p': payment_id}).mappings().one(), True)


def _reclaim_promo(conn, order_id, payment_status):
    """A failed payment gave the order's promo code use back (app/promos.py): paying again takes it again, or is
    refused when someone else has taken it meanwhile."""
    if payment_status == 'failed':
        try:
            promos.reclaim(conn, order_id)
        except promos.PromoError as exc:
            raise PaymentStateError(str(exc))


def apply_outcome(conn, payment_id, outcome, now):
    """Record what the provider reported. Returns {'payment_id', 'status', 'applied'}."""
    if outcome not in OUTCOMES:
        raise ValueError(f'Outcome must be one of {OUTCOMES}')
    order_id = conn.execute(text('SELECT order_id FROM payments WHERE id = :p'), {'p': payment_id}).scalar()
    if order_id is None:
        raise PaymentStateError('No such payment')
    # Same lock order everywhere: the order first, then its payment.
    order = conn.execute(text('SELECT status, payment_status FROM orders WHERE id = :o FOR UPDATE'),
                         {'o': order_id}).mappings().one()
    current = conn.execute(text('SELECT status FROM payments WHERE id = :p FOR UPDATE'),
                           {'p': payment_id}).scalar()

    def result(status, applied):
        return {'payment_id': payment_id, 'status': status, 'applied': applied}

    def set_payment(status):
        conn.execute(text('UPDATE payments SET status = :s, updated_at = :t WHERE id = :p'),
                     {'s': status, 't': now, 'p': payment_id})

    if current == outcome:
        _event(conn, payment_id, 'duplicate', now)
        return result(current, False)
    reopening = current == 'timed_out' and outcome == 'succeeded'
    if current != 'pending' and not reopening:
        _event(conn, payment_id, f'conflict:{outcome}', now)
        return result(current, False)

    if outcome != 'succeeded':
        set_payment(outcome)
        if order['payment_status'] == 'pending':
            conn.execute(text("UPDATE orders SET payment_status = 'failed' WHERE id = :o"), {'o': order_id})
            if order['status'] != 'cancelled':  # nothing to try again on an order the customer cancelled
                notifications.payment_failed(conn, order_id)
        _event(conn, payment_id, outcome, now)
        return result(outcome, True)

    if reopening and conn.execute(text(
            "SELECT 1 FROM payments WHERE order_id = :o AND id <> :p AND status IN ('pending','succeeded')"),
            {'o': order_id, 'p': payment_id}).first():
        set_payment('refund_due')  # money taken, but another attempt is already active
        _event(conn, payment_id, 'refund_due', now)
        return result('refund_due', True)
    set_payment('succeeded')
    new_status = 'refund_pending' if order['status'] == 'cancelled' else 'paid'
    conn.execute(text('UPDATE orders SET payment_status = :s WHERE id = :o'), {'s': new_status, 'o': order_id})
    if new_status == 'paid':
        notifications.order_paid(conn, order_id)
    _event(conn, payment_id, 'succeeded', now)
    return result('succeeded', True)


def stale_payment_ids(conn, now, cfg):
    """Ids of payments still pending after the configured wait, oldest first."""
    from datetime import timedelta
    cutoff = now - timedelta(seconds=cfg.payment_timeout_seconds)
    return conn.execute(text("SELECT id FROM payments WHERE status = 'pending' AND created_at <= :c "
                             'ORDER BY seq'), {'c': cutoff}).scalars().all()


def expire_stale_payments(conn, now, cfg):
    """Time out payments still pending after the configured wait. Returns their ids.

    All in the caller's transaction. The scheduled job (app/sweep.py) uses one transaction per payment."""
    return [pid for pid in stale_payment_ids(conn, now, cfg) if apply_outcome(conn, pid, 'timed_out', now)['applied']]


def place_and_pay(conn, provider, customer_id, restaurant_id, items, address, distance_m, tip_rwf, key,
                  cfg, payer_phone, now, dropoff=None, min_order_rwf=0, max_tip_rwf=None, distance_method='straight',
                  promo_code=None, closed=None, quoted_total_rwf=None):
    """Place an order and start its payment as one idempotent request.
    closed, quoted_total_rwf: see placement.place_order.

    The same request sent twice (same customer and Idempotency-Key) returns the
    same order and the same payment: one order, one payment, one charge. A
    changed request under the same key is refused. Retrying after a failed
    payment returns that failed payment; paying again is a separate, explicit
    start_payment call.
    """
    payer = normalize_phone(payer_phone)  # refuse a bad number before anything is written
    order = place_order(conn, customer_id, restaurant_id, items, address, distance_m, tip_rwf, key, cfg,
                        dropoff=dropoff, min_order_rwf=min_order_rwf, max_tip_rwf=max_tip_rwf,
                        distance_method=distance_method, promo_code=promo_code, now=now, closed=closed,
                        quoted_total_rwf=quoted_total_rwf)
    first = conn.execute(text(f'SELECT {_COLUMNS} FROM payments WHERE order_id = :o ORDER BY seq LIMIT 1'),
                         {'o': order['id']}).mappings().first()
    if first is None:
        payment = start_payment(conn, provider, customer_id, order['id'], payer, now)
    else:
        if first['payer_phone'] != payer:
            raise ValueError('Idempotency key reused for different order')
        latest = _active_payment(conn, order['id']) or conn.execute(text(
            f'SELECT {_COLUMNS} FROM payments WHERE order_id = :o ORDER BY seq DESC LIMIT 1'),
            {'o': order['id']}).mappings().one()
        payment = _payment_dict(latest, False)
    fresh = conn.execute(text('SELECT * FROM orders WHERE id = :o'), {'o': order['id']}).mappings().one()
    return {'order': dict(fresh), 'payment': payment}
