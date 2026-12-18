"""What a restaurant or a courier has earned.

Restaurants: food sales, commission and what they receive.
Couriers: delivery pay plus tip on delivered orders. The tip is all theirs.

Only delivered orders count. The figures are the ones snapshotted on each order when it
was placed (orders.subtotal_rwf and orders.commission_rwf), so a later change to a
commission rate never alters past earnings. Whole RWF, integer arithmetic only.
Paying money out to restaurants is not built yet, so this is "earned", not "paid".
"""
from datetime import timedelta

from app.auth import text
from app.dish_details import average_tenths


def restaurant_earnings(conn, owner_id, limit=200):
    """Totals over every delivered order of this owner's restaurants, plus the newest `limit` orders."""
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')
    food, commission = conn.execute(text(
        "SELECT COALESCE(SUM(o.subtotal_rwf), 0), COALESCE(SUM(o.commission_rwf), 0) FROM orders o "
        "JOIN restaurants r ON r.id = o.restaurant_id WHERE r.owner_id = :o AND o.status = 'delivered'"),
        {'o': owner_id}).one()
    rows = conn.execute(text(
        "SELECT o.id, o.created_at, o.subtotal_rwf AS food_rwf, o.commission_rwf FROM orders o "
        "JOIN restaurants r ON r.id = o.restaurant_id WHERE r.owner_id = :o AND o.status = 'delivered' "
        "ORDER BY o.created_at DESC, o.id DESC LIMIT :n"), {'o': owner_id, 'n': limit}).mappings().all()
    rates = {b for (b,) in conn.execute(text('SELECT DISTINCT commission_bps FROM restaurants WHERE owner_id = :o'),
                                        {'o': owner_id}).all()}
    return {'food_rwf': int(food), 'commission_rwf': int(commission), 'receives_rwf': int(food) - int(commission),
            'commission_bps': rates.pop() if len(rates) == 1 else None,
            'orders': [{'id': r['id'], 'created_at': r['created_at'], 'food_rwf': r['food_rwf'],
                        'commission_rwf': r['commission_rwf'],
                        'receives_rwf': r['food_rwf'] - r['commission_rwf']} for r in rows]}


def courier_earnings(conn, courier_id, now, utc_offset_minutes, limit=100):
    """What this courier earned on delivered orders: pay plus tip, as snapshotted on each order.

    A delivery counts on the day its 'delivered' event happened, in local time (`utc_offset_minutes`
    from UTC). "Today" is the local day of `now`; "week" is today and the six days before it.
    Totals cover every delivery; `deliveries` holds the newest `limit`. Whole RWF.
    """
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': courier_id}).scalar()
    if role != 'courier':
        raise PermissionError('Couriers only')
    offset = timedelta(minutes=utc_offset_minutes)
    local = now + offset
    today_start = local.replace(hour=0, minute=0, second=0, microsecond=0) - offset
    params = {'c': courier_id, 'today': today_start, 'week': today_start - timedelta(days=6), 'n': limit}
    base = ("FROM orders o JOIN restaurants r ON r.id = o.restaurant_id "
            "JOIN (SELECT order_id, MAX(created_at) AS at FROM order_events WHERE event = 'delivered' "
            "GROUP BY order_id) e ON e.order_id = o.id "
            "WHERE o.courier_id = :c AND o.status = 'delivered'")
    today, week, total = conn.execute(text(
        "SELECT COALESCE(SUM(o.courier_pay_rwf + o.tip_rwf) FILTER (WHERE e.at >= :today), 0), "
        "COALESCE(SUM(o.courier_pay_rwf + o.tip_rwf) FILTER (WHERE e.at >= :week), 0), "
        "COALESCE(SUM(o.courier_pay_rwf + o.tip_rwf), 0) " + base),
        {k: v for k, v in params.items() if k != 'n'}).one()
    rows = conn.execute(text(
        "SELECT o.id, e.at AS delivered_at, r.name AS restaurant_name, o.courier_pay_rwf AS pay_rwf, o.tip_rwf "
        + base + " ORDER BY e.at DESC, o.id DESC LIMIT :n"), params).mappings().all()
    return {'today_rwf': int(today), 'week_rwf': int(week), 'total_rwf': int(total),
            'deliveries': [{**dict(r), 'earned_rwf': r['pay_rwf'] + r['tip_rwf']} for r in rows]}


def restaurant_summary(conn, owner_id, now, utc_offset_minutes, days=7):
    """The restaurant dashboard's figures, for every restaurant this owner has.

    delivered: delivered orders ever (as on the payouts page); live: paid orders still on their way through the kitchen
    or to the customer; rating: the average stars customers gave, in tenths; the last `days` local days of delivered
    food sales and delivered orders, by the day each order was placed. Whole RWF, integer arithmetic only."""
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')
    offset = timedelta(minutes=utc_offset_minutes)
    local = now + offset
    since = local.replace(hour=0, minute=0, second=0, microsecond=0) - offset - timedelta(days=days - 1)
    mine = "FROM orders o JOIN restaurants r ON r.id = o.restaurant_id WHERE r.owner_id = :o "
    delivered, live = conn.execute(text(
        "SELECT COUNT(*) FILTER (WHERE o.status = 'delivered'), "
        "COUNT(*) FILTER (WHERE o.status NOT IN ('delivered','cancelled') AND o.payment_status = 'paid') " + mine),
        {'o': owner_id}).one()
    stars, reviews = conn.execute(text(
        'SELECT COALESCE(SUM(v.stars), 0), COUNT(*) FROM order_reviews v JOIN restaurants r ON r.id = v.restaurant_id '
        'WHERE r.owner_id = :o'), {'o': owner_id}).one()
    rows = conn.execute(text(
        "SELECT o.created_at, o.subtotal_rwf " + mine + "AND o.status = 'delivered' AND o.created_at >= :since "
        "AND o.created_at <= :now"), {'o': owner_id, 'since': since, 'now': now}).all()
    sales, counts = {}, {}
    for moment, food in rows:
        day = (moment + offset).date()
        sales[day] = sales.get(day, 0) + int(food)
        counts[day] = counts.get(day, 0) + 1
    return {'delivered': int(delivered), 'live': int(live), 'rating_tenths': average_tenths(int(stars), int(reviews)),
            'reviews': int(reviews), 'sales_by_day': sales, 'orders_by_day': counts}
