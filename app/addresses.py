"""Saved delivery addresses: a label, an optional landmark, and a pin on the map, one of them the default.

The default is what a customer's orders go to unless they pick somewhere else. At most one address per person is the
default (a unique index in the database says so); the first one saved becomes it, and when the default is deleted the
newest remaining address takes over. A person's addresses are changed one request at a time (their user row is locked),
so the limit and the single default hold even when taps race.

Nothing here prices or approves delivery: whether an address is in range of a restaurant is still decided at checkout.
Times come from the database clock, so the order of a person's addresses never depends on a test or server clock.
"""
import math
import unicodedata
import uuid

from app.auth import text

MAX_SAVED = 10
MAX_LABEL, MAX_LANDMARK = 40, 200
# A box around Rwanda: a delivery pin outside it is a mistake (a swapped latitude and longitude, a stray tap).
RWANDA = {'lat': (-2.9, -1.0), 'lng': (28.8, 31.0)}
MESSAGES = {'label': f'Give the address a short name, up to {MAX_LABEL} letters, such as Home or Work.',
            'landmark': f'Keep the directions to {MAX_LANDMARK} characters or fewer.',
            'place': 'Choose a place in Rwanda on the map, or pick an area.'}
_COLUMNS = 'id, label, landmark, lat, lng, is_default, created_at'


class AddressNotFound(Exception):
    """No such address for this person."""


class TooManyAddresses(Exception):
    def __init__(self):
        super().__init__(f'You can save up to {MAX_SAVED} addresses. Delete one first.')


class AddressError(ValueError):
    def __init__(self, errors):
        super().__init__(next(iter(errors.values())))
        self.errors = errors


def _unwanted(char):
    """Control characters and invisible formatting (a right-to-left override, a zero-width space), and line or paragraph
    separators: text that can change how a label reads or hide what is in it. Accents and ordinary punctuation pass."""
    return unicodedata.category(char) in ('Zl', 'Zp') or unicodedata.category(char).startswith('C')


def _plain(value, limit, required):
    if value is None:
        value = ''
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) > limit or (required and not value) or any(_unwanted(c) for c in value):
        return None
    return value


def _coordinate(value, low, high):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value.strip() if isinstance(value, str) else value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and low <= number <= high else None


def clean(raw):
    """(values, errors). Never repeats what was typed in a message."""
    label = _plain(raw.get('label'), MAX_LABEL, True)
    landmark = _plain(raw.get('landmark'), MAX_LANDMARK, False)
    lat = _coordinate(raw.get('lat'), *RWANDA['lat'])
    lng = _coordinate(raw.get('lng'), *RWANDA['lng'])
    errors = {}
    if label is None:
        errors['label'] = MESSAGES['label']
    if landmark is None:
        errors['landmark'] = MESSAGES['landmark']
    if lat is None or lng is None:
        errors['place'] = MESSAGES['place']
    return {'label': label, 'landmark': landmark, 'lat': lat, 'lng': lng}, errors


def _lock(conn, user_id):
    conn.execute(text('SELECT 1 FROM users WHERE id = :u FOR UPDATE'), {'u': user_id})


def list_for(conn, user_id):
    """The default first, then the newest first."""
    rows = conn.execute(text(f'SELECT {_COLUMNS} FROM customer_addresses WHERE user_id = :u '
                             'ORDER BY is_default DESC, created_at DESC, id'), {'u': user_id}).mappings().all()
    return [dict(r) for r in rows]


def default_for(conn, user_id):
    row = conn.execute(text(f'SELECT {_COLUMNS} FROM customer_addresses WHERE user_id = :u AND is_default'),
                       {'u': user_id}).mappings().first()
    return dict(row) if row else None


def add(conn, user_id, raw, make_default=False):
    """Save an address. The first one is always the default. Raises AddressError (with .errors) for bad input and
    TooManyAddresses at the limit, before writing anything."""
    values, errors = clean(raw)
    if errors:
        raise AddressError(errors)
    _lock(conn, user_id)
    held = conn.execute(text('SELECT COUNT(*) FROM customer_addresses WHERE user_id = :u'), {'u': user_id}).scalar()
    if held >= MAX_SAVED:
        raise TooManyAddresses()
    first = held == 0
    if make_default and not first:
        conn.execute(text('UPDATE customer_addresses SET is_default = false WHERE user_id = :u AND is_default'),
                     {'u': user_id})
    row = conn.execute(text(
        'INSERT INTO customer_addresses (id, user_id, label, landmark, lat, lng, is_default, created_at) '
        f'VALUES (:i, :u, :label, :landmark, :lat, :lng, :d, clock_timestamp()) RETURNING {_COLUMNS}'),
        {'i': str(uuid.uuid4()), 'u': user_id, 'd': first or bool(make_default), **values}).mappings().one()
    return dict(row)


def set_default(conn, user_id, address_id):
    _lock(conn, user_id)
    row = conn.execute(text(f'SELECT {_COLUMNS} FROM customer_addresses WHERE id = :i AND user_id = :u'),
                       {'i': address_id, 'u': user_id}).mappings().first()
    if row is None:
        raise AddressNotFound('Address not found')
    conn.execute(text('UPDATE customer_addresses SET is_default = false WHERE user_id = :u AND is_default'),
                 {'u': user_id})
    conn.execute(text('UPDATE customer_addresses SET is_default = true WHERE id = :i'), {'i': address_id})
    return {**dict(row), 'is_default': True}


def remove(conn, user_id, address_id):
    """Delete an address. If it was the default, the newest remaining one becomes the default."""
    _lock(conn, user_id)
    row = conn.execute(text('SELECT is_default FROM customer_addresses WHERE id = :i AND user_id = :u'),
                       {'i': address_id, 'u': user_id}).mappings().first()
    if row is None:
        raise AddressNotFound('Address not found')
    conn.execute(text('DELETE FROM customer_addresses WHERE id = :i'), {'i': address_id})
    if row['is_default']:
        conn.execute(text('UPDATE customer_addresses SET is_default = true WHERE id = ('
                          'SELECT id FROM customer_addresses WHERE user_id = :u ORDER BY created_at DESC, id LIMIT 1)'),
                     {'u': user_id})
