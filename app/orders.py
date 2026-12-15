"""Order state machine: which moves are legal, and which role may make each.

Pure rules, no database. Callers still check that the actor is the right
restaurant owner or the assigned courier for this order; this module only says
which role may make which move.

States: placed, accepted, preparing, ready, picked_up, delivered, plus
cancelled. Payment status is a separate field and is not part of this machine.

Cancellation is allowed only from 'placed' (before the restaurant accepts), by
the customer (cancel) or the restaurant (reject). The lab had no cancel move;
this is the narrowest rule and is open for the team to confirm.
"""

STATUSES = ('placed', 'accepted', 'preparing', 'ready', 'picked_up', 'delivered', 'cancelled')
ROLES = ('customer', 'restaurant', 'courier', 'admin')

# (from, to) -> roles allowed to make the move. Anything not listed is illegal.
TRANSITIONS = {
    ('placed', 'accepted'): frozenset({'restaurant'}),
    ('accepted', 'preparing'): frozenset({'restaurant'}),
    ('preparing', 'ready'): frozenset({'restaurant'}),
    ('ready', 'picked_up'): frozenset({'courier'}),
    ('picked_up', 'delivered'): frozenset({'courier'}),
    ('placed', 'cancelled'): frozenset({'customer', 'restaurant'}),
}


class InvalidTransition(ValueError):
    """The move does not exist from the order's current state."""


class RoleNotAllowed(PermissionError):
    """The move exists, but not for this role."""


def _check(value, allowed, name):
    if value not in allowed:
        raise ValueError(f'Unknown {name}: {value!r}')


def can_transition(current, target, role):
    _check(current, STATUSES, 'status')
    _check(target, STATUSES, 'status')
    _check(role, ROLES, 'role')
    return role in TRANSITIONS.get((current, target), ())


def require_transition(current, target, role):
    """Raise unless `role` may move an order from `current` to `target`.

    A move that does not exist is reported before the role is considered, so
    the answer for an illegal move is the same for everyone.
    """
    _check(current, STATUSES, 'status')
    _check(target, STATUSES, 'status')
    _check(role, ROLES, 'role')
    roles = TRANSITIONS.get((current, target))
    if roles is None:
        raise InvalidTransition(f'Cannot move an order from {current} to {target}')
    if role not in roles:
        raise RoleNotAllowed(f'Role {role} may not move an order from {current} to {target}')


def allowed_next(current, role):
    """Statuses `role` may move an order to from `current`, in state order."""
    _check(current, STATUSES, 'status')
    _check(role, ROLES, 'role')
    return [to for to in STATUSES if role in TRANSITIONS.get((current, to), ())]


def is_terminal(status):
    _check(status, STATUSES, 'status')
    return not any(frm == status for frm, _ in TRANSITIONS)
