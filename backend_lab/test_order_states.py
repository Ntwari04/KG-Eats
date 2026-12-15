"""Tests for app/orders.py: the order state machine (no database).

Also checks the new machine agrees with the lab's service.transition for every
move the lab supports.
"""
import itertools
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import orders  # noqa: E402
from app.orders import InvalidTransition, RoleNotAllowed  # noqa: E402

STATUSES = ['placed', 'accepted', 'preparing', 'ready', 'picked_up', 'delivered', 'cancelled']

# Every legal move and who may make it. Anything not listed must be rejected.
LEGAL = {
    ('placed', 'accepted'): {'restaurant'},
    ('accepted', 'preparing'): {'restaurant'},
    ('preparing', 'ready'): {'restaurant'},
    ('ready', 'picked_up'): {'courier'},
    ('picked_up', 'delivered'): {'courier'},
    ('placed', 'cancelled'): {'customer', 'restaurant'},
}
ROLES = ['customer', 'restaurant', 'courier', 'admin']


class StateMachineTests(unittest.TestCase):
    def test_statuses_match_the_plan(self):
        self.assertEqual(list(orders.STATUSES), STATUSES)

    def test_every_pair_of_states(self):
        for frm, to in itertools.product(STATUSES, STATUSES):
            for role in ROLES:
                expected = role in LEGAL.get((frm, to), set())
                with self.subTest(frm=frm, to=to, role=role):
                    self.assertEqual(orders.can_transition(frm, to, role), expected)

    def test_ready_to_placed_is_rejected(self):
        with self.assertRaises(InvalidTransition):
            orders.require_transition('ready', 'placed', 'restaurant')

    def test_no_skipping_steps(self):
        for frm, to in [('placed', 'preparing'), ('placed', 'ready'), ('accepted', 'ready'),
                        ('preparing', 'picked_up'), ('ready', 'delivered'), ('placed', 'delivered')]:
            with self.subTest(frm=frm, to=to), self.assertRaises(InvalidTransition):
                orders.require_transition(frm, to, 'restaurant')

    def test_no_going_backwards(self):
        order = ['placed', 'accepted', 'preparing', 'ready', 'picked_up', 'delivered']
        for i, later in enumerate(order):
            for earlier in order[:i]:
                with self.subTest(frm=later, to=earlier), self.assertRaises(InvalidTransition):
                    orders.require_transition(later, earlier, 'restaurant')

    def test_no_self_transitions(self):
        for status in STATUSES:
            with self.subTest(status=status), self.assertRaises(InvalidTransition):
                orders.require_transition(status, status, 'restaurant')

    def test_terminal_states_have_no_exit(self):
        for status in ('delivered', 'cancelled'):
            self.assertTrue(orders.is_terminal(status))
            for role in ROLES:
                self.assertEqual(orders.allowed_next(status, role), [])
        for status in STATUSES[:-2]:
            self.assertFalse(orders.is_terminal(status))

    def test_cancel_only_before_the_restaurant_accepts(self):
        for status in STATUSES:
            can = orders.can_transition(status, 'cancelled', 'customer')
            self.assertEqual(can, status == 'placed', status)

    def test_wrong_role_is_a_permission_error_not_an_invalid_move(self):
        with self.assertRaises(RoleNotAllowed):
            orders.require_transition('placed', 'accepted', 'customer')
        with self.assertRaises(PermissionError):
            orders.require_transition('ready', 'picked_up', 'restaurant')
        self.assertTrue(issubclass(InvalidTransition, ValueError))

    def test_illegal_move_is_reported_before_role(self):
        # Matches the lab: a move that does not exist is a ValueError for anyone.
        with self.assertRaises(InvalidTransition):
            orders.require_transition('delivered', 'placed', 'customer')

    def test_allowed_next(self):
        self.assertEqual(orders.allowed_next('placed', 'restaurant'), ['accepted', 'cancelled'])
        self.assertEqual(orders.allowed_next('placed', 'customer'), ['cancelled'])
        self.assertEqual(orders.allowed_next('ready', 'courier'), ['picked_up'])
        self.assertEqual(orders.allowed_next('ready', 'restaurant'), [])

    def test_unknown_values_are_rejected(self):
        for args in [('nope', 'accepted', 'restaurant'), ('placed', 'nope', 'restaurant'),
                     ('placed', 'accepted', 'wizard'), (None, 'accepted', 'restaurant'),
                     ('placed', 'accepted', None)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                orders.can_transition(*args)

    def test_payment_status_is_not_part_of_order_status(self):
        for payment in ('unpaid', 'pending', 'paid', 'failed', 'refunded'):
            self.assertNotIn(payment, orders.STATUSES)


class LabParityTests(unittest.TestCase):
    """The lab's transition() and the new machine accept and reject the same moves."""

    def test_same_decisions_as_the_lab(self):
        from service import connect, seed, create_order, transition
        db = connect()
        self.addCleanup(db.close)
        seed(db)
        lab_actor = {'restaurant': 'owner-1', 'courier': 'courier-1'}
        n = 0
        for frm, to in itertools.product(STATUSES, STATUSES):
            if to == 'cancelled':
                continue  # the lab has no cancel move yet
            n += 1
            order = create_order(db, 'customer-1', 'r1', [{'item_id': 'm1', 'quantity': 1}],
                                 'Demo Kigali address', f'parity-{n:04d}')
            db.execute("UPDATE orders SET status=?, courier_id='courier-1' WHERE id=?",
                       (frm, order['id']))
            roles = LEGAL.get((frm, to))
            with self.subTest(frm=frm, to=to):
                if roles:
                    (role,) = roles
                    self.assertEqual(transition(db, lab_actor[role], order['id'], to)['status'], to)
                else:
                    for actor in lab_actor.values():
                        with self.assertRaises(ValueError):
                            transition(db, actor, order['id'], to)


if __name__ == '__main__':
    unittest.main()
