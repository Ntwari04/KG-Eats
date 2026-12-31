"""A customer deleting their own account.

Decided 30 Dec 2026: orders and payments are kept for the books, payouts and refunds, with everything that says who
the customer was removed; the rest is erased. Only customers can do this themselves: couriers, restaurant owners and
admins have payouts and documents a person must check. The sign-in trail is append-only and is purged by age, as for
everyone.
"""
from sqlalchemy import text

from app import audit

NOT_A_CUSTOMER = 'This account cannot be deleted here. Please contact Kigali Eats.'
# (reason shown to the customer, query that finds it)
BLOCKERS = (
    ('an order is still on its way',
     "SELECT 1 FROM orders WHERE customer_id = :u AND status NOT IN ('delivered','cancelled')"),
    ('a refund is still owed to you',
     "SELECT 1 FROM orders o LEFT JOIN payments p ON p.order_id = o.id WHERE o.customer_id = :u AND "
     "(o.payment_status = 'refund_pending' OR (p.status = 'refund_due' "
     "AND NOT EXISTS (SELECT 1 FROM refunds r WHERE r.payment_id = p.id)))"),
    ('a payment is still being processed',
     "SELECT 1 FROM orders o JOIN payments p ON p.order_id = o.id WHERE o.customer_id = :u AND p.status = 'pending' "
     "UNION ALL SELECT 1 FROM wallet_top_ups WHERE user_id = :u AND status = 'pending'"),
    ('your wallet still holds money', 'SELECT 1 FROM wallet_accounts WHERE user_id = :u AND balance_rwf > 0'),
)
ERASE = ('customer_addresses WHERE user_id', 'customer_favorites WHERE user_id',
         'favourite_restaurants WHERE customer_id', 'notifications WHERE user_id', 'push_subscriptions WHERE user_id',
         'device_tokens WHERE user_id',
         'wallet_accounts WHERE user_id', 'email_codes WHERE user_id')
ANONYMISE = (
    "UPDATE payments SET payer_phone = NULL WHERE order_id IN (SELECT id FROM orders WHERE customer_id = :u)",
    "UPDATE wallet_top_ups SET payer_phone = NULL WHERE user_id = :u",
    "UPDATE order_items SET note = '' WHERE order_id IN (SELECT id FROM orders WHERE customer_id = :u)",
    "UPDATE order_reviews SET comment = NULL WHERE user_id = :u",
    "UPDATE orders SET address = 'Removed', customer_name = 'Deleted customer', delivery_instructions = '', "
    "dropoff_lat = NULL, dropoff_lng = NULL WHERE customer_id = :u",
    "UPDATE users SET phone = NULL, full_name = NULL, email = NULL, date_of_birth = NULL, gender = NULL, "
    "whatsapp_phone = NULL, preferred_payer_phone = NULL, email_verified_at = NULL, language = 'en', "
    "session_generation = session_generation + 1 WHERE id = :u",
)


class Blocked(Exception):
    def __init__(self, reasons):
        super().__init__(', '.join(reasons))
        self.reasons = reasons


def blockers(conn, user_id):
    """Why this account cannot be deleted right now; empty when it can. NOT_A_CUSTOMER stands alone."""
    staff_must_check = conn.execute(text(
        "SELECT 1 FROM users WHERE id = :u AND (role <> 'customer' "
        "OR EXISTS (SELECT 1 FROM couriers WHERE user_id = :u) "
        "OR EXISTS (SELECT 1 FROM restaurant_applications WHERE user_id = :u))"), {'u': user_id}).first()
    if staff_must_check:
        return [NOT_A_CUSTOMER]
    return [reason for reason, query in BLOCKERS if conn.execute(text(query), {'u': user_id}).first()]


def delete(conn, user_id, now):
    """Remove who this customer was. Raises Blocked, changing nothing, while something is unfinished."""
    # the row lock makes a second request, or an order being placed, wait for this one
    phone = conn.execute(text('SELECT phone FROM users WHERE id = :u FOR UPDATE'), {'u': user_id}).scalar()
    reasons = blockers(conn, user_id)
    if reasons:
        raise Blocked(reasons)
    audit.record_auth_event(conn, 'account_deleted', phone, user_id, now)
    conn.execute(text('DELETE FROM auth_codes WHERE phone = :p'), {'p': phone})
    for target in ERASE:
        conn.execute(text(f'DELETE FROM {target} = :u'), {'u': user_id})
    for statement in ANONYMISE:
        conn.execute(text(statement), {'u': user_id})
