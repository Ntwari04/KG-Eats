"""Audit trail and logging for money and state changes.

Every change that matters writes one event row, in the same transaction as the change, so
the two commit or roll back together: order_events (state moves, claims, releases),
payment_events, courier_events (KYC decisions), auth_events (sign-in attempts) and catalog_events (a dish's price or
availability, a restaurant's location). Event rows cannot be updated or deleted (migration
0008), so the trail cannot be edited afterwards.

Each event also becomes one JSON log line, but only after its transaction commits: a
change that rolled back never shows up in the log. Log lines hold ids, event names and
amounts, never a phone number, code, token, address, name or free text. clean_fields()
enforces that with an allow-list, so a new field has to be added here on purpose.

Requests are logged by api.create_app with log_request(): method, the route pattern (not
the URL), status and time. Never the query string, cookies, headers or body.
"""
import json
import logging
import re
import uuid
from datetime import datetime, timezone

from app import client_ip
from app.auth import text

AUDIT_LOG = logging.getLogger('kigali_eats.audit')
REQUEST_LOG = logging.getLogger('kigali_eats.request')
ALLOWED_FIELDS = frozenset({'kind', 'event', 'order_id', 'payment_id', 'courier_id', 'actor_id', 'subject_type',
                            'subject_id', 'old', 'new'})
AUTH_EVENTS = ('code_requested', 'code_request_blocked', 'code_request_limited', 'wrong_code',
               'locked_out', 'sign_in_blocked', 'code_rejected', 'signed_in', 'signed_out', 'signed_out_everywhere',
               'code_confirmed', 'profile_updated', 'phone_changed',
               'account_deleted')
_REQUEST_ID = re.compile(r'^[A-Za-z0-9-]{8,64}$')
_PENDING = 'audit_pending'


def clean_fields(fields):
    """Return `fields` if every key is on the allow-list and every value is simple, else ValueError."""
    for key, value in fields.items():
        if key not in ALLOWED_FIELDS:
            raise ValueError(f'Not allowed in a log line: {key!r}')
        if value is not None and type(value) not in (str, int, bool):
            raise ValueError(f'Log value for {key!r} must be text, a whole number, true/false or empty')
    return dict(fields)


def request_id(offered):
    """Keep an incoming X-Request-ID only if it is short and made of letters, digits and dashes."""
    if isinstance(offered, str) and _REQUEST_ID.match(offered):
        return offered
    return uuid.uuid4().hex


class JsonFormatter(logging.Formatter):
    """One JSON object per line. An error is named by its type only, never its message or traceback,
    because those can hold whatever the visitor sent."""

    def format(self, record):
        data = {'ts': datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec='milliseconds'),
                'level': record.levelname, 'logger': record.name, 'msg': record.getMessage()}
        data.update(getattr(record, 'fields', {}))
        if record.exc_info and record.exc_info[0] is not None:
            data['error'] = record.exc_info[0].__name__
        return json.dumps(data, separators=(',', ':'), sort_keys=False)


def configure_logging(level=logging.INFO, stream=None):
    """Send the app's log lines to `stream` (stderr by default) as JSON. Safe to call twice."""
    logger = logging.getLogger('kigali_eats')
    if any(getattr(h, 'ke_handler', False) for h in logger.handlers):
        return logger
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.ke_handler = True
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


def log_request(method, route, status, duration_ms, rid, error=None):
    """One line per request. `error` is the name of the exception type, if the request failed with one."""
    fields = {'method': method, 'route': route, 'status': status, 'duration_ms': duration_ms, 'request_id': rid}
    if error:
        REQUEST_LOG.error('request', extra={'fields': {**fields, 'error': error}})
    else:
        REQUEST_LOG.info('request', extra={'fields': fields})


# --- commit-aware logging -----------------------------------------------------------------------------

def _emit(fields):
    try:
        AUDIT_LOG.info('audit', extra={'fields': fields})
    except Exception:  # a logging problem must never undo or block a committed change
        pass


def _flush(conn):
    pending = conn.info.pop(_PENDING, [])
    for fields in pending:
        _emit(fields)


def _discard(conn):
    conn.info.pop(_PENDING, None)


def install(engine):
    """Make this engine's connections log queued events on commit and drop them on rollback."""
    from sqlalchemy import event
    if not event.contains(engine, 'commit', _flush):
        event.listen(engine, 'commit', _flush)
        event.listen(engine, 'rollback', _discard)


def _queue(conn, **fields):
    fields = clean_fields(fields)
    from sqlalchemy import event
    if event.contains(conn.engine, 'commit', _flush):
        conn.info.setdefault(_PENDING, []).append(fields)
    else:  # an engine that never called install(): nothing will tell us about the commit, so log now
        _emit(fields)


# --- recording ----------------------------------------------------------------------------------------

def record_order_event(conn, order_id, actor_id, event):
    conn.execute(text('INSERT INTO order_events (order_id, actor_id, event) VALUES (:o, :a, :e)'),
                 {'o': order_id, 'a': actor_id, 'e': event})
    _queue(conn, kind='order', event=event, order_id=order_id, actor_id=actor_id)


def record_payment_event(conn, payment_id, event, now):
    conn.execute(text('INSERT INTO payment_events (payment_id, event, created_at) VALUES (:p, :e, :t)'),
                 {'p': payment_id, 'e': event, 't': now})
    _queue(conn, kind='payment', event=event, payment_id=payment_id)


def record_auth_event(conn, event, phone, user_id, now, once=False):
    """A sign-in event for a phone number. The number is kept in the table, never logged: the log line
    carries only the event name and, when the person has an account, their user id. The address the request came
    from (app/client_ip.py) is kept in the table too, and is never logged.

    once=True skips the row when the number's latest event is already this one, so a refusal that is
    repeated over and over is written once. Returns True when a row was written."""
    if event not in AUTH_EVENTS:
        raise ValueError(f'Unknown sign-in event: {event!r}')
    if once:
        latest = conn.execute(text('SELECT event FROM auth_events WHERE phone = :p ORDER BY id DESC LIMIT 1'),
                              {'p': phone}).scalar()
        if latest == event:
            return False
    conn.execute(text('INSERT INTO auth_events (phone, user_id, event, created_at, ip) '
                      'VALUES (:p, :u, :e, :t, CAST(:ip AS inet))'),
                 {'p': phone, 'u': user_id, 'e': event, 't': now, 'ip': client_ip.current.get()})
    _queue(conn, kind='auth', event=event, actor_id=user_id)
    return True


def log_upload_refused(event, user_id):
    """A photo was refused by the virus scan. Logged at once (the upload's own transaction is rolled back), as a
    warning, with the event name and the person only: never the file, its name or what the scanner said."""
    AUDIT_LOG.warning('audit', extra={'fields': clean_fields({'kind': 'upload', 'event': event, 'actor_id': user_id})})


def record_retention_purge(conn, cutoff, count):
    """Sign-in records older than `cutoff` were removed. The log line has the cut-off and the count only."""
    _queue(conn, kind='retention', event='purged', old=cutoff.isoformat(), new=count)


def record_photo_purge(conn, event, count, courier_id=None):
    """Courier photos were removed (see app/retention.py). The log line has the count, and the courier's id
    when it was one applicant's photos; never a name, a phone number or a file."""
    _queue(conn, kind='retention', event=event, courier_id=courier_id, new=count)


def record_courier_event(conn, courier_id, actor_id, event, reason, now):
    """`reason` is kept in the table for admins but never logged: it is free text."""
    conn.execute(text('INSERT INTO courier_events (courier_id, actor_id, event, reason, created_at) '
                      'VALUES (:c, :a, :e, :r, :t)'),
                 {'c': courier_id, 'a': actor_id, 'e': event, 'r': reason, 't': now})
    _queue(conn, kind='courier', event=event, courier_id=courier_id, actor_id=actor_id)


def record_catalog_event(conn, actor_id, subject_type, subject_id, event, old, new, log_values=True):
    """A change to a dish or a restaurant. old and new are kept as text. `log_values=False` keeps them out of
    the log (a restaurant's coordinates are stored, not logged)."""
    conn.execute(text('INSERT INTO catalog_events (actor_id, subject_type, subject_id, event, old_value, new_value) '
                      'VALUES (:a, :t, :s, :e, :o, :n)'),
                 {'a': actor_id, 't': subject_type, 's': subject_id, 'e': event, 'o': old, 'n': new})
    values = {'old': old, 'new': new} if log_values else {}
    _queue(conn, kind='catalog', event=event, subject_type=subject_type, subject_id=subject_id,
           actor_id=actor_id, **values)
