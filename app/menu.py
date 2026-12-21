"""Menu editing: add a dish, change its price or mark it sold out.

Rules (docs/build-plan.md, both still open for the team to confirm):
- A price is a whole number of RWF, a multiple of price_step_rwf, at least
  min_price_rwf and at most max_price_rwf. All three come from config/menu.json
  (or $KE_MENU_CONFIG).
- Only the restaurant's owner may edit. Another owner's dish, or one that does
  not exist, gets the same "not found" answer.
- A sold-out dish is refused by quotes and orders on the server (placement.py).
  Carts live on the client, so there is nothing to remove server-side.
- Orders already placed keep the price and name they were made with.

update_item runs in the caller's transaction and raises before writing, so a
bad price never leaves a half-applied edit.
"""
import json
import uuid
import os
from dataclasses import dataclass
from pathlib import Path

from app.audit import record_catalog_event
from app.auth import text  # lazy sqlalchemy import, so config and price rules work without it

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'menu.json'
ENV_CONFIG_PATH = 'KE_MENU_CONFIG'
PHOTO_BYTES_LIMIT = 8_000_000  # the request-size limit leaves room for no more


class MenuItemNotFound(LookupError):
    """No such dish, or not on a restaurant this user owns."""


@dataclass(frozen=True)
class MenuConfig:
    price_step_rwf: int
    min_price_rwf: int
    max_price_rwf: int = 1_000_000
    photo_max_bytes: int = 8_000_000  # what an owner may upload: a phone photo as it is
    photo_max_side_px: int = 1200     # then shrunk to this on its longer side, so menus stay quick on mobile data
    photo_quality: int = 82           # JPEG quality of the shrunk photo

    def __post_init__(self):
        if type(self.price_step_rwf) is not int or self.price_step_rwf < 1:
            raise ValueError(f'price_step_rwf must be a whole number of at least 1, got {self.price_step_rwf!r}')
        if type(self.min_price_rwf) is not int or self.min_price_rwf < 0:
            raise ValueError(f'min_price_rwf must be a whole number, 0 or more, got {self.min_price_rwf!r}')
        if type(self.max_price_rwf) is not int or self.max_price_rwf < max(self.min_price_rwf, 1):
            raise ValueError(f'max_price_rwf must be a whole number above min_price_rwf, got {self.max_price_rwf!r}')
        if type(self.photo_max_bytes) is not int or not 1 <= self.photo_max_bytes <= PHOTO_BYTES_LIMIT:
            raise ValueError(f'photo_max_bytes must be a whole number from 1 to {PHOTO_BYTES_LIMIT}, '
                             f'got {self.photo_max_bytes!r}')
        if type(self.photo_max_side_px) is not int or not 320 <= self.photo_max_side_px <= 4000:
            raise ValueError(f'photo_max_side_px must be a whole number from 320 to 4000, got {self.photo_max_side_px!r}')
        if type(self.photo_quality) is not int or not 40 <= self.photo_quality <= 95:
            raise ValueError(f'photo_quality must be a whole number from 40 to 95, got {self.photo_quality!r}')


def load_menu_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    keys = {'price_step_rwf', 'min_price_rwf', 'max_price_rwf'}
    optional = {'photo_max_bytes', 'photo_max_side_px', 'photo_quality'}
    if not isinstance(data, dict) or not keys <= set(data) <= keys | optional:
        raise ValueError(f'{path}: keys must be {sorted(keys)}, and optionally {sorted(optional)}')
    return MenuConfig(**data)


def check_price(price_rwf, cfg):
    if type(price_rwf) is not int:
        raise ValueError('Price must be a whole number of RWF')
    if price_rwf < cfg.min_price_rwf:
        raise ValueError(f'Price must be at least {cfg.min_price_rwf} RWF')
    if price_rwf > cfg.max_price_rwf:
        raise ValueError(f'Price must be at most {cfg.max_price_rwf:,} RWF')
    if price_rwf % cfg.price_step_rwf:
        raise ValueError(f'Price must be a multiple of {cfg.price_step_rwf} RWF')
    return price_rwf


def update_item(conn, owner_id, item_id, cfg, price_rwf=None, available=None):
    """Change price and/or availability. Returns the dish as the customer sees it."""
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')
    if price_rwf is None and available is None:
        raise ValueError('Nothing to change: send price_rwf and/or available')
    if price_rwf is not None:
        check_price(price_rwf, cfg)
    if available is not None and type(available) is not bool:
        raise ValueError('available must be true or false')
    row = conn.execute(text(
        'SELECT m.id, m.name, m.price_rwf, m.available FROM menu_items m '
        'JOIN restaurants r ON r.id = m.restaurant_id WHERE m.id = :i AND r.owner_id = :o FOR UPDATE OF m'),
        {'i': item_id, 'o': owner_id}).mappings().first()
    if row is None:
        raise MenuItemNotFound('Menu item not found')
    new_price = row['price_rwf'] if price_rwf is None else price_rwf
    new_available = row['available'] if available is None else available
    conn.execute(text('UPDATE menu_items SET price_rwf = :p, available = :a WHERE id = :i'),
                 {'p': new_price, 'a': new_available, 'i': item_id})
    if new_price != row['price_rwf']:
        record_catalog_event(conn, owner_id, 'menu_item', item_id, 'price_changed',
                             str(row['price_rwf']), str(new_price))
    if new_available != row['available']:
        record_catalog_event(conn, owner_id, 'menu_item', item_id, 'availability_changed',
                             str(row['available']).lower(), str(new_available).lower())
    return {'id': row['id'], 'name': row['name'], 'price_rwf': new_price, 'available': new_available}


MIN_NAME, MAX_NAME = 2, 60


def check_name(value):
    """A dish name: 2 to 60 characters of plain text, spaces at either end dropped."""
    if type(value) is not str:
        raise ValueError('The dish name must be text.')
    if any(ord(ch) < 32 for ch in value):
        raise ValueError('The dish name cannot contain control characters.')
    value = ' '.join(value.split())
    if len(value) < MIN_NAME:
        raise ValueError('Give the dish a name of at least 2 letters.')
    if len(value) > MAX_NAME:
        raise ValueError(f'Keep the dish name to {MAX_NAME} characters or fewer.')
    return value


def add_item(conn, owner_id, restaurant_id, cfg, name, price_rwf, category, description='', ingredients_raw=''):
    """Add a dish to a restaurant this user owns. It is on sale at once. Every field is checked before
    anything is written; a restaurant the user does not own gets the same "not found" as one that does not
    exist. Returns the dish."""
    from app import dish_details  # dish_details has no menu import, so this cannot loop
    from app.restaurants import RestaurantNotYours
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')
    owned = conn.execute(text('SELECT id FROM restaurants WHERE id = :r AND owner_id = :o FOR UPDATE'),
                         {'r': restaurant_id, 'o': owner_id}).first()
    if owned is None:
        raise RestaurantNotYours('Restaurant not found')
    name = check_name(name)
    check_price(price_rwf, cfg)
    category = dish_details.check_category(category)
    description = dish_details.check_description(description)
    ingredients = dish_details.parse_ingredients(ingredients_raw)
    taken = conn.execute(text('SELECT 1 FROM menu_items WHERE restaurant_id = :r AND lower(name) = lower(:n)'),
                         {'r': restaurant_id, 'n': name}).first()
    if taken:  # the restaurant row lock above keeps two adds of the same name from both passing
        raise ValueError(f'You already have a dish called {name}.')
    item_id = 'm-' + uuid.uuid4().hex
    conn.execute(text(
        'INSERT INTO menu_items (id, restaurant_id, name, price_rwf, available, category, description, ingredients) '
        'VALUES (:i, :r, :n, :p, true, :c, :d, :g)'),
        {'i': item_id, 'r': restaurant_id, 'n': name, 'p': price_rwf, 'c': category, 'd': description,
         'g': ', '.join(ingredients)})
    record_catalog_event(conn, owner_id, 'menu_item', item_id, 'item_added', None, f'{name} · {price_rwf}')
    return {'id': item_id, 'restaurant_id': restaurant_id, 'name': name, 'price_rwf': price_rwf, 'available': True,
            'category': category, 'description': description, 'ingredients': ingredients}


def list_owner_menu(conn, owner_id):
    """Every dish on every restaurant this user owns, sold-out ones included, with the ids
    the edit call needs. Ordered by restaurant, then dish."""
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')
    rows = conn.execute(text(
        'SELECT r.id AS restaurant_id, r.name AS restaurant_name, m.id, m.name, m.price_rwf, m.available '
        'FROM menu_items m JOIN restaurants r ON r.id = m.restaurant_id WHERE r.owner_id = :o '
        'ORDER BY r.id, m.id'), {'o': owner_id}).mappings().all()
    return [dict(r) for r in rows]
