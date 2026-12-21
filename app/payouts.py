"""Paying restaurants and couriers what they earned (table payouts, migration 0026).

    owed = earned - paid - pending

Earned counts orders that are delivered and paid: a restaurant earns the food subtotal less its commission, a courier
their pay plus the tip. An admin presses Pay; the whole amount owed is written as a pending payout and sent through
the PaymentProvider's disburse(). The provider's answer marks it paid or failed. A failed payout is owed again, so it
can simply be paid again.

At most one pending payout per payee: the payee's row is locked while the amount is worked out, and a unique index
backs that up, so a double press or two admins at once cannot send the money twice. Money is whole RWF throughout.

Every function runs in the caller's transaction.
"""
import uuid

from app import notifications
from app.auth import text
from app.payments.provider import ProviderError

KINDS = ('restaurant', 'courier')
OUTCOMES = ('paid', 'failed')
REASON_MAX = 300


class PayoutStateError(ValueError):
    """Nothing to pay, a payout already on its way, or an outcome that does not fit."""


class PayeeNotFound(LookupError):
    """No such restaurant or courier."""


# what each kind of payee earned, from delivered and paid orders only
_EARNED = {
    'restaurant': "SELECT COALESCE(SUM(o.subtotal_rwf - o.commission_rwf), 0) FROM orders o "
                  "WHERE o.restaurant_id = :i AND o.status = 'delivered' AND o.payment_status = 'paid'",
    'courier': "SELECT COALESCE(SUM(o.courier_pay_rwf + o.tip_rwf), 0) FROM orders o "
               "WHERE o.courier_id = :i AND o.status = 'delivered' AND o.payment_status = 'paid'",
}
_COLUMN = {'restaurant': 'restaurant_id', 'courier': 'courier_id'}
_PAYEES = {
    'restaurant': 'SELECT r.id, r.name, COALESCE(r.payout_phone, u.phone) AS phone FROM restaurants r '
                  'JOIN users u ON u.id = r.owner_id',
    'courier': 'SELECT c.user_id AS id, c.full_name AS name, c.payout_phone AS phone FROM couriers c',
}
_PAYOUT_COLUMNS = ('p.id, p.payee_kind, p.restaurant_id, p.courier_id, p.payee_phone, p.amount_rwf, p.status, '
                   'p.provider_ref, p.failure_reason, p.created_at, p.settled_at')


def _require_admin(conn, admin_id):
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': admin_id}).scalar() != 'admin':
        raise PermissionError('Admin only')


def _kind(kind):
    if kind not in KINDS:
        raise ValueError(f'Payee kind must be one of: {", ".join(KINDS)}')
    return kind


def balance(conn, kind, payee_id):
    """{'earned_rwf', 'paid_rwf', 'pending_rwf', 'owed_rwf'} for one payee."""
    earned = conn.execute(text(_EARNED[_kind(kind)]), {'i': payee_id}).scalar()
    paid, pending = conn.execute(text(
        f"SELECT COALESCE(SUM(amount_rwf) FILTER (WHERE status = 'paid'), 0), "
        f"COALESCE(SUM(amount_rwf) FILTER (WHERE status = 'pending'), 0) FROM payouts "
        f"WHERE payee_kind = :k AND {_COLUMN[kind]} = :i"), {'k': kind, 'i': payee_id}).one()
    return {'earned_rwf': earned, 'paid_rwf': paid, 'pending_rwf': pending, 'owed_rwf': earned - paid - pending}


def _history(conn, kind, payee_ids, limit):
    if not payee_ids:
        return []
    rows = conn.execute(text(
        f'SELECT {_PAYOUT_COLUMNS} FROM payouts p WHERE p.payee_kind = :k AND p.{_COLUMN[kind]} = ANY(:i) '
        'ORDER BY p.created_at DESC, p.id DESC LIMIT :n'), {'k': kind, 'i': list(payee_ids), 'n': limit}).mappings()
    return [dict(r, id=str(r['id'])) for r in rows]


def balances(conn, admin_id):
    """Every restaurant and courier who has earned anything, with what they are owed, most owed first. Admin only."""
    _require_admin(conn, admin_id)
    out = {}
    for kind in KINDS:
        rows = []
        for payee in conn.execute(text(_PAYEES[kind] + ' ORDER BY 2, 1')).mappings():
            figures = balance(conn, kind, payee['id'])
            if figures['earned_rwf'] or figures['paid_rwf'] or figures['pending_rwf']:
                rows.append({**payee, **figures, 'kind': kind})
        out[kind] = sorted(rows, key=lambda r: (-r['owed_rwf'], r['name'] or '', r['id']))
    return out


def recent(conn, admin_id, limit=30):
    """The latest payouts of everyone, newest first, with the payee's name. Admin only."""
    _require_admin(conn, admin_id)
    rows = conn.execute(text(
        f'SELECT {_PAYOUT_COLUMNS}, COALESCE(r.name, c.full_name) AS payee_name FROM payouts p '
        'LEFT JOIN restaurants r ON r.id = p.restaurant_id LEFT JOIN couriers c ON c.user_id = p.courier_id '
        'ORDER BY p.created_at DESC, p.id DESC LIMIT :n'), {'n': limit}).mappings()
    return [dict(r, id=str(r['id'])) for r in rows]


def restaurant_statement(conn, owner_id, limit=50):
    """For an owner: each of their restaurants' balance, and their payouts, newest first."""
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar() != 'restaurant':
        raise PermissionError('Restaurant owners only')
    shops = conn.execute(text(_PAYEES['restaurant'] + ' WHERE r.owner_id = :o ORDER BY r.name, r.id'),
                         {'o': owner_id}).mappings().all()
    rows = [{**s, **balance(conn, 'restaurant', s['id'])} for s in shops]
    totals = {key: sum(r[key] for r in rows) for key in ('earned_rwf', 'paid_rwf', 'pending_rwf', 'owed_rwf')}
    return {'restaurants': rows, 'totals': totals,
            'payouts': _history(conn, 'restaurant', [s['id'] for s in shops], limit)}


def courier_statement(conn, courier_id, limit=50):
    """For a courier: their balance and their payouts, newest first."""
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': courier_id}).scalar() != 'courier':
        raise PermissionError('Couriers only')
    phone = conn.execute(text('SELECT payout_phone FROM couriers WHERE user_id = :i'), {'i': courier_id}).scalar()
    return {**balance(conn, 'courier', courier_id), 'phone': phone,
            'payouts': _history(conn, 'courier', [courier_id], limit)}


def pay(conn, provider, admin_id, kind, payee_id, now):
    """Send a payee everything they are owed. Returns the payout; its status is 'failed' if the provider refused,
    and the money is then still owed."""
    _require_admin(conn, admin_id)
    kind = _kind(kind)
    table, key = ('restaurants', 'id') if kind == 'restaurant' else ('couriers', 'user_id')
    if conn.execute(text(f'SELECT 1 FROM {table} WHERE {key} = :i FOR UPDATE'), {'i': payee_id}).first() is None:
        raise PayeeNotFound(f'No such {kind}')
    payee = conn.execute(text(_PAYEES[kind] + f' WHERE {"r.id" if kind == "restaurant" else "c.user_id"} = :i'),
                         {'i': payee_id}).mappings().one()
    figures = balance(conn, kind, payee_id)
    if figures['pending_rwf']:
        raise PayoutStateError('A payout to them is already on its way. Wait for it to be confirmed or to fail.')
    if figures['owed_rwf'] <= 0:
        raise PayoutStateError('Nothing is owed to them right now.')
    if not payee['phone']:
        raise PayoutStateError('There is no mobile-money number to send it to.')
    amount = figures['owed_rwf']
    payout_id = str(conn.execute(text(
        f'INSERT INTO payouts (payee_kind, {_COLUMN[kind]}, payee_phone, amount_rwf, status, provider, created_by, '
        "created_at) VALUES (:k, :i, :p, :a, 'pending', :v, :b, :t) RETURNING id"),
        {'k': kind, 'i': payee_id, 'p': payee['phone'], 'a': amount, 'v': provider.name, 'b': admin_id,
         't': now}).scalar())
    try:
        ref = provider.disburse(payee['phone'], amount, payout_id)
    except ProviderError as exc:
        conn.execute(text("UPDATE payouts SET status = 'failed', settled_at = :t, failure_reason = :r WHERE id = :i"),
                     {'t': now, 'r': str(exc)[:REASON_MAX], 'i': payout_id})
        failed = get(conn, payout_id)
        notifications.payout_settled(conn, failed)
        return failed
    conn.execute(text('UPDATE payouts SET provider_ref = :r WHERE id = :i'), {'r': ref, 'i': payout_id})
    return get(conn, payout_id)


def _uuid(value):
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def get(conn, payout_id):
    payout_id = _uuid(payout_id)
    if payout_id is None:
        return None
    row = conn.execute(text(f'SELECT {_PAYOUT_COLUMNS} FROM payouts p WHERE p.id = CAST(:i AS uuid)'),
                       {'i': payout_id}).mappings().first()
    return None if row is None else dict(row, id=str(row['id']))


def apply_outcome(conn, payout_id, outcome, now, reason=None):
    """The provider's answer: 'paid' or 'failed'. The same answer twice changes nothing; a different answer after
    the first is refused."""
    if outcome not in OUTCOMES:
        raise ValueError(f'Outcome must be one of: {", ".join(OUTCOMES)}')
    payout_id = _uuid(payout_id)
    if payout_id is None:
        raise PayeeNotFound('No such payout')
    row = conn.execute(text('SELECT status FROM payouts WHERE id = CAST(:i AS uuid) FOR UPDATE'),
                       {'i': payout_id}).first()
    if row is None:
        raise PayeeNotFound('No such payout')
    if row[0] == outcome:
        return get(conn, payout_id)
    if row[0] != 'pending':
        raise PayoutStateError(f'This payout is already {row[0]}.')
    conn.execute(text('UPDATE payouts SET status = :s, settled_at = :t, failure_reason = :r WHERE id = CAST(:i AS uuid)'),
                 {'s': outcome, 't': now, 'r': (reason or None) if outcome == 'failed' else None, 'i': payout_id})
    settled = get(conn, payout_id)
    notifications.payout_settled(conn, settled)
    return settled
