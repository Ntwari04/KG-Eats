"""Courier claim on Postgres: one atomic conditional UPDATE, exactly one winner.

The UPDATE both checks and changes the row in one statement. Postgres locks the
order row for that statement, so couriers claiming the same order at the same
moment queue behind the first; each later one re-checks the condition after the
first commits, finds the order already taken, and updates nothing.

A courier holds one job at a time (version 1 has no batching): a partial unique
index on orders makes the database refuse a second active job, so two claims by the
same courier at the same instant cannot both succeed.

claim_order runs inside the caller's transaction, so the assignment and its
audit event commit or roll back together.
"""
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.audit import record_order_event
from app.kyc import list_offers, may_take_offers

COURIER_ROLE = 'courier'


class ClaimUnavailable(ValueError):
    """The order is unknown, not ready, or already claimed."""


class NotOffered(ClaimUnavailable):
    """The order is open, but it is still going to couriers near the restaurant first and this courier is not one of them."""


class CourierOffline(ClaimUnavailable):
    """The courier is offline; they go online before they take an order."""


class CourierBusy(ClaimUnavailable):
    """The courier already has a delivery underway; finish it before taking another."""


def claim_order(conn, courier_id, order_id, now=None, radius_m=None, widen_minutes=None):
    """Assign `order_id` to `courier_id` if it is ready, paid and unclaimed.

    With `now` and `radius_m` (the offer window, as kyc.list_offers applies it) the courier may only claim an order that
    is offered to them: near the restaurant, or open to everyone after `widen_minutes`. Without them any online courier
    may claim, as before. The window is checked first; the claim itself is still the one atomic UPDATE below.

    `conn` is a SQLAlchemy Connection with a transaction open. Raises
    PermissionError if the actor is not an approved courier, CourierBusy if they already hold a job,
    ClaimUnavailable if the claim lost or the order cannot be claimed.
    """
    role = conn.execute(text('SELECT role FROM users WHERE id = :id'),
                        {'id': courier_id}).scalar()
    if role != COURIER_ROLE:
        raise PermissionError('Role not permitted')
    # Shared lock: waits while an admin is suspending this courier, and makes a
    # suspension wait for this claim, so no job is left with a suspended courier.
    row = conn.execute(text('SELECT status, online FROM couriers WHERE user_id = :id FOR SHARE'),
                       {'id': courier_id}).one_or_none()
    if row is None or not may_take_offers(row.status):
        raise PermissionError('Courier not approved')
    if not row.online:
        raise CourierOffline('Go online before taking an order')
    if now is not None and radius_m is not None and order_id not in {
            o['order_id'] for o in list_offers(conn, courier_id, now, radius_m, widen_minutes)}:
        taken = conn.execute(text("SELECT 1 FROM orders WHERE id = :o AND status = 'ready' AND courier_id IS NULL "
                                  "AND payment_status = 'paid'"), {'o': order_id}).first()
        if taken is not None:  # open, but not to this courier yet
            raise NotOffered('That order is not offered to you yet')
        raise ClaimUnavailable('Delivery unavailable or already claimed')
    try:
        with conn.begin_nested():  # a refusal must not abort the caller's transaction
            claimed = conn.execute(text(
                "UPDATE orders SET courier_id = :courier "
                "WHERE id = :order AND status = 'ready' AND payment_status = 'paid' AND courier_id IS NULL"),
                {'courier': courier_id, 'order': order_id}).rowcount
    except IntegrityError as exc:
        if 'ux_orders_one_active_job_per_courier' not in str(exc):
            raise
        raise CourierBusy('Finish your current delivery before taking another') from None
    if claimed != 1:
        raise ClaimUnavailable('Delivery unavailable or already claimed')
    record_order_event(conn, order_id, courier_id, 'courier_assigned')
