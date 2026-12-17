"""A courier switches themselves online or offline (PATCH /courier/online).

Offline means: no offers listed and no new claim (see kyc.list_offers and claims.claim_order). It never
touches a delivery already taken, and it costs the courier nothing: couriers also work for other apps.
Only an approved courier may go online. Going offline is always allowed. A suspension switches the courier
off (kyc.suspend_courier), and reinstating does not switch them back on.
"""
from app import tracking
from app.auth import text
from app.kyc import may_take_offers


def set_online(conn, courier_id, online, now):
    if type(online) is not bool:
        raise ValueError('online must be true or false')
    row = conn.execute(text('SELECT status, online FROM couriers WHERE user_id = :i FOR UPDATE'),
                       {'i': courier_id}).one_or_none()
    if row is None:
        raise PermissionError('Only couriers can go online')
    if online and not may_take_offers(row.status):
        raise PermissionError('Only approved couriers can go online')
    if row.online != online:  # saying the same thing twice keeps the time of the real change
        conn.execute(text('UPDATE couriers SET online = :o, online_changed_at = :t WHERE user_id = :i'),
                     {'o': online, 't': now, 'i': courier_id})
    if not online:
        tracking.release(conn, courier_id)  # offline means no location is kept, unless a delivery needs it
    return {'online': online}
