"""Reading the sign-in trail (auth_events): an admin-only list, newest first.

Filter by phone number (any accepted spelling), network address (exact, any spelling of it) and/or event, and page backwards with a cursor: pass the
`next_before_id` of one page as `before_id` to get the page of older events. Codes, code hashes and tokens are
not in the table, so they cannot be shown. The phone numbers are, which is why only an admin may read this.
"""
from app import audit, client_ip
from app.auth import normalize_phone, text

MAX_LIMIT = 500


BIGGEST_ID = 2 ** 63 - 1  # ids are bigint: a bigger cursor is junk, not a query

def _whole(value, name, low, high=None):
    if type(value) is not int or value < low or (high is not None and value > high):
        raise ValueError(f'{name} must be a whole number' + (f' from {low} to {high}' if high else f' of at least {low}'))
    return value


def list_auth_events(conn, admin_id, phone=None, event=None, before_id=None, limit=100, ip=None):
    """{'events': [{id, phone, user_id, event, created_at, ip (None when unknown)}], 'next_before_id': id or None}."""
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': admin_id}).scalar() != 'admin':
        raise PermissionError('Admin only')
    if phone is not None:
        phone = normalize_phone(phone)
    if ip is not None:
        ip = client_ip._clean(ip)
        if ip is None:
            raise ValueError('Enter a network address such as 203.0.113.7 or 2001:db8::7')
    if event is not None and event not in audit.AUTH_EVENTS:
        raise ValueError(f'Unknown event. Choose one of: {", ".join(audit.AUTH_EVENTS)}')
    _whole(limit, 'limit', 1, MAX_LIMIT)
    if before_id is not None:
        _whole(before_id, 'before_id', 1, BIGGEST_ID)
    rows = conn.execute(text(
        'SELECT id, phone, user_id, event, created_at, host(ip) AS ip FROM auth_events '
        'WHERE (CAST(:p AS text) IS NULL OR phone = :p) AND (CAST(:e AS text) IS NULL OR event = :e) '
        'AND (CAST(:ip AS inet) IS NULL OR ip = CAST(:ip AS inet)) '
        'AND (CAST(:b AS bigint) IS NULL OR id < :b) ORDER BY id DESC LIMIT :n'),
        {'p': phone, 'e': event, 'b': before_id, 'n': limit + 1, 'ip': ip}).mappings().all()
    more = len(rows) > limit
    events = [dict(r) for r in rows[:limit]]
    return {'events': events, 'next_before_id': events[-1]['id'] if more else None}
