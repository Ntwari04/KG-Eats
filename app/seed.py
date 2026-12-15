"""Demo seed data, from config/demo.json (or $KE_DEMO_CONFIG).

Gives an empty database something to show: an admin, a customer, an approved courier,
two restaurants with their owners, located and with a menu each. Everything is data
in the file, so no phone number, rate or price is written in code.

Seeding is safe to repeat. A row that already exists (same id or phone) is left exactly
as it is, so a price an owner changed or a dish they marked sold out is never put back.
The courier goes through the real KYC steps (apply, then an admin approves), so the
audit trail is the same as for a real courier.
"""
import json
import os
from pathlib import Path

from app import availability, dish_details, kyc
from app.auth import normalize_phone, text
from app.menu import check_price, load_menu_config
from app.web.config import load_web_config

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'demo.json'
ENV_CONFIG_PATH = 'KE_DEMO_CONFIG'

_TOP = {'admin', 'customers', 'couriers', 'restaurants', 'demo_order'}
_ORDER = {'customer_id', 'restaurant_id', 'courier_id', 'items', 'customer_area', 'landmark', 'tip_rwf', 'payer_phone'}


def _exact(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f'{label} needs exactly these keys: {", ".join(sorted(keys))}')
    return value


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label} must be text')
    return value.strip()


def _whole(value, label, minimum, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f'{label} must be a whole number, at least {minimum}'
                         + (f' and at most {maximum}' if maximum is not None else ''))
    return value


def _account(value, extra, label):
    _exact(value, {'id', 'phone', *extra}, label)
    return {**value, 'id': _text(value['id'], f'{label} id'), 'phone': normalize_phone(value['phone'])}


def load_demo_data(path=None):
    """Read and check the file. Raises ValueError with a plain message if anything is off."""
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    raw = json.loads(path.read_text(encoding='utf-8'))
    _exact(raw, _TOP, str(path))
    menu_rules, areas = load_menu_config(), {a.name for a in load_web_config().areas}
    data = {'admin': _account(raw['admin'], (), 'admin')}
    if not isinstance(raw['customers'], list) or not isinstance(raw['couriers'], list) \
            or not isinstance(raw['restaurants'], list) or not raw['restaurants']:
        raise ValueError('customers, couriers and restaurants must be lists, with at least one restaurant')
    data['customers'] = [_account(c, (), 'customer') for c in raw['customers']]
    data['couriers'] = []
    for c in raw['couriers']:
        c = _account(c, {'full_name', 'vehicle', 'payout_phone'}, 'courier')
        if c['vehicle'] not in kyc.VEHICLES:
            raise ValueError(f'Unknown vehicle: {c["vehicle"]!r}')
        data['couriers'].append({**c, 'full_name': _text(c['full_name'], 'courier name'),
                                 'payout_phone': normalize_phone(c['payout_phone'])})
    data['restaurants'] = []
    for r in raw['restaurants']:
        _exact(r, {'id', 'owner', 'name', 'commission_bps', 'area', 'menu'}, 'restaurant')
        if r['area'] not in areas:
            raise ValueError(f'Unknown area: {r["area"]!r}')
        if not isinstance(r['menu'], list) or not r['menu']:
            raise ValueError('Each restaurant needs at least one dish')
        menu = []
        for item in r['menu']:
            _exact(item, {'id', 'name', 'price_rwf', 'description', 'ingredients'}, 'dish')
            description = dish_details.check_description(item['description'] if type(item['description']) is str else '')
            ingredients = dish_details.parse_ingredients(item['ingredients'])  # same limits as an owner's edit
            if not description or not ingredients:
                raise ValueError(f'Dish {item["name"]!r} needs a description and at least one ingredient, so its '
                                 'details screen is never empty')
            menu.append({'id': _text(item['id'], 'dish id'), 'name': _text(item['name'], 'dish name'),
                         'price_rwf': check_price(item['price_rwf'], menu_rules),
                         'description': description, 'ingredients': ', '.join(ingredients)})
        data['restaurants'].append({
            'id': _text(r['id'], 'restaurant id'), 'owner': _account(r['owner'], (), 'owner'),
            'name': _text(r['name'], 'restaurant name'), 'area': r['area'],
            'commission_bps': _whole(r['commission_bps'], 'commission_bps', 0, 10_000), 'menu': menu})
    order = _exact(raw['demo_order'], _ORDER, 'demo_order')
    if order['customer_area'] not in areas:
        raise ValueError(f'Unknown area: {order["customer_area"]!r}')
    restaurant = next((r for r in data['restaurants'] if r['id'] == order['restaurant_id']), None)
    if restaurant is None:
        raise ValueError('demo_order restaurant_id is not a seeded restaurant')
    if order['customer_id'] not in [c['id'] for c in data['customers']]:
        raise ValueError('demo_order customer_id is not a seeded customer')
    if order['courier_id'] not in [c['id'] for c in data['couriers']]:
        raise ValueError('demo_order courier_id is not a seeded courier')
    if not isinstance(order['items'], list) or not order['items']:
        raise ValueError('demo_order needs at least one item')
    items = []
    for item in order['items']:
        _exact(item, {'item_id', 'quantity'}, 'demo_order item')
        if item['item_id'] not in [m['id'] for m in restaurant['menu']]:
            raise ValueError(f'demo_order item {item["item_id"]!r} is not on that restaurant\'s menu')
        items.append({'item_id': item['item_id'], 'quantity': _whole(item['quantity'], 'quantity', 1, 20)})
    normalize_phone(order['payer_phone'])
    data['demo_order'] = {**order, 'items': items, 'landmark': _text(order['landmark'], 'landmark'),
                          'tip_rwf': _whole(order['tip_rwf'], 'tip_rwf', 0)}
    everyone = [data['admin']] + data['customers'] + data['couriers'] + [r['owner'] for r in data['restaurants']]
    for field in ('id', 'phone'):
        values = [p[field] for p in everyone]
        if len(set(values)) != len(values):
            raise ValueError(f'Every account needs its own {field}')
    shop_ids = [r['id'] for r in data['restaurants']] + [m['id'] for r in data['restaurants'] for m in r['menu']]
    if len(set(shop_ids)) != len(shop_ids) or set(shop_ids) & {p['id'] for p in everyone}:
        raise ValueError('Restaurant and dish ids must be different from each other and from account ids')
    return data


def _insert(conn, sql, **params):
    return conn.execute(text(sql + ' ON CONFLICT DO NOTHING'), params).rowcount


def seed_demo(conn, now, data=None, web_cfg=None):
    """Create what is missing. Returns how many rows of each kind were created this time."""
    data = data or load_demo_data()
    web_cfg = web_cfg or load_web_config()
    spots = {a.name: a for a in web_cfg.areas}
    made = {'users': 0, 'restaurants': 0, 'menu_items': 0, 'couriers': 0}

    def user(account, role):
        made['users'] += _insert(conn, 'INSERT INTO users (id, role, phone) VALUES (:i, :r, :p)',
                                 i=account['id'], r=role, p=account['phone'])

    user(data['admin'], 'admin')
    for c in data['customers']:
        user(c, 'customer')
    for r in data['restaurants']:
        user(r['owner'], 'restaurant')
        spot = spots[r['area']]
        made['restaurants'] += _insert(
            conn, 'INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) '
                  'VALUES (:i, :o, :n, :c, :a, :b)',
            i=r['id'], o=r['owner']['id'], n=r['name'], c=r['commission_bps'], a=spot.lat, b=spot.lng)
        for m in r['menu']:
            made['menu_items'] += _insert(
                conn, 'INSERT INTO menu_items (id, restaurant_id, name, price_rwf, available, description, ingredients) '
                      'VALUES (:i, :r, :n, :p, true, :d, :g)',
                i=m['id'], r=r['id'], n=m['name'], p=m['price_rwf'], d=m['description'], g=m['ingredients'])
    for c in data['couriers']:
        user(c, 'customer')  # becomes a courier only when approved, as for anyone else
        if kyc.get_application(conn, c['id']) is not None:
            continue
        documents = {kind: f'demo/{kind}-{c["id"]}.jpg' for kind in sorted(kyc.required_documents(c['vehicle']))}
        kyc.submit_application(conn, c['id'], c['full_name'], c['vehicle'], c['payout_phone'], documents, now)
        kyc.approve_courier(conn, data['admin']['id'], c['id'], None, now)
        availability.set_online(conn, c['id'], True, now)  # the demo couriers are ready for orders
        made['couriers'] += 1
    return made
