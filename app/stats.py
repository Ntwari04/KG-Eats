"""Admin stats and the live operations board (board A02, GET /admin/stats).

Totals: orders delivered, food sales and platform earnings, from delivered and paid orders
only, as whole RWF. Platform earnings are what each order's price snapshot says the platform
keeps (commission plus the delivery margin); a tip is never platform money. They are the same
figures the reconciliation report totals, so the two always agree.

Now: orders in progress, orders waiting for a courier, payments to reconcile (the problems in the
reconciliation report, not the normal in-flight orders). Couriers online is the couriers who
have switched themselves online (the database only lets an approved courier be online).

The payment sweep: whether it is running, from its heartbeat (app/heartbeat.py); the board warns when it never ran,
has gone quiet or is failing, because an unpaid payment stays pending until it runs.

Live orders: unfinished paid orders first, then the latest finished ones, with who has them and
an alert for an order that has waited too long. Nothing about the customer is included.

Alert thresholds come from config/operations.json (or KE_OPERATIONS_CONFIG). They answer the
early-warning signals in the risk analysis (R1: no courier within a few minutes; R9: late
orders; R12: restaurants slow to respond). The risk analysis calls its thresholds proposals, so
the numbers shipped are placeholders for the team to agree.
"""
import json
import os
from dataclasses import dataclass, fields
from datetime import timedelta
from pathlib import Path

from app import heartbeat
from app.dish_details import average_tenths
from app.auth import text
from app.reconciliation import reconciliation_report

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'operations.json'
ENV_CONFIG_PATH = 'KE_OPERATIONS_CONFIG'
FINAL_STATUSES = ('delivered', 'cancelled')
_PROBLEM_LISTS = ('delivered_not_paid', 'cancelled_needing_refund', 'refund_due_payments',
                  'stuck_pending_payments', 'mismatches', 'conflicts')


def _whole(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name} must be a whole number from {low} to {high}, got {value!r}')
    return value


@dataclass(frozen=True)
class OperationsConfig:
    no_courier_minutes: int       # ready and unclaimed for this long
    restaurant_slow_minutes: int  # paid but not accepted for this long
    late_order_minutes: int       # placed this long ago and still not delivered
    live_orders_limit: int        # rows on the live board
    sweep_stale_minutes: int      # the payment sweep is called quiet when its last round is this old
    offer_radius_m: int = 5000    # offers go to couriers this close to the restaurant first (app/kyc.py list_offers)

    def __post_init__(self):
        week = 7 * 24 * 60
        _whole(self.no_courier_minutes, 'no_courier_minutes', 1, week)
        _whole(self.restaurant_slow_minutes, 'restaurant_slow_minutes', 1, week)
        _whole(self.late_order_minutes, 'late_order_minutes', 1, week)
        _whole(self.live_orders_limit, 'live_orders_limit', 1, 500)
        _whole(self.sweep_stale_minutes, 'sweep_stale_minutes', 1, week)
        _whole(self.offer_radius_m, 'offer_radius_m', 100, 100_000)
        if self.late_order_minutes < self.restaurant_slow_minutes:
            raise ValueError('late_order_minutes must not be shorter than restaurant_slow_minutes')


def load_operations_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(OperationsConfig)}
    required = expected - {'offer_radius_m'}
    if not isinstance(data, dict) or not required <= set(data) <= expected:
        raise ValueError(f'{path}: keys must be {sorted(required)}, and optionally offer_radius_m')
    return OperationsConfig(**data)


def alert_for(status, minutes_in_status, minutes_since_placed, cfg, has_courier=False):
    """The alert for one unfinished order, or None. The more specific alert wins over "late"."""
    if status in FINAL_STATUSES:
        return None
    if status == 'ready' and not has_courier and minutes_in_status >= cfg.no_courier_minutes:
        return 'no_courier'
    if status == 'placed' and minutes_in_status >= cfg.restaurant_slow_minutes:
        return 'restaurant_slow'
    if minutes_since_placed >= cfg.late_order_minutes:
        return 'late'
    return None


# When an order entered its current step. A job a courier let go (or an admin released) starts waiting again then.
_ENTERED = ("COALESCE((SELECT max(e.created_at) FROM order_events e WHERE e.order_id = o.id AND "
            "(e.event = o.status OR (o.status = 'ready' AND e.event = 'courier_released'))), o.created_at)")
_LIVE = (f"SELECT o.id AS order_id, r.name AS restaurant_name, c.full_name AS courier_name, o.status, "
         f"o.courier_id, o.created_at, {_ENTERED} AS entered FROM orders o JOIN restaurants r ON r.id = o.restaurant_id "
         "LEFT JOIN couriers c ON c.user_id = o.courier_id "
         # an order that was paid stays listed after it is cancelled and its money is owed back or returned
         "WHERE o.payment_status IN ('paid', 'refund_pending', 'refunded') AND ")


def _minutes(delta):
    return max(0, int(delta.total_seconds() // 60))


def admin_stats(conn, admin_id, now, cfg, payments_cfg):
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': admin_id}).scalar() != 'admin':
        raise PermissionError('Admin only')
    totals = conn.execute(text(
        'SELECT COUNT(*) AS orders, COALESCE(SUM(subtotal_rwf), 0) AS food, COALESCE(SUM(platform_take_rwf), 0) AS take '
        "FROM orders WHERE status = 'delivered' AND payment_status = 'paid'")).mappings().one()
    counts = conn.execute(text(
        "SELECT COUNT(*) FILTER (WHERE status NOT IN ('delivered','cancelled')) AS in_progress, "
        "COUNT(*) FILTER (WHERE status = 'ready' AND courier_id IS NULL) AS waiting "
        "FROM orders WHERE payment_status = 'paid'")).mappings().one()
    online = conn.execute(text('SELECT COUNT(*) FROM couriers WHERE online')).scalar()
    report = reconciliation_report(conn, now, payments_cfg)
    unfinished = conn.execute(text(_LIVE + "o.status NOT IN ('delivered','cancelled') ORDER BY entered DESC, o.id "
                                           'LIMIT :n'), {'n': cfg.live_orders_limit}).mappings().all()
    finished = []
    if len(unfinished) < cfg.live_orders_limit:
        finished = conn.execute(text(_LIVE + "o.status IN ('delivered','cancelled') ORDER BY entered DESC, o.id "
                                             'LIMIT :n'), {'n': cfg.live_orders_limit - len(unfinished)}).mappings().all()
    live = []
    for row in list(unfinished) + list(finished):
        in_status, since_placed = _minutes(now - row['entered']), _minutes(now - row['created_at'])
        live.append({'order_id': row['order_id'], 'restaurant_name': row['restaurant_name'],
                     'courier_name': row['courier_name'], 'status': row['status'], 'minutes_in_status': in_status,
                     'alert': alert_for(row['status'], in_status, since_placed, cfg, row['courier_id'] is not None)})
    return {
        'generated_at': now,
        'delivered': {'orders': totals['orders'], 'food_sales_rwf': int(totals['food']),
                      'platform_earnings_rwf': int(totals['take'])},
        'now': {'orders_in_progress': counts['in_progress'], 'waiting_for_courier': counts['waiting'],
                'payments_to_reconcile': sum(len(report[name]) for name in _PROBLEM_LISTS),
                'couriers_online': online},
        'live_orders': live,
        'sweep': heartbeat.status(conn, heartbeat.PAYMENT_SWEEP, now, cfg.sweep_stale_minutes),
    }


def _week_start(now, utc_offset_minutes, days=7):
    """The UTC moment the local day `days - 1` days before today began (so the window holds `days` local days)."""
    offset = timedelta(minutes=utc_offset_minutes)
    local = now + offset
    return local.replace(hour=0, minute=0, second=0, microsecond=0) - offset - timedelta(days=days - 1)


def _by_local_day(rows, utc_offset_minutes):
    offset = timedelta(minutes=utc_offset_minutes)
    out = {}
    for moment, value in rows:
        day = (moment + offset).date()
        out[day] = out.get(day, 0) + int(value)
    return out


def trend(conn, admin_id, now, utc_offset_minutes, days=7):
    """The overview's charts: real orders placed per local day, and what the platform earned on delivered ones.

    A real order is one that was paid (refunds included: it still happened). Earnings count delivered, paid orders,
    like the totals above, on the day the order was placed. Whole numbers only."""
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': admin_id}).scalar() != 'admin':
        raise PermissionError('Admin only')
    since = _week_start(now, utc_offset_minutes, days)
    rows = conn.execute(text(
        "SELECT created_at, status, payment_status, platform_take_rwf FROM orders "
        "WHERE created_at >= :since AND created_at <= :now AND payment_status IN ('paid','refund_pending','refunded')"),
        {'since': since, 'now': now}).mappings().all()
    orders = _by_local_day([(r['created_at'], 1) for r in rows], utc_offset_minutes)
    revenue = _by_local_day([(r['created_at'], r['platform_take_rwf']) for r in rows
                             if r['status'] == 'delivered' and r['payment_status'] == 'paid'], utc_offset_minutes)
    return {'orders': orders, 'revenue': {d: v for d, v in revenue.items() if v}}


def top_restaurants(conn, admin_id, limit=5):
    """Restaurants with the most delivered, paid orders: name, orders, food sales and their average rating."""
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': admin_id}).scalar() != 'admin':
        raise PermissionError('Admin only')
    rows = conn.execute(text(
        "SELECT r.id, r.name, COUNT(o.id) AS orders, COALESCE(SUM(o.subtotal_rwf), 0) AS food, "
        "(SELECT COUNT(*) FROM order_reviews v WHERE v.restaurant_id = r.id) AS reviews, "
        "(SELECT COALESCE(SUM(v.stars), 0) FROM order_reviews v WHERE v.restaurant_id = r.id) AS stars "
        "FROM restaurants r JOIN orders o ON o.restaurant_id = r.id "
        "WHERE o.status = 'delivered' AND o.payment_status = 'paid' "
        "GROUP BY r.id, r.name ORDER BY orders DESC, food DESC, r.name LIMIT :n"), {'n': limit}).mappings().all()
    return [{'id': r['id'], 'name': r['name'], 'orders': int(r['orders']), 'food_sales_rwf': int(r['food']),
             'reviews': int(r['reviews']),
             'rating_tenths': average_tenths(int(r['stars']), int(r['reviews']))}
            for r in rows]


def on_time(conn, now, late_minutes, days=30, owner_id=None):
    """Of the orders delivered in the last `days` days, how many arrived within `late_minutes` of being placed.

    The same limit the live board uses to call an order late, so the two agree. With `owner_id`, only that owner's
    restaurants. percent is whole and rounded down (None with no deliveries). Callers check who may see it."""
    since = now - timedelta(days=days)
    mine = 'AND r.owner_id = :o ' if owner_id is not None else ''
    delivered, prompt = conn.execute(text(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE e.at <= o.created_at + make_interval(mins => :late)) "
        "FROM orders o JOIN restaurants r ON r.id = o.restaurant_id "
        "JOIN (SELECT order_id, MAX(created_at) AS at FROM order_events WHERE event = 'delivered' "
        "GROUP BY order_id) e ON e.order_id = o.id "
        "WHERE o.status = 'delivered' AND e.at >= :since AND e.at <= :now " + mine),
        {'late': late_minutes, 'since': since, 'now': now, 'o': owner_id}).one()
    delivered, prompt = int(delivered), int(prompt)
    return {'delivered': delivered, 'on_time': prompt, 'percent': prompt * 100 // delivered if delivered else None}
