"""The emails nobody is waiting on a page for: order receipts, refund notes and staff alerts.

A thread of its own looks every minute for what has not been emailed yet (table email_sent), so a slow or broken
mail server never touches an order or a payment. Each email is marked and sent in one transaction: a failed send
keeps no mark and is tried again, for up to three days.
"""
import logging
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from app import heartbeat, i18n, scanner as scanning
from app.auth import text

log = logging.getLogger('kigali_eats')
RETRY_DAYS = 3
BATCH = 50


def _once(engine, sender, kind, ref, now, to, subject, body):
    """Send unless this (kind, ref) was already sent. True when it went now; a failure leaves it unsent."""
    try:
        with engine.begin() as conn:
            marked = conn.execute(text('INSERT INTO email_sent (kind, ref, sent_at) VALUES (:k, :r, :t) '
                                       'ON CONFLICT DO NOTHING'), {'k': kind, 'r': ref, 't': now})
            if marked.rowcount != 1:
                return False
            sender.send(to, subject, body)
        return True
    except Exception as exc:  # one address must not stop the rest
        log.warning('email job: %s not sent (%s)', kind, type(exc).__name__)
        return False


def _receipts(engine, sender, now):
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT p.id, p.order_id, p.amount_rwf, u.email, u.language, r.name AS restaurant "
            'FROM payments p JOIN orders o ON o.id = p.order_id JOIN users u ON u.id = o.customer_id '
            'JOIN restaurants r ON r.id = o.restaurant_id '
            "JOIN payment_events e ON e.payment_id = p.id AND e.event = 'succeeded' "
            "WHERE p.status = 'succeeded' AND u.email_verified_at IS NOT NULL AND e.created_at >= u.email_verified_at "
            'AND e.created_at > :since AND NOT EXISTS (SELECT 1 FROM email_sent s '
            "WHERE s.kind = 'receipt' AND s.ref = p.id) LIMIT :n"),
            {'since': now - timedelta(days=RETRY_DAYS), 'n': BATCH}).mappings().all()
        items = {r['order_id']: conn.execute(text(
            'SELECT quantity, name_snapshot, unit_price_rwf FROM order_items WHERE order_id = :o ORDER BY item_id'),
            {'o': r['order_id']}).all() for r in rows}
    sent = 0
    for r in rows:
        tr = i18n.phrases(i18n.normalize(r['language']))
        lines = '\n'.join(f'{q} x {name}: {price * q:,} RWF' for q, name, price in items[r['order_id']])
        body = '\n\n'.join((
            tr('We received your payment for an order from {restaurant}.', restaurant=r['restaurant']), lines,
            tr('Total paid: {amount} RWF', amount=f"{r['amount_rwf']:,}"),
            tr('Order reference: {order}', order=r['order_id'])))
        sent += _once(engine, sender, 'receipt', r['id'], now, r['email'], tr('Your Kigali Eats receipt'), body)
    return sent


def _refunds(engine, sender, now):
    with engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT f.payment_id, f.order_id, f.amount_rwf, u.email, u.language FROM refunds f '
            'JOIN orders o ON o.id = f.order_id JOIN users u ON u.id = o.customer_id '
            'WHERE u.email_verified_at IS NOT NULL AND f.created_at >= u.email_verified_at AND f.created_at > :since '
            "AND NOT EXISTS (SELECT 1 FROM email_sent s WHERE s.kind = 'refund' AND s.ref = f.payment_id) LIMIT :n"),
            {'since': now - timedelta(days=RETRY_DAYS), 'n': BATCH}).mappings().all()
    sent = 0
    for r in rows:
        tr = i18n.phrases(i18n.normalize(r['language']))
        body = '\n\n'.join((tr('We have refunded {amount} RWF to the number you paid from.',
                               amount=f"{r['amount_rwf']:,}"),
                            tr('Order reference: {order}', order=r['order_id'])))
        sent += _once(engine, sender, 'refund', r['payment_id'], now, r['email'], tr('Your Kigali Eats refund'), body)
    return sent


def _alerts(engine, sender, now, to, scan, stale_minutes):
    found = []
    with engine.connect() as conn:
        sweep = heartbeat.status(conn, heartbeat.PAYMENT_SWEEP, now, stale_minutes)
        owed = conn.execute(text(
            "SELECT p.id, p.order_id, p.amount_rwf FROM payments p JOIN orders o ON o.id = p.order_id "
            "WHERE (p.status = 'refund_due' OR (p.status = 'succeeded' AND o.payment_status = 'refund_pending')) "
            'AND NOT EXISTS (SELECT 1 FROM refunds f WHERE f.payment_id = p.id) '
            "AND NOT EXISTS (SELECT 1 FROM email_sent s WHERE s.kind = 'alert-refund' AND s.ref = p.id) LIMIT :n"),
            {'n': BATCH}).all()
    if sweep['state'] == 'stale':  # once for each time it stops
        found.append(('alert-sweep', sweep['last_run_at'].isoformat(), 'Kigali Eats: the payment sweep has stopped',
                      f"The last round was {sweep['minutes_since']} minutes ago. Unpaid orders are not timing out."))
    elif sweep['state'] == 'failing':  # once a day
        found.append(('alert-sweep-failing', now.date().isoformat(), 'Kigali Eats: the payment sweep is failing',
                      f"The last round went wrong ({sweep['last_error']}). See the server log."))
    if scanning.status(scan) == 'down':
        found.append(('alert-scanner', now.date().isoformat(), 'Kigali Eats: the virus scanner is down',
                      'Courier photo uploads are being refused until ClamAV answers again.'))
    for payment_id, order_id, amount in owed:
        found.append(('alert-refund', payment_id, 'Kigali Eats: a refund is waiting',
                      f'{amount:,} RWF is owed back on order {order_id}. Open Refunds on the admin site.'))
    return sum(_once(engine, sender, kind, ref, now, to, subject, body) for kind, ref, subject, body in found)


def run(engine, sender, now, alert_to=None, scan=None, stale_minutes=10):
    """One round. Returns how many emails went."""
    sent = _receipts(engine, sender, now) + _refunds(engine, sender, now)
    if alert_to:
        sent += _alerts(engine, sender, now, alert_to, scan, stale_minutes)
    return sent


def attach(app, engine, sender, alert_to=None, every=60, clock=None):
    """Run a round every `every` seconds for as long as the server is up."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    halt = threading.Event()

    def loop():
        while not halt.is_set():
            try:
                run(engine, sender, clock(), alert_to, app.state.scanner, app.state.operations.sweep_stale_minutes)
            except Exception as exc:  # e.g. the database is briefly away
                log.error('email job failed: %s', type(exc).__name__)
            halt.wait(every)

    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        halt.clear()
        thread = threading.Thread(target=loop, name='email-jobs', daemon=True)
        thread.start()
        try:
            async with inner(application) as state:
                yield state
        finally:
            halt.set()
            thread.join(20)

    app.router.lifespan_context = lifespan
