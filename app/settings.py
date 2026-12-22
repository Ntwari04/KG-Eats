"""Settings admins change on the Settings page, on top of the config files.

The config files (config/*.json) stay the starting values. An admin's change is saved in the settings table and
wins over the file from then on; every change is logged in setting_changes with who, when, the old and new value and
an optional reason. A change applies to quotes and orders made after it: placed orders keep the fee, commission and
courier pay they were placed with (they store their own).

Each site is its own process, so each one re-reads the table at most every TTL_SECONDS (and at once after a change it
saved itself). One request sees one set of values from start to end (begin_request), so a quote never mixes an old
base fee with a new per-km rate.

SETTINGS lists every setting an admin may change, with a fixed allowed range. Changing a range is a code change on
purpose: a typo on the page cannot set a 300% commission or a delivery fee of a million.
"""
import contextvars
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, fields, replace
from types import SimpleNamespace
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from app import notifications
from app.auth import normalize_phone

log = logging.getLogger('kigali_eats.settings')

TTL_SECONDS = 5
REASON_MAX = 300
HISTORY_LIMIT = 50
COMMISSION_KEY = 'restaurant.commission_bps'

GROUPS = {'service': 'Ordering', 'money': 'Money', 'operations': 'Operations', 'contact': 'Areas and contact',
          'reviews': 'Reviews and retention', 'limits': 'Sign-in and menu limits', 'wallet': 'Wallet and uploads'}

# Rwanda, with a little room at the borders: an area point outside it is a typo
LAT_RANGE, LNG_RANGE = (-2.9, -1.0), (28.8, 30.95)
MAX_AREAS = 30
MAX_TIP_PRESETS = 5
NUMERIC = ('rwf', 'metres', 'minutes', 'seconds', 'days', 'hours', 'count', 'megabytes', 'pixels')
# the server fixes its request-size cap when it starts (app/api.py), so these can be lowered here but not raised above
# the config file's value: raising them needs a new file and a restart
CAPPED_BY_FILE = ('documents.max_bytes', 'menu.photo_max_bytes')


@dataclass(frozen=True)
class Setting:
    key: str     # '<config>.<field>', for example 'pricing.delivery_base_rwf'
    group: str   # a key of GROUPS
    label: str
    unit: str    # rwf, percent, NUMERIC, tips, areas, phone, text, email, switch, clock
    lo: int = 0
    hi: int = 0
    help: str = ''
    scale: int = 1  # the config holds the typed number times this: minutes typed, seconds kept (60)

    @property
    def config(self):
        return self.key.split('.', 1)[0]

    @property
    def field(self):
        return self.key.split('.', 1)[1]


SETTINGS = (
    # money
    Setting('pricing.delivery_base_rwf', 'money', 'Delivery fee: base', 'rwf', 0, 10_000,
            'What every customer pays for delivery before distance.'),
    Setting('pricing.delivery_per_km_rwf', 'money', 'Delivery fee: per km', 'rwf', 0, 5_000),
    Setting('pricing.courier_base_rwf', 'money', 'Courier pay: base', 'rwf', 0, 10_000,
            'What the courier earns for each delivery before distance.'),
    Setting('pricing.courier_per_km_rwf', 'money', 'Courier pay: per km', 'rwf', 0, 5_000),
    Setting('onboarding.default_commission_bps', 'money', 'Commission for new restaurants', 'percent', 0, 5_000,
            'The starting value when you approve a restaurant. Existing restaurants keep theirs.'),
    Setting('onboarding.max_commission_bps', 'money', 'Highest commission', 'percent', 100, 5_000,
            'No restaurant can be given more than this.'),
    Setting('delivery.min_order_rwf', 'money', 'Minimum order (food)', 'rwf', 0, 100_000, '0 means no minimum.'),
    Setting('delivery.max_tip_rwf', 'money', 'Highest tip', 'rwf', 0, 50_000),
    Setting('delivery.road_margin_bps', 'money', 'Margin on road distances', 'percent', 0, 5_000,
            'Added to the road distance the router measures.'),
    Setting('delivery.safety_margin_bps', 'money', 'Margin on straight-line distances', 'percent', 0, 5_000,
            'Added when the router is down and the straight line is used.'),
    Setting('promos.max_percent_bps', 'money', 'Promo codes: highest percentage', 'percent', 100, 9_000),
    Setting('promos.max_discount_rwf', 'money', 'Promo codes: highest amount off', 'rwf', 500, 200_000),
    # operations
    Setting('delivery.max_delivery_distance_m', 'operations', 'Delivery radius', 'metres', 1_000, 30_000,
            'Restaurants further than this from the customer are not offered.'),
    Setting('web.tip_presets_rwf', 'operations', 'Tip buttons at checkout', 'tips', 0, 50_000,
            'Up to 5 amounts, separated by commas. Include 0 for no tip.'),
    Setting('payments.payment_timeout_seconds', 'operations', 'Time to approve a payment', 'seconds', 30, 900,
            'A payment not approved on the phone in this time fails.'),
    Setting('operations.offer_radius_m', 'operations', 'Offer radius', 'metres', 500, 30_000,
            'New orders go first to online couriers this close to the restaurant.'),
    Setting('operations.no_courier_minutes', 'operations', 'Alert: no courier after', 'minutes', 1, 240,
            'Also when an order nobody near has taken is offered to every online courier.'),
    Setting('operations.restaurant_slow_minutes', 'operations', 'Alert: restaurant slow to accept after',
            'minutes', 1, 240),
    Setting('operations.late_order_minutes', 'operations', 'Alert: order late after', 'minutes', 10, 480),
    Setting('operations.live_orders_limit', 'operations', 'Orders on the live board', 'count', 5, 200),
    Setting('operations.sweep_stale_minutes', 'operations', 'Alert: payment checks stopped after', 'minutes', 1, 60),
    # areas and contact
    Setting('web.areas', 'contact', 'Areas customers can pick', 'areas', 1, MAX_AREAS,
            'One area per line: name, latitude, longitude. For example: Kimironko, -1.9490, 30.1260'),
    Setting('web.support_whatsapp', 'contact', 'Support WhatsApp number', 'phone', help='Leave empty for none.'),
    Setting('web.company_name', 'contact', 'Company name', 'text', 1, 100, 'Shown in the privacy notice.'),
    Setting('web.contact_email', 'contact', 'Contact email', 'email', help='Leave empty for none.'),
    # reviews and retention
    Setting('reviews.min_ratings_shown', 'reviews', 'Ratings before an average shows', 'count', 1, 50),
    Setting('reviews.comments_shown', 'reviews', 'Comments shown per restaurant', 'count', 1, 50),
    Setting('retention.notifications_days', 'reviews', 'Keep notifications for', 'days', 7, 365),
    Setting('retention.auth_events_days', 'reviews', 'Keep sign-in records for', 'days', 30, 730),
    Setting('retention.rejected_photos_days', 'reviews', 'Keep photos of rejected applicants for', 'days', 1, 365),
    Setting('retention.unused_photos_days', 'reviews', 'Keep unused uploads for', 'days', 1, 90),
    Setting('retention.courier_positions_hours', 'reviews', 'Keep courier positions for', 'hours', 1, 168),
    # ordering
    Setting('service.ordering_paused', 'service', 'Pause all new orders', 'switch',
            help='Customers can still look around; orders already placed carry on as usual.'),
    Setting('service.pause_message', 'service', 'Message while paused', 'text', 0, 200,
            'What customers read, for example: Heavy rain, we are back at 18:00. Leave empty for our own words.'),
    Setting('service.opens_at', 'service', 'Orders open at', 'clock', help='Kigali time, for example 07:00.'),
    Setting('service.closes_at', 'service', 'Orders close at', 'clock',
            help='The same time as opening means all day. Before the opening time runs past midnight.'),
    # sign-in and menu limits (a code's length and a PIN's length stay in the files: changing them would break the
    # codes and PINs people already have)
    Setting('auth.code_ttl_seconds', 'limits', 'A sign-in code works for', 'minutes', 1, 30, scale=60),
    Setting('auth.max_attempts', 'limits', 'Wrong codes before a lock', 'count', 3, 10),
    Setting('auth.lockout_seconds', 'limits', 'Lock after too many wrong codes', 'minutes', 1, 1440, scale=60),
    Setting('auth.max_code_requests_per_hour', 'limits', 'Codes an hour: one number from one place', 'count', 1, 20),
    Setting('auth.max_code_requests_per_number_per_hour', 'limits', 'Codes an hour: one number in all', 'count',
            1, 50),
    Setting('auth.max_code_requests_per_address_per_hour', 'limits', 'Codes an hour: one place for any numbers',
            'count', 1, 200, 'A place is an internet address; a shared office or cafe counts as one.'),
    Setting('auth.session_ttl_seconds', 'limits', 'Stay signed in for', 'days', 1, 90, scale=86_400,
            help='Sessions started before a change keep their old length.'),
    Setting('menu.price_step_rwf', 'limits', 'Dish prices: step', 'rwf', 1, 5_000,
            'Prices must be a multiple of this, for example 100.'),
    Setting('menu.min_price_rwf', 'limits', 'Dish prices: lowest', 'rwf', 0, 100_000),
    Setting('menu.max_price_rwf', 'limits', 'Dish prices: highest', 'rwf', 1_000, 1_000_000),
    Setting('menu.photo_max_bytes', 'limits', 'Dish photos: largest upload', 'megabytes', 1, 8, scale=1_000_000),
    Setting('menu.photo_max_side_px', 'limits', 'Dish photos: shrunk to', 'pixels', 640, 2_400,
            'The longer side, after upload.'),
    Setting('menu.photo_quality', 'limits', 'Dish photos: quality', 'count', 60, 95,
            'Higher is sharper and slower on mobile data.'),
    # wallet and uploads (the wallet itself is switched on or off in its file: that waits on the licence decision)
    Setting('wallet.min_top_up_rwf', 'wallet', 'Wallet: smallest top-up', 'rwf', 100, 50_000),
    Setting('wallet.max_top_up_rwf', 'wallet', 'Wallet: largest top-up', 'rwf', 1_000, 2_000_000),
    Setting('wallet.max_balance_rwf', 'wallet', 'Wallet: highest balance', 'rwf', 10_000, 5_000_000),
    Setting('wallet.pin_max_attempts', 'wallet', 'Wallet: wrong PINs before a lock', 'count', 3, 10),
    Setting('wallet.pin_lockout_seconds', 'wallet', 'Wallet: lock after too many wrong PINs', 'minutes', 1, 1440,
            scale=60),
    Setting('documents.max_bytes', 'wallet', 'Courier documents: largest photo', 'megabytes', 1, 8,
            scale=1_000_000),
    Setting('documents.max_files_per_user', 'wallet', 'Courier documents: photos per person', 'count', 4, 50),
)
BY_KEY = {s.key: s for s in SETTINGS}
CONFIGS = sorted({s.config for s in SETTINGS})

UNIT_WORDS = {'metres': 'm', 'minutes': 'min', 'seconds': 's', 'days': 'days', 'hours': 'hours', 'count': '',
              'megabytes': 'MB', 'pixels': 'px'}
SUFFIX = {'rwf': 'RWF', 'percent': '%', 'metres': 'm', 'minutes': 'min', 'seconds': 's', 'days': 'days',
          'hours': 'hours', 'megabytes': 'MB', 'pixels': 'px'}


class SettingsError(ValueError):
    """One or more values were refused; .messages lists them in page order."""

    def __init__(self, messages):
        self.messages = list(messages)
        super().__init__(' '.join(self.messages))


class RestaurantNotFound(LookupError):
    pass


# --- reading what an admin typed -------------------------------------------------------------------------------
def _whole(raw, what):
    cleaned = str(raw).strip().replace(',', '').replace(' ', '')
    if not cleaned.isascii() or not cleaned.isdigit():
        raise ValueError(f'{what}: enter a whole number.')
    return int(cleaned)


def parse_percent(raw, what):
    """'12.5' -> 1250 basis points. Plain digits with at most two decimals (no 1e1, no signs); no floats."""
    cleaned = str(raw).strip().rstrip('%').strip()
    if not re.fullmatch(r'[0-9]{1,6}(\.[0-9]{1,2})?', cleaned):
        raise ValueError(f'{what}: enter a percentage such as 15 or 12.5.')
    return int(Decimal(cleaned) * 100)


def _no_control(raw, what):
    """Text with a control character (a NUL cannot even be stored) is refused in words, not with an error page."""
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', str(raw)):
        raise ValueError(f'{what} cannot contain control characters.')
    return raw


def bound(setting, value):
    """One end of a setting's range (in the unit typed), in words (a tip button's range is in RWF)."""
    return f'{value:,} RWF' if setting.unit == 'tips' else shown(setting, value * setting.scale)


def _in_range(setting, value):
    if not setting.lo <= value <= setting.hi:
        raise ValueError(f'{setting.label}: choose from {bound(setting, setting.lo)} to {bound(setting, setting.hi)}.')
    return value


def _coordinate(raw, low, high):
    try:
        value = Decimal(raw.strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or not Decimal(str(low)) <= value <= Decimal(str(high)):
        return None
    return float(value)


def _areas(setting, raw):
    lines = [line for line in str(raw).replace('\r', '').split('\n') if line.strip()]
    if not lines:
        raise ValueError(f'{setting.label}: give at least one area.')
    if len(lines) > MAX_AREAS:
        raise ValueError(f'{setting.label}: at most {MAX_AREAS} areas.')
    areas, names = [], set()
    for n, line in enumerate(lines, 1):
        parts = [p.strip() for p in line.split(',')]
        if len(parts) != 3:
            raise ValueError(f'{setting.label}, line {n}: write it as name, latitude, longitude.')
        name = parts[0]
        if not name or len(name) > 40 or re.search(r'[<>]', name):
            raise ValueError(f'{setting.label}, line {n}: the name must be 1 to 40 characters, without < or >.')
        lat, lng = _coordinate(parts[1], *LAT_RANGE), _coordinate(parts[2], *LNG_RANGE)
        if lat is None or lng is None:
            raise ValueError(f'{setting.label}, line {n}: that point is not in Rwanda. '
                             'Latitude is about -1.9 and longitude about 30.1 in Kigali.')
        if name.lower() in names:
            raise ValueError(f'{setting.label}, line {n}: "{name}" is listed twice.')
        names.add(name.lower())
        areas.append({'name': name, 'lat': lat, 'lng': lng})
    return areas


def parse(setting, raw):
    """What an admin typed for `setting`, as the value to store (JSON-ready). Raises ValueError with a sentence."""
    unit = setting.unit
    _no_control(raw, setting.label)
    if unit == 'percent':
        return _in_range(setting, parse_percent(raw, setting.label))
    if unit in NUMERIC:
        return _in_range(setting, _whole(raw, setting.label)) * setting.scale
    if unit == 'switch':
        value = str(raw).strip().lower()
        if value not in ('on', 'off'):
            raise ValueError(f'{setting.label}: choose on or off.')
        return value == 'on'
    if unit == 'clock':
        value = str(raw).strip()
        if re.fullmatch(r'[0-9]:[0-5][0-9]', value):
            value = '0' + value
        if not re.fullmatch(r'([01][0-9]|2[0-3]):[0-5][0-9]', value):
            raise ValueError(f'{setting.label}: enter a time such as 07:00 or 23:30.')
        return value
    if unit == 'tips':
        parts = str(raw).replace(' ', '').split(',')
        if any(not p for p in parts):
            raise ValueError(f'{setting.label}: write the amounts with one comma between each.')
        if not 1 <= len(parts) <= MAX_TIP_PRESETS:
            raise ValueError(f'{setting.label}: give 1 to {MAX_TIP_PRESETS} amounts, separated by commas.')
        tips = [_in_range(setting, _whole(p, setting.label)) for p in parts]
        if len(set(tips)) != len(tips):
            raise ValueError(f'{setting.label}: each amount once.')
        return tips
    if unit == 'areas':
        return _areas(setting, raw)
    if unit == 'phone':
        value = str(raw).strip()
        if not value:
            return ''
        try:
            return normalize_phone(value)
        except ValueError:
            raise ValueError(f'{setting.label}: enter a Rwandan mobile number such as 0788 123 456, or leave it empty.')
    if unit == 'text':
        value = str(raw).strip()
        if not setting.lo <= len(value) <= setting.hi or re.search(r'[<>]', value):
            raise ValueError(f'{setting.label}: {setting.lo} to {setting.hi} characters, without < or >.')
        return value
    if unit == 'email':
        value = str(raw).strip().lower()
        if value and (len(value) > 254 or not re.fullmatch(r'[^@\s"<>]+@[^@\s"<>]+\.[^@\s"<>]+', value)):
            raise ValueError(f'{setting.label}: enter an address such as help@example.com, or leave it empty.')
        return value
    raise ValueError(f'{setting.label}: unknown kind of setting')


# --- showing values ------------------------------------------------------------------------------------------
def _percent_text(bps):
    whole, part = divmod(bps, 100)
    return f'{whole}' if not part else f'{whole}.{part:02d}'.rstrip('0')


def stored(setting, value):
    """A config value (tuples of areas and all) as the JSON the table stores."""
    if setting.unit == 'areas':
        return [a if isinstance(a, dict) else {'name': a.name, 'lat': a.lat, 'lng': a.lng} for a in value]
    if setting.unit == 'tips':
        return list(value)
    return value


def form_value(setting, value):
    """The value as the form field shows it, ready to edit."""
    value = stored(setting, value)
    if setting.unit == 'percent':
        return _percent_text(value)
    if setting.unit == 'tips':
        return ', '.join(str(t) for t in value)
    if setting.unit == 'areas':
        return '\n'.join(f"{a['name']}, {a['lat']:.4f}, {a['lng']:.4f}" for a in value)
    if setting.unit == 'switch':
        return 'on' if value else 'off'
    if setting.unit in NUMERIC and value is not None:
        return str(value // setting.scale)
    return '' if value is None else str(value)


def shown(setting, value):
    """The value in words, for ranges, the log and the page."""
    value = stored(setting, value)
    unit = setting.unit
    if unit == 'percent':
        return _percent_text(value) + '%'
    if unit == 'rwf':
        return f'{value:,} RWF'
    if unit == 'tips':
        return ', '.join(f'{t:,}' for t in value) + ' RWF'
    if unit == 'areas':
        return f"{len(value)} area{'s' if len(value) != 1 else ''}: " + ', '.join(a['name'] for a in value)
    if unit == 'switch':
        return 'On' if value else 'Off'
    if unit in UNIT_WORDS:
        if value is None:
            return '(no limit)'
        value //= setting.scale
        word = UNIT_WORDS[unit]
        if value == 1 and word in ('days', 'hours'):
            word = word[:-1]
        return f'{value:,} {word}'.strip()
    return value if value else '(none)'


# --- building configs from the files and the table -------------------------------------------------------------
def _config_value(setting, value):
    """A stored JSON value as the config dataclass holds it."""
    if setting.unit == 'areas':
        from app.web.config import Area
        return tuple(Area(a['name'], float(a['lat']), float(a['lng'])) for a in value)
    if setting.unit == 'tips':
        return tuple(value)
    return value


def _check_value(setting, value):
    """A value read back from the table is still one parse() would accept (ranges included)."""
    if setting.unit == 'areas':
        lines = '\n'.join(f"{a['name']}, {a['lat']}, {a['lng']}" for a in value)
        return parse(setting, lines)
    if setting.unit == 'tips':
        return parse(setting, ','.join(str(t) for t in value))
    if setting.unit == 'percent':
        if type(value) is not int:
            raise ValueError('not whole basis points')
        return _in_range(setting, value)
    if setting.unit in NUMERIC:
        if type(value) is not int or value % setting.scale:
            raise ValueError('not a whole number')
        return _in_range(setting, value // setting.scale)
    if setting.unit == 'switch':
        if type(value) is not bool:
            raise ValueError('not on or off')
        return value
    if not isinstance(value, str):
        raise ValueError('not text')
    return parse(setting, value)


def build(bases, rows):
    """{config name: config} from the file values in `bases` and the table's {key: value}.
    A stored value that no longer fits (a range changed in code, or a bad row) is skipped and logged:
    that setting keeps its file value, and everything else still works."""
    out = dict(bases)
    by_config = {}
    for key, value in rows.items():
        setting = BY_KEY.get(key)
        if setting is None or setting.config not in bases:
            continue
        try:
            _check_value(setting, value)
        except (ValueError, TypeError, KeyError):
            log.warning('setting %s has a stored value that no longer fits; using the config file', key)
            continue
        by_config.setdefault(setting.config, {})[setting.field] = _config_value(setting, value)
    for name, changes in by_config.items():
        try:
            out[name] = replace(bases[name], **changes)
        except (ValueError, TypeError):  # together they break a rule: take them one at a time
            cfg = bases[name]
            for field, value in changes.items():
                try:
                    cfg = replace(cfg, **{field: value})
                except (ValueError, TypeError):
                    log.warning('setting %s.%s does not fit with the others; using the config file', name, field)
            out[name] = cfg
    return out


def _read_rows(conn):
    return {k: v for k, v in conn.execute(text('SELECT key, value FROM settings')).all()}


_request = contextvars.ContextVar('kigali_eats_settings', default=None)


class Store:
    """The current configs: the files' values with the admins' changes on top, re-read at most every `ttl` seconds."""

    def __init__(self, engine, bases, ttl=TTL_SECONDS, clock=time.monotonic):
        self.engine, self.bases, self.ttl, self.clock = engine, dict(bases), ttl, clock
        self._lock = threading.Lock()
        self._snap, self._at = None, None

    def snapshot(self):
        with self._lock:
            if self._snap is not None and self._at is not None and self.clock() - self._at < self.ttl:
                return self._snap
        try:
            with self.engine.connect() as conn:
                snap = build(self.bases, _read_rows(conn))
        except Exception:  # the database is away: keep the last values we had (or the files)
            log.exception('could not read the settings table; keeping the last known values')
            snap = self._snap or dict(self.bases)
        with self._lock:
            self._snap, self._at = snap, self.clock()
        return snap

    def invalidate(self):
        with self._lock:
            self._at = None

    def current(self, name):
        held = _request.get()
        if held is not None and held[0] is self:
            return held[1][name]
        return self.snapshot()[name]

    def live(self, name):
        return Live(self, name)

    def begin_request(self):
        """Hold one set of values for the rest of this request. Pass the result to end_request."""
        return _request.set((self, self.snapshot()))

    @staticmethod
    def end_request(token):
        _request.reset(token)


class Live:
    """Stands in for a config object: every attribute is read from the store's current values."""
    __slots__ = ('_store', '_name')

    def __init__(self, store, name):
        object.__setattr__(self, '_store', store)
        object.__setattr__(self, '_name', name)

    def __getattr__(self, attr):
        return getattr(self._store.current(self._name), attr)

    def __setattr__(self, attr, value):
        raise AttributeError('settings are changed on the Settings page, not in code')

    def __repr__(self):
        return f'Live({self._name}: {self._store.current(self._name)!r})'


# --- saving ----------------------------------------------------------------------------------------------------
def _reason(raw):
    reason = (raw or '').strip()
    try:
        _no_control(reason, 'The reason')
    except ValueError as exc:
        raise SettingsError([str(exc)])
    if len(reason) > REASON_MAX:
        raise SettingsError([f'The reason can be at most {REASON_MAX} characters.'])
    return reason or None


PAY_RULES = (  # courier pay may not be above the delivery fee, part by part, so a delivery never costs the platform money
    ('pricing.courier_base_rwf', 'pricing.delivery_base_rwf'),
    ('pricing.courier_per_km_rwf', 'pricing.delivery_per_km_rwf'),
)


def _cross_checks(configs, touched=None):
    """The rules between settings, in words. `touched` (the keys being saved) limits the pay rule to saves that change
    a fee or a pay figure, so a value saved before the rule existed does not block an unrelated save."""
    problems = []
    pricing = configs.get('pricing')
    if pricing is not None:
        for pay_key, fee_key in PAY_RULES:
            if touched is not None and pay_key not in touched and fee_key not in touched:
                continue
            pay, fee = getattr(pricing, BY_KEY[pay_key].field), getattr(pricing, BY_KEY[fee_key].field)
            if pay > fee:
                problems.append(f'{BY_KEY[pay_key].label} ({pay:,} RWF) cannot be above {BY_KEY[fee_key].label} '
                                f'({fee:,} RWF), or the platform loses money on every delivery.')
    onboarding = configs.get('onboarding')
    if onboarding is not None and onboarding.default_commission_bps > onboarding.max_commission_bps:
        problems.append('Commission for new restaurants cannot be above the highest commission.')
    web, delivery = configs.get('web'), configs.get('delivery')
    if web is not None and delivery is not None and any(t > delivery.max_tip_rwf for t in web.tip_presets_rwf):
        problems.append(f'Tip buttons cannot be above the highest tip ({delivery.max_tip_rwf:,} RWF).')
    menu = configs.get('menu')
    if menu is not None:
        if menu.min_price_rwf >= menu.max_price_rwf:
            problems.append('The lowest dish price must be below the highest.')
        if menu.price_step_rwf > menu.max_price_rwf:
            problems.append('The dish price step cannot be above the highest dish price.')
    purse = configs.get('wallet')
    if purse is not None:
        if purse.min_top_up_rwf > purse.max_top_up_rwf:
            problems.append('The smallest top-up cannot be above the largest.')
        if purse.max_top_up_rwf > purse.max_balance_rwf:
            problems.append('The largest top-up cannot be above the highest balance.')
    return problems


def file_ceiling(store, setting):
    """The config file's value when it is also the most the setting may be (CAPPED_BY_FILE), else None."""
    if setting.key not in CAPPED_BY_FILE or setting.config not in store.bases:
        return None
    return getattr(store.bases[setting.config], setting.field)


class SettingsConflict(SettingsError):
    """Another admin changed a value after this form was loaded, and this form changes it too."""


def _same_text(a, b):
    return str(a).replace('\r\n', '\n').strip() == str(b).replace('\r\n', '\n').strip()


def save(conn, store, group, form, admin_id, reason, now, loaded=None):
    """Save the settings of `group` that `form` changes ({key: typed text}); a key left out is unchanged.
    All or nothing: if any value is refused, nothing is saved and SettingsError lists every reason.
    `loaded` ({key: text}) is what the form showed when it was opened. A field still showing that was not touched, so it
    is left alone even if another admin has changed it since; a field the admin did change that another admin changed
    too is refused (SettingsConflict) instead of overwritten. A field showing what is stored now is unchanged and is
    not parsed, so a value that came from the file (outside the range, or with more decimals than the form shows) never
    blocks or rewrites a save of something else. Returns the keys that changed."""
    if group not in GROUPS:
        raise SettingsError(['That is not a group of settings we know.'])
    reason = _reason(reason)
    conn.execute(text('LOCK TABLE settings IN SHARE ROW EXCLUSIVE MODE'))  # two admins saving at once take turns
    current = build(store.bases, _read_rows(conn))
    errors, conflicts, changes = [], [], {}
    for setting in (s for s in SETTINGS if s.group == group and s.config in store.bases):
        if setting.key not in form:
            continue
        old = stored(setting, getattr(current[setting.config], setting.field))
        typed = form[setting.key]
        if _same_text(typed, form_value(setting, old)):
            continue  # shows what is stored now: nothing to change
        if loaded and setting.key in loaded:
            if _same_text(typed, loaded[setting.key]):
                continue  # not touched by this admin; another admin's newer value stands
            if not _same_text(form_value(setting, old), loaded[setting.key]):
                conflicts.append(f'{setting.label} was changed by someone else after you opened this page.')
                continue
        try:
            value = parse(setting, typed)
            ceiling = file_ceiling(store, setting)
            if ceiling is not None and value > ceiling:
                raise ValueError(f'{setting.label}: at most {shown(setting, ceiling)}, the size the server accepts. '
                                 'Raising it needs a change to the config file and a restart.')
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if value != old:
            changes[setting] = (old, value)
    if conflicts:
        raise SettingsConflict(conflicts + ['Nothing was saved. Reload the page to see the current values, then make your change again.'])
    if errors:
        raise SettingsError(errors)
    # the rules between settings first, in words; then each config's own checks
    views = {name: SimpleNamespace(**{f.name: getattr(cfg, f.name) for f in fields(cfg)})
             for name, cfg in current.items()}
    for setting, (_, value) in changes.items():
        setattr(views[setting.config], setting.field, _config_value(setting, value))
    errors += _cross_checks(views, {s.key for s in changes})
    if errors:
        raise SettingsError(errors)
    candidate = dict(current)
    together = {}
    for setting, (_, value) in changes.items():
        together.setdefault(setting.config, []).append((setting, value))
    for name, items in together.items():
        # all of a config's new values at once: two limits that depend on each other may only fit as a pair
        try:
            candidate[name] = replace(candidate[name],
                                      **{s.field: _config_value(s, value) for s, value in items})
        except (ValueError, TypeError) as exc:
            errors.append(f"{', '.join(s.label for s, _ in items)}: {exc}")
    if errors:
        raise SettingsError(errors)
    for setting, (old, value) in changes.items():
        conn.execute(text(
            'INSERT INTO settings (key, value, updated_at, updated_by) VALUES (:k, CAST(:v AS jsonb), :t, :u) '
            'ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at, '
            'updated_by = EXCLUDED.updated_by'), {'k': setting.key, 'v': _json(value), 't': now, 'u': admin_id})
        _log(conn, setting.key, None, old, value, reason, admin_id, now)
    return [s.key for s in changes]


def _json(value):
    return json.dumps(value)


def _log(conn, key, restaurant_id, old, new, reason, admin_id, now):
    conn.execute(text(
        'INSERT INTO setting_changes (key, restaurant_id, old_value, new_value, reason, changed_by, changed_at) '
        'VALUES (:k, :r, CAST(:o AS jsonb), CAST(:n AS jsonb), :why, :u, :t)'),
        {'k': key, 'r': restaurant_id, 'o': _json(old), 'n': _json(new), 'why': reason, 'u': admin_id, 't': now})


COMMISSION = Setting(COMMISSION_KEY, 'money', 'Commission', 'percent', 0, 5_000)


def set_commission(conn, restaurant_id, raw, ceiling_bps, admin_id, reason, now):
    """Change one restaurant's commission for orders placed from now on. Logged, and its owner is told.
    Returns True when it changed."""
    reason = _reason(reason)
    try:
        bps = parse_percent(raw, 'Commission')
    except ValueError as exc:
        raise SettingsError([str(exc)])
    top = min(ceiling_bps, COMMISSION.hi)
    if bps > top:
        raise SettingsError([f'Commission: choose from 0% to {_percent_text(top)}%.'])
    row = conn.execute(text('SELECT owner_id, name, commission_bps FROM restaurants WHERE id = :r FOR UPDATE'),
                       {'r': restaurant_id}).mappings().first()
    if row is None:
        raise RestaurantNotFound(restaurant_id)
    if row['commission_bps'] == bps:
        return False
    conn.execute(text('UPDATE restaurants SET commission_bps = :b WHERE id = :r'), {'b': bps, 'r': restaurant_id})
    _log(conn, COMMISSION_KEY, restaurant_id, row['commission_bps'], bps, reason, admin_id, now)
    notifications.notify(conn, row['owner_id'], 'commission_changed', 'Commission changed',
                         f"Kigali Eats now takes {_percent_text(bps)}% commission on {row['name']}'s food sales, "
                         f"for orders placed from now on (it was {_percent_text(row['commission_bps'])}%).",
                         '/app/restaurant/payouts')
    return True


def restaurants(conn):
    return conn.execute(text('SELECT id, name, commission_bps FROM restaurants ORDER BY lower(name), id')
                        ).mappings().all()


def history(conn, limit=HISTORY_LIMIT):
    """The latest changes, newest first, each with its label and values in words."""
    rows = conn.execute(text(
        'SELECT c.id, c.key, c.restaurant_id, c.old_value, c.new_value, c.reason, c.changed_at, '
        'u.phone AS admin_phone, u.full_name AS admin_name, r.name AS restaurant_name FROM setting_changes c '
        'LEFT JOIN users u ON u.id = c.changed_by LEFT JOIN restaurants r ON r.id = c.restaurant_id '
        'ORDER BY c.id DESC LIMIT :n'), {'n': limit}).mappings().all()
    out = []
    for r in rows:
        setting = COMMISSION if r['key'] == COMMISSION_KEY else BY_KEY.get(r['key'])
        if setting is None:
            continue
        label = (f"Commission: {r['restaurant_name'] or 'a removed restaurant'}" if setting is COMMISSION
                 else setting.label)

        def words(value):
            try:
                return shown(setting, value) if value is not None else '(file value)'
            except (TypeError, ValueError, KeyError):
                return str(value)
        out.append({'label': label, 'old': words(r['old_value']), 'new': words(r['new_value']),
                    'reason': r['reason'], 'changed_at': r['changed_at'],
                    'admin': r['admin_name'] or r['admin_phone'] or 'A removed admin'})
    return out


def groups(store):
    """The page: every group with its settings, each with its current value, its file value and its range."""
    snap = store.snapshot()
    out = []
    for key, title in GROUPS.items():
        items = []
        for s in SETTINGS:
            if s.group != key or s.config not in snap:
                continue
            value = getattr(snap[s.config], s.field)
            base = getattr(store.bases[s.config], s.field)
            if s.unit in ('percent',) + NUMERIC:
                ceiling = file_ceiling(store, s)
                top = shown(s, min(ceiling, s.hi * s.scale)) if ceiling is not None else bound(s, s.hi)
                limits = f'{bound(s, s.lo)} to {top}'
            else:
                limits = f'Each from {bound(s, s.lo)} to {bound(s, s.hi)}' if s.unit == 'tips' else ''
            items.append({'key': s.key, 'label': s.label, 'unit': s.unit, 'help': s.help,
                          'value': form_value(s, value), 'changed': stored(s, value) != stored(s, base),
                          'file_value': shown(s, base), 'limits': limits, 'suffix': SUFFIX.get(s.unit, '')})
        out.append({'key': key, 'title': title, 'items': items})
    return out


__all__ = ['Store', 'Live', 'SETTINGS', 'GROUPS', 'SettingsError', 'RestaurantNotFound', 'save', 'set_commission',
           'history', 'groups', 'restaurants', 'parse', 'parse_percent']
