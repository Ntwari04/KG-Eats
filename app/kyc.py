"""Courier KYC: apply, admin review, suspension, and who may see offers.

Status moves (pure rules, first half of this file):
    (none) or rejected -> pending     the applicant submits
    pending            -> approved    admin approves
    pending            -> rejected    admin rejects, with a reason
    approved           -> suspended   admin suspends, with a reason
    suspended          -> approved    admin reinstates
Only an approved courier may see offers or claim an order.

Choices made here (open for the team to confirm):
- An applicant stays a customer while pending or rejected. Approval makes them
  a courier. A rejected applicant may apply again.
- A suspended courier gets no new offers and finishes any job already picked
  up. A job they claimed but have not picked up is released for someone else.
- An offer is a ready, unclaimed order. It shows the courier's pay and the
  distance, never the customer or the street address.

Every function runs inside the caller's transaction and raises before writing
anything, so a refused call leaves nothing behind.
"""
from datetime import timedelta

from app import notifications, tracking
from app.delivery import haversine_m
from app.audit import record_courier_event, record_order_event
from app.auth import normalize_phone, text

STATUSES = ('pending', 'approved', 'rejected', 'suspended')
VEHICLES = ('motorbike', 'bicycle', 'on_foot')
DOCUMENT_KINDS = ('id', 'licence', 'selfie')
ADMIN_ROLE = 'admin'

_MOVES = {
    ('rejected', 'pending'), ('pending', 'approved'), ('pending', 'rejected'),
    ('approved', 'suspended'), ('suspended', 'approved'),
}
_REASON_MAX = 300
_NAME_MIN, _NAME_MAX = 2, 100
_FILE_REF_MAX = 300


class KycStateError(ValueError):
    """The application is not in a state that allows this."""


class ApplicationNotFound(KycStateError):
    """Nobody with that id has applied. The API answers 404, like the screens."""


def required_documents(vehicle):
    """A motorbike needs ID, licence and selfie; a bicycle or walking, ID and selfie."""
    if vehicle not in VEHICLES:
        raise ValueError(f'Unknown vehicle: {vehicle!r}')
    return {'id', 'licence', 'selfie'} if vehicle == 'motorbike' else {'id', 'selfie'}


def can_move(current, target):
    for value in (current, target):
        if value not in STATUSES:
            raise ValueError(f'Unknown status: {value!r}')
    return (current, target) in _MOVES


def may_take_offers(status):
    return status == 'approved'


# --- database ------------------------------------------------------------------

def _role(conn, user_id):
    return conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': user_id}).scalar()


def _require_admin(conn, admin_id):
    if _role(conn, admin_id) != ADMIN_ROLE:
        raise PermissionError('Admin only')


def _clean_reason(reason, required):
    if reason is None or (isinstance(reason, str) and not reason.strip()):
        if required:
            raise ValueError('A reason is required')
        return None
    if not isinstance(reason, str) or len(reason.strip()) > _REASON_MAX:
        raise ValueError(f'Reason must be text of at most {_REASON_MAX} characters')
    return reason.strip()


def _validate_application(full_name, vehicle, payout_phone, documents):
    if not isinstance(full_name, str) or not _NAME_MIN <= len(full_name.strip()) <= _NAME_MAX:
        raise ValueError(f'Name must be {_NAME_MIN} to {_NAME_MAX} characters')
    needed = required_documents(vehicle)
    payout = normalize_phone(payout_phone)
    if not isinstance(documents, dict) or set(documents) != needed:
        raise ValueError(f'A {vehicle} application needs exactly: {", ".join(sorted(needed))}')
    for kind, ref in documents.items():
        if not isinstance(ref, str) or not ref.strip() or len(ref) > _FILE_REF_MAX:
            raise ValueError(f'Document {kind} needs a file reference')
    return full_name.strip(), payout


def submit_application(conn, user_id, full_name, vehicle, payout_phone, documents, now, require_uploads=False):
    """Apply to become a courier (or apply again after a rejection).

    documents maps each kind to a file reference. With require_uploads (the API and the screens)
    every reference must be a photo this person uploaded for that kind (app/documents.py); without
    it any text reference is kept, as the seed data and older tests use."""
    name, payout = _validate_application(full_name, vehicle, payout_phone, documents)
    if require_uploads:
        from app import documents as uploads  # imported here: documents.py imports this module
        uploads.check_refs(conn, user_id, documents)
    existing = conn.execute(text('SELECT status FROM couriers WHERE user_id = :i FOR UPDATE'),
                            {'i': user_id}).scalar()
    if existing is not None and not can_move(existing, 'pending'):
        raise KycStateError(f'You already have an application ({existing})')
    if _role(conn, user_id) != 'customer':
        raise PermissionError('Only customers can apply to deliver')
    params = {'u': user_id, 'n': name, 'v': vehicle, 'p': payout, 't': now}
    if existing is None:
        conn.execute(text(
            "INSERT INTO couriers (user_id, full_name, vehicle, payout_phone, status, submitted_at) "
            "VALUES (:u, :n, :v, :p, 'pending', :t)"), params)
    else:
        conn.execute(text(
            "UPDATE couriers SET full_name=:n, vehicle=:v, payout_phone=:p, status='pending', "
            "submitted_at=:t, decided_at=NULL, decided_by=NULL, decision_reason=NULL "
            "WHERE user_id=:u"), params)
        conn.execute(text('DELETE FROM courier_documents WHERE courier_id = :u'), {'u': user_id})
    for kind, ref in documents.items():
        conn.execute(text('INSERT INTO courier_documents (courier_id, kind, file_ref, uploaded_at) '
                          'VALUES (:u, :k, :r, :t)'), {'u': user_id, 'k': kind, 'r': ref.strip(), 't': now})
    _event(conn, user_id, user_id, 'submitted', None, now)
    return {'user_id': user_id, 'status': 'pending'}


def _documents(conn, user_id):
    rows = conn.execute(text('SELECT kind, file_ref FROM courier_documents WHERE courier_id = :i'),
                        {'i': user_id}).all()
    return {kind: ref for kind, ref in rows}


def get_application(conn, user_id):
    """The user's own application, or None. This is what the sign-up screen shows."""
    row = conn.execute(text(
        'SELECT user_id, full_name, vehicle, payout_phone, status, submitted_at, decided_at, decision_reason '
        'FROM couriers WHERE user_id = :i'), {'i': user_id}).mappings().first()
    if row is None:
        return None
    return {**row, 'documents': _documents(conn, user_id)}


def list_applications(conn, admin_id, status=None):
    """The review queue, oldest first. Admin only."""
    _require_admin(conn, admin_id)
    if status is not None and status not in STATUSES:
        raise ValueError(f'Unknown status: {status!r}')
    rows = conn.execute(text(
        'SELECT c.user_id, c.full_name, c.vehicle, c.payout_phone, u.phone, c.status, c.submitted_at, '
        'c.decided_at, c.decided_by, c.decision_reason FROM couriers c JOIN users u ON u.id = c.user_id '
        'WHERE (CAST(:s AS text) IS NULL OR c.status = :s) ORDER BY c.submitted_at, c.user_id'),
        {'s': status}).mappings().all()
    return [{**r, 'documents': _documents(conn, r['user_id'])} for r in rows]


def _event(conn, courier_id, actor_id, event, reason, now):
    record_courier_event(conn, courier_id, actor_id, event, reason, now)


def _decide(conn, admin_id, courier_id, source, target, event, reason, reason_required, now):
    _require_admin(conn, admin_id)
    reason = _clean_reason(reason, reason_required)
    current = conn.execute(text('SELECT status FROM couriers WHERE user_id = :i FOR UPDATE'),
                           {'i': courier_id}).scalar()
    if current is None:
        raise ApplicationNotFound('No such application')
    # Approve and reinstate both end 'approved', so each names its one starting status.
    if current != source or not can_move(current, target):
        raise KycStateError(f'This application is already {current}, so it cannot be changed to {target}.')
    conn.execute(text('UPDATE couriers SET status=:s, decided_at=:t, decided_by=:a, decision_reason=:r, '
                      'online = online AND :s = \'approved\', '
                      'online_changed_at = CASE WHEN online AND :s <> \'approved\' THEN :t ELSE online_changed_at END '
                      'WHERE user_id=:i'),
                 {'s': target, 't': now, 'a': admin_id, 'r': reason, 'i': courier_id})
    _event(conn, courier_id, admin_id, event, reason, now)
    notifications.courier_decided(conn, courier_id, target, reason)
    return {'user_id': courier_id, 'status': target}


def approve_courier(conn, admin_id, courier_id, reason=None, now=None):
    _require_admin(conn, admin_id)
    role = _role(conn, courier_id)
    waiting = conn.execute(text("SELECT 1 FROM couriers WHERE user_id = :i AND status = 'pending'"),
                           {'i': courier_id}).first()
    if waiting and role not in ('customer', 'courier'):
        raise KycStateError(f'This person now has a {role} account, so they cannot be approved as a courier. '
                            'Reject the application instead.')
    result = _decide(conn, admin_id, courier_id, 'pending', 'approved', 'approved', reason, False, now)
    conn.execute(text("UPDATE users SET role = 'courier' WHERE id = :i AND role = 'customer'"),
                 {'i': courier_id})
    return result


def reject_courier(conn, admin_id, courier_id, reason=None, now=None):
    return _decide(conn, admin_id, courier_id, 'pending', 'rejected', 'rejected', reason, True, now)


def reinstate_courier(conn, admin_id, courier_id, reason=None, now=None):
    return _decide(conn, admin_id, courier_id, 'suspended', 'approved', 'reinstated', reason, False, now)


def suspend_courier(conn, admin_id, courier_id, reason=None, now=None):
    """Suspend, and release jobs the courier claimed but has not picked up.

    The courier row is locked first, and claim_order takes a shared lock on it,
    so a claim cannot slip in between the suspension and the release.
    """
    result = _decide(conn, admin_id, courier_id, 'approved', 'suspended', 'suspended', reason, True, now)
    released = conn.execute(text(
        "UPDATE orders SET courier_id = NULL WHERE courier_id = :c AND status = 'ready' "
        'RETURNING id'), {'c': courier_id}).scalars().all()
    for order_id in sorted(released):
        record_order_event(conn, order_id, admin_id, 'courier_released')
    tracking.release(conn, courier_id)  # suspended means offline: no location is kept unless a delivery needs it
    return {**result, 'released_order_ids': sorted(released)}


OFFER_POSITION_SECONDS = 1800  # a courier position older than this does not count for "near"


def couriers_near(conn, order_id, now, radius_m):
    """For an order that is ready, paid and unclaimed: who to tell about it. Approved, online couriers who are not
    carrying anything and whose position from the last 30 minutes is within radius_m of the restaurant. Returns
    (restaurant name, what the delivery earns, courier ids), or None when the order is not open."""
    order = conn.execute(text(
        'SELECT r.name, r.lat, r.lng, o.courier_pay_rwf + o.tip_rwf AS earns FROM orders o '
        'JOIN restaurants r ON r.id = o.restaurant_id '
        "WHERE o.id = :o AND o.status = 'ready' AND o.payment_status = 'paid' AND o.courier_id IS NULL"),
        {'o': order_id}).first()
    if order is None or order.lat is None or order.lng is None:
        return None
    rows = conn.execute(text(
        'SELECT c.user_id, c.status, p.lat, p.lng FROM couriers c '
        'JOIN courier_positions p ON p.courier_id = c.user_id AND p.recorded_at >= :t '
        'WHERE c.online AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.courier_id = c.user_id '
        "AND o.status IN ('ready', 'picked_up'))"),
        {'t': now - timedelta(seconds=OFFER_POSITION_SECONDS)}).all()
    return order.name, order.earns, [r.user_id for r in rows if may_take_offers(r.status)
                                     and haversine_m(r.lat, r.lng, order.lat, order.lng) <= radius_m]


def list_offers(conn, courier_id, now=None, radius_m=None, widen_minutes=None):
    """Open offers for an approved courier who is online: paid, ready, unclaimed orders.

    With a radius, an order is offered to couriers whose last position (from the last 30 minutes) is within radius_m
    of the restaurant, nearest first, with pickup_distance_m; once it has waited widen_minutes since it was ready (or
    since a courier let it go) it is offered to every online courier (widened). Without a radius, every order, oldest
    first, as before."""
    row = conn.execute(text('SELECT status, online FROM couriers WHERE user_id = :i'),
                       {'i': courier_id}).one_or_none()
    if row is None or not may_take_offers(row.status):
        raise PermissionError('Only approved couriers can see offers')
    if not row.online:
        return []
    rows = conn.execute(text(
        "SELECT o.id AS order_id, r.name AS restaurant_name, o.distance_m, o.courier_pay_rwf, o.tip_rwf, "
        "r.lat AS rlat, r.lng AS rlng, COALESCE((SELECT max(e.created_at) FROM order_events e WHERE e.order_id = o.id "
        "AND e.event IN ('ready', 'courier_released')), o.created_at) AS waiting_since "
        "FROM orders o JOIN restaurants r ON r.id = o.restaurant_id "
        "WHERE o.status = 'ready' AND o.payment_status = 'paid' AND o.courier_id IS NULL "
        'ORDER BY o.created_at, o.id')).mappings().all()
    if radius_m is None or now is None:
        return [{k: r[k] for k in ('order_id', 'restaurant_name', 'distance_m', 'courier_pay_rwf', 'tip_rwf')}
                for r in rows]
    here = conn.execute(text('SELECT lat, lng FROM courier_positions WHERE courier_id = :c AND recorded_at >= :t'),
                        {'c': courier_id, 't': now - timedelta(seconds=OFFER_POSITION_SECONDS)}).first()
    offers = []
    for r in rows:
        away = (haversine_m(here.lat, here.lng, r['rlat'], r['rlng'])
                if here is not None and r['rlat'] is not None and r['rlng'] is not None else None)
        widened = widen_minutes is not None and now - r['waiting_since'] >= timedelta(minutes=widen_minutes)
        if (away is not None and away <= radius_m) or widened:
            offers.append({'order_id': r['order_id'], 'restaurant_name': r['restaurant_name'],
                           'distance_m': r['distance_m'], 'courier_pay_rwf': r['courier_pay_rwf'],
                           'tip_rwf': r['tip_rwf'], 'pickup_distance_m': away,
                           'widened': away is None or away > radius_m})
    offers.sort(key=lambda o: (o['pickup_distance_m'] is None, o['pickup_distance_m'] or 0))
    return offers
