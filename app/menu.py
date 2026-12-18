"""Menu editing: change a dish's price or mark it sold out.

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
import os
from dataclasses import dataclass
from pathlib import Path

from app.audit import record_catalog_event
from app.auth import text  # lazy sqlalchemy import, so config and price rules work without it

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'menu.json'
ENV_CONFIG_PATH = 'KE_MENU_CONFIG'


class MenuItemNotFound(LookupError):
    """No such dish, or not on a restaurant this user owns."""


@dataclass(frozen=True)
class MenuConfig:
    price_step_rwf: int
    min_price_rwf: int
    max_price_rwf: int = 1_000_000

    def __post_init__(self):
        if type(self.price_step_rwf) is not int or self.price_step_rwf < 1:
            raise ValueError(f'price_step_rwf must be a whole number of at least 1, got {self.price_step_rwf!r}')
        if type(self.min_price_rwf) is not int or self.min_price_rwf < 0:
            raise ValueError(f'min_price_rwf must be a whole number, 0 or more, got {self.min_price_rwf!r}')
        if type(self.max_price_rwf) is not int or self.max_price_rwf < max(self.min_price_rwf, 1):
            raise ValueError(f'max_price_rwf must be a whole number above min_price_rwf, got {self.max_price_rwf!r}')


def load_menu_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    keys = {'price_step_rwf', 'min_price_rwf', 'max_price_rwf'}
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError(f'{path}: keys must be exactly {sorted(keys)}')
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
