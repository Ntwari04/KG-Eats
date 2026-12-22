"""Reconciliation report: where orders and money disagree.

Read-only. It lists, as of now (optionally only orders created since a given
time, which is how a daily run is made):

- paid_not_delivered       paid, still on the way (normal, but someone should look if old)
- delivered_not_paid       delivered, but no confirmed payment: money to chase
- cancelled_needing_refund cancelled after paying: money owed back
- refund_due_payments      payments that arrived late and must be paid back by hand
- stuck_pending_payments   still pending after the timeout: the sweep has not run or failed
- mismatches               the order and its payment disagree
- conflicts                provider callbacks that contradicted an earlier outcome

and totals for delivered, paid orders, with a check that the split balances:
what the customer paid equals what the restaurant, courier (pay and tip) and
platform receive.
"""
from datetime import timedelta

from app.auth import text

_ORDER_COLUMNS = 'o.id AS order_id, o.status, o.payment_status, o.total_rwf, o.created_at'
_SINCE = '(CAST(:since AS timestamptz) IS NULL OR o.created_at >= :since)'


def _rows(conn, sql, **params):
    return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def reconciliation_report(conn, now, cfg, since=None):
    p = {'since': since}
    report = {'generated_at': now, 'since': since}
    report['paid_not_delivered'] = _rows(conn, (
        f"SELECT {_ORDER_COLUMNS} FROM orders o WHERE o.payment_status = 'paid' "
        f"AND o.status NOT IN ('delivered','cancelled') AND {_SINCE} ORDER BY o.created_at, o.id"), **p)
    report['delivered_not_paid'] = _rows(conn, (
        f"SELECT {_ORDER_COLUMNS} FROM orders o WHERE o.status = 'delivered' "
        f"AND o.payment_status <> 'paid' AND {_SINCE} ORDER BY o.created_at, o.id"), **p)
    report['cancelled_needing_refund'] = _rows(conn, (
        f"SELECT {_ORDER_COLUMNS} FROM orders o WHERE o.status = 'cancelled' "
        f"AND o.payment_status IN ('paid','refund_pending') AND {_SINCE} ORDER BY o.created_at, o.id"), **p)
    report['refund_due_payments'] = _rows(conn, (
        "SELECT pay.id AS payment_id, pay.order_id, pay.amount_rwf, pay.updated_at FROM payments pay "
        f"JOIN orders o ON o.id = pay.order_id WHERE pay.status = 'refund_due' AND {_SINCE} "
        'AND NOT EXISTS (SELECT 1 FROM refunds f WHERE f.payment_id = pay.id) '
        'ORDER BY pay.seq'), **p)
    report['stuck_pending_payments'] = _rows(conn, (
        "SELECT pay.id AS payment_id, pay.order_id, pay.amount_rwf, pay.created_at FROM payments pay "
        f"JOIN orders o ON o.id = pay.order_id WHERE pay.status = 'pending' AND pay.created_at <= :cutoff "
        f"AND {_SINCE} ORDER BY pay.seq"), cutoff=now - timedelta(seconds=cfg.payment_timeout_seconds), **p)
    report['mismatches'] = _rows(conn, (
        "SELECT o.id AS order_id, 'order is paid but has no successful payment' AS problem FROM orders o "
        "WHERE o.payment_status = 'paid' AND NOT EXISTS "
        f"(SELECT 1 FROM payments x WHERE x.order_id = o.id AND x.status = 'succeeded') AND {_SINCE} "
        "UNION ALL "
        "SELECT o.id, 'payment succeeded but the order is not marked paid' FROM orders o "
        "WHERE o.payment_status NOT IN ('paid','refund_pending','refunded') AND EXISTS "
        f"(SELECT 1 FROM payments x WHERE x.order_id = o.id AND x.status = 'succeeded') AND {_SINCE} "
        "UNION ALL "
        "SELECT o.id, 'payment amount differs from the order total' FROM orders o JOIN payments x "
        f"ON x.order_id = o.id AND x.status = 'succeeded' WHERE x.amount_rwf <> o.total_rwf AND {_SINCE} "
        "ORDER BY 1, 2"), **p)
    report['conflicts'] = _rows(conn, (
        "SELECT e.payment_id, e.event, e.created_at FROM payment_events e JOIN payments pay "
        "ON pay.id = e.payment_id JOIN orders o ON o.id = pay.order_id "
        f"WHERE e.event LIKE 'conflict:%' AND {_SINCE} ORDER BY e.id"), **p)
    t = conn.execute(text(
        'SELECT COUNT(*) AS orders, COALESCE(SUM(o.subtotal_rwf),0) AS food, '
        'COALESCE(SUM(o.delivery_rwf),0) AS delivery, COALESCE(SUM(o.tip_rwf),0) AS tip, '
        'COALESCE(SUM(o.total_rwf),0) AS total, COALESCE(SUM(o.commission_rwf),0) AS commission, '
        'COALESCE(SUM(o.courier_pay_rwf),0) AS courier_pay, COALESCE(SUM(o.platform_take_rwf),0) AS take, '
        'COALESCE(SUM(o.discount_rwf),0) AS discount, '
        "COALESCE(SUM((SELECT SUM(x.amount_rwf) FROM payments x WHERE x.order_id = o.id "
        "AND x.status = 'succeeded')),0) AS collected "
        f"FROM orders o WHERE o.status = 'delivered' AND o.payment_status = 'paid' AND {_SINCE}"), p).mappings().one()
    receives = t['food'] - t['commission']
    report['totals'] = {
        'orders': t['orders'], 'food_rwf': t['food'], 'delivery_rwf': t['delivery'], 'tip_rwf': t['tip'],
        'total_rwf': t['total'], 'commission_rwf': t['commission'], 'courier_pay_rwf': t['courier_pay'],
        'platform_take_rwf': t['take'], 'restaurant_receives_rwf': receives,
        'money_collected_rwf': t['collected'], 'discount_rwf': t['discount'],
        'balanced': t['total'] == receives + t['courier_pay'] + t['tip'] + t['take']
                    and t['total'] == t['collected'] and t['total'] == t['food'] + t['delivery'] + t['tip'] - t['discount'],
    }
    return report
