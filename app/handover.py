"""Pickup and delivery codes: proof that an order changed hands.

The restaurant sees the pickup code and the customer the delivery code; the courier is shown neither and has to be told
it, face to face, to mark the step done. Each step allows MAX_TRIES wrong codes, then only an admin can complete it.
A code is made the first time it is needed, so orders placed before this existed get one too.

Every function runs in the caller's transaction.
"""
import secrets

from app.auth import text

MAX_TRIES = 5
STEPS = {'picked_up': 'pickup', 'delivered': 'delivery'}  # target status -> the column prefix


class CodeRefused(Exception):
    """The step is not done. `locked` means no code will be accepted any more. A wrong try has been counted in the
    caller's transaction: catch this INSIDE that transaction, or the count is rolled back with it."""

    def __init__(self, message, locked=False):
        super().__init__(message)
        self.locked = locked


def _new_code():
    return f'{secrets.randbelow(10_000):04d}'


def codes(conn, order_id, lock=False):
    """The order's row, made now if it has none."""
    conn.execute(text('INSERT INTO order_handovers (order_id, pickup_code, delivery_code) VALUES (:o, :p, :d) '
                      'ON CONFLICT (order_id) DO NOTHING'), {'o': order_id, 'p': _new_code(), 'd': _new_code()})
    return conn.execute(text('SELECT * FROM order_handovers WHERE order_id = :o' + (' FOR UPDATE' if lock else '')),
                        {'o': order_id}).mappings().one()


def verify(conn, order_id, target, typed):
    """Return if `typed` is the code for this step, else raise CodeRefused. An empty entry costs no try."""
    step = STEPS[target]
    row = codes(conn, order_id, lock=True)
    if row[f'{step}_tries'] >= MAX_TRIES:
        raise CodeRefused('Too many wrong codes. Ask Kigali Eats to complete this step.', locked=True)
    typed = str(typed or '').strip()
    who = 'restaurant' if step == 'pickup' else 'customer'
    if not typed:
        raise CodeRefused(f'Enter the 4-digit code from the {who}.')
    if secrets.compare_digest(typed.encode(), row[f'{step}_code'].encode()):
        return
    conn.execute(text(f'UPDATE order_handovers SET {step}_tries = {step}_tries + 1 WHERE order_id = :o'),
                 {'o': order_id})
    left = MAX_TRIES - row[f'{step}_tries'] - 1
    if left == 0:
        raise CodeRefused('Too many wrong codes. Ask Kigali Eats to complete this step.', locked=True)
    raise CodeRefused(f'That code is not right. {left} {"try" if left == 1 else "tries"} left.')
