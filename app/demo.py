"""A scripted demo: one order, from placement to delivery, with the money laid out.

    python -m app.demo --yes

Needs KE_DATABASE_URL (a migrated database). It seeds the demo accounts if they are
missing (see app/seed.py), then plays every role through the same service code the
screens and the API use: the customer places and pays (simulated mobile money), the
restaurant accepts, prepares and marks it ready, and the courier claims, picks up and
delivers. Nothing is faked in the database: a rule that would refuse a step in real
life refuses it here too.

Each run makes a new order. It writes real rows, so it asks for --yes and never prints
the database URL.
"""
import argparse
import sys
import uuid
from datetime import datetime, timezone

from app import availability, seed
from app.auth import text
from app.web import format as fmt


class DemoError(ValueError):
    """The demo cannot run as asked."""


def check_money(money):
    """What the customer pays must be food + delivery + tip, and must all go to one of three parties."""
    parts = money['food_rwf'] + money['delivery_fee_rwf'] + money['tip_rwf']
    shares = money['restaurant_receives_rwf'] + money['courier_gets_rwf'] + money['platform_keeps_rwf']
    if money['customer_pays_rwf'] != parts or shares != money['customer_pays_rwf']:
        raise DemoError('The money does not add up. Do not trust this database until it is looked at.')


def run_demo(conn, now, data=None, provider=None, key=None):
    """Play one order through. Returns {'order', 'steps', 'money'}; commits nothing itself."""
    from app import delivery, quoting
    from app.claims import claim_order
    from app.order_flow import move_order
    from app.payments import service as payments
    from app.payments.provider import SimulatedProvider
    from app.pricing import load_pricing_config
    from app.web.config import load_web_config

    data = data or seed.load_demo_data()
    web_cfg = load_web_config()
    seed.seed_demo(conn, now, data, web_cfg)
    plan = data['demo_order']
    key = key or f'demo-{uuid.uuid4().hex}'
    if conn.execute(text('SELECT 1 FROM orders WHERE customer_id = :c AND idempotency_key = :k'),
                    {'c': plan['customer_id'], 'k': key}).scalar():
        raise DemoError(f'The key {key!r} already made an order. Use a new key to make another.')
    restaurant = next(r for r in data['restaurants'] if r['id'] == plan['restaurant_id'])
    pin = next(a for a in web_cfg.areas if a.name == plan['customer_area'])
    delivery_cfg, pricing = delivery.load_delivery_config(), load_pricing_config()
    steps = []

    def step(actor, status, message):
        steps.append({'actor': actor, 'status': status, 'text': message})

    distance = quoting.restaurant_distance_m(conn, restaurant['id'], pin.lat, pin.lng, delivery_cfg)
    address = f'{pin.name}: {plan["landmark"]}'
    placed = payments.place_and_pay(
        conn, provider or SimulatedProvider(), plan['customer_id'], restaurant['id'], plan['items'], address,
        distance, plan['tip_rwf'], key, pricing, plan['payer_phone'], now, dropoff=(pin.lat, pin.lng),
        min_order_rwf=delivery_cfg.min_order_rwf, max_tip_rwf=delivery_cfg.max_tip_rwf)
    order_id = placed['order']['id']
    step('customer', 'placed', f'Order #{order_id[:8]} placed at {restaurant["name"]}, '
                               f'{fmt.km(distance)} from the restaurant')
    payments.apply_outcome(conn, placed['payment']['id'], 'succeeded', now)
    step('customer', 'paid', 'Paid by mobile money (simulated)')
    for status in ('accepted', 'preparing', 'ready'):
        move_order(conn, restaurant['owner']['id'], order_id, status)
        step('restaurant', status, f'Restaurant marks it {status}')
    courier_id = plan['courier_id']
    availability.set_online(conn, courier_id, True, now)  # a reinstated demo courier starts offline
    claim_order(conn, courier_id, order_id)
    step('courier', 'claimed', 'Courier claims the delivery (exactly one courier can)')
    for status in ('picked_up', 'delivered'):
        move_order(conn, courier_id, order_id, status, require_code=False)
        step('courier', status, f'Courier marks it {status}')
    row = dict(conn.execute(text('SELECT * FROM orders WHERE id = :o'), {'o': order_id}).mappings().one())
    money = {
        'food_rwf': row['subtotal_rwf'], 'delivery_fee_rwf': row['delivery_rwf'], 'tip_rwf': row['tip_rwf'],
        'customer_pays_rwf': row['total_rwf'], 'commission_rwf': row['commission_rwf'],
        'restaurant_receives_rwf': row['subtotal_rwf'] - row['commission_rwf'],
        'courier_pay_rwf': row['courier_pay_rwf'], 'courier_gets_rwf': row['courier_pay_rwf'] + row['tip_rwf'],
        'platform_keeps_rwf': row['commission_rwf'] + row['delivery_rwf'] - row['courier_pay_rwf']}
    check_money(money)
    return {'order': row, 'steps': steps, 'money': money, 'restaurant': restaurant['name']}


def _print_result(result, data, out):
    money = result['money']
    print(f'\n{result["restaurant"]}, order #{result["order"]["id"][:8]}\n', file=out)
    for s in result['steps']:
        print(f'  [{s["actor"]:<10}] {s["status"]:<10} {s["text"]}', file=out)
    print('\nWhere the money goes', file=out)
    for label, key in (('Food', 'food_rwf'), ('Delivery fee', 'delivery_fee_rwf'), ('Tip', 'tip_rwf'),
                       ('You pay', 'customer_pays_rwf'), ('Restaurant receives', 'restaurant_receives_rwf'),
                       ('Courier gets', 'courier_gets_rwf'), ('Platform keeps', 'platform_keeps_rwf')):
        print(f'  {label:<22}{fmt.rwf(money[key]):>14}', file=out)
    print('\nDemo accounts (sign in with the phone number; codes are simulated, see app/auth.py)', file=out)
    accounts = [('admin', data['admin'])] + [('customer', c) for c in data['customers']] \
        + [('courier', c) for c in data['couriers']] + [('restaurant', r['owner']) for r in data['restaurants']]
    for role, account in accounts:
        print(f'  {role:<12}{fmt.phone(account["phone"])}', file=out)


def main(argv=None, env=None, out=None):
    import os
    out = out or sys.stdout
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog='python -m app.demo', description=__doc__.split('\n')[0])
    parser.add_argument('--yes', action='store_true', help='confirm that demo rows may be written')
    args = parser.parse_args(argv)
    url = env.get('KE_DATABASE_URL')
    if not url:
        print('Set KE_DATABASE_URL, e.g. postgresql+psycopg://user:pass@host/db', file=out)
        return 2
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    name = make_url(url).database
    if not args.yes:
        print(f'This writes demo accounts and one delivered order into the database "{name}".\n'
              'Run it again with --yes to go ahead.', file=out)
        return 2
    data = seed.load_demo_data()
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            result = run_demo(conn, datetime.now(timezone.utc), data)
    finally:
        engine.dispose()
    print(f'Kigali Eats demo on database "{name}"', file=out)
    _print_result(result, data, out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
