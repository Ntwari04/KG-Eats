"""When the platform takes new orders (config/service.json, or KE_SERVICE_CONFIG; admins change it on Settings).

- ordering_paused: an admin's switch that stops every new order at once (heavy rain, an outage). Orders already placed
  carry on: restaurants, couriers and payments are not touched. pause_message is what customers read ('' for ours).
- opens_at / closes_at: Kigali time, 'HH:MM'. The same time twice means all day. A closing time before the opening
  time runs past midnight (10:00 to 02:00).

Customers can still browse while ordering is closed; only placing an order is refused (OrderingClosed).
"""
import json
import os
import re
from dataclasses import dataclass, fields
from datetime import timedelta
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'service.json'
ENV_CONFIG_PATH = 'KE_SERVICE_CONFIG'
MESSAGE_MAX = 200
CLOCK = re.compile(r'([01][0-9]|2[0-3]):[0-5][0-9]')
PAUSED = 'New orders are paused for a while. Please try again a little later.'


class OrderingClosed(ValueError):
    """A new order while ordering is paused or outside the hours; the message says which."""


def minute_of_day(clock):
    hours, minutes = clock.split(':')
    return int(hours) * 60 + int(minutes)


@dataclass(frozen=True)
class ServiceConfig:
    ordering_paused: bool
    pause_message: str
    opens_at: str
    closes_at: str

    def __post_init__(self):
        if type(self.ordering_paused) is not bool:
            raise ValueError(f'ordering_paused must be true or false, got {self.ordering_paused!r}')
        if not isinstance(self.pause_message, str) or len(self.pause_message) > MESSAGE_MAX \
                or re.search(r'[<>\x00-\x1f\x7f]', self.pause_message):
            raise ValueError(f'pause_message must be text of at most {MESSAGE_MAX} characters, without < or >')
        for name in ('opens_at', 'closes_at'):
            value = getattr(self, name)
            if not isinstance(value, str) or not CLOCK.fullmatch(value):
                raise ValueError(f'{name} must be a time such as 07:00, got {value!r}')

    @property
    def all_day(self):
        return self.opens_at == self.closes_at


def load_service_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(ServiceConfig)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError(f'{path}: keys must be exactly {sorted(expected)}')
    return ServiceConfig(**data)


def is_open_at(cfg, minute):
    if cfg.all_day:
        return True
    opens, closes = minute_of_day(cfg.opens_at), minute_of_day(cfg.closes_at)
    if opens < closes:
        return opens <= minute < closes
    return minute >= opens or minute < closes  # runs past midnight


def closed_message(cfg, now_utc, utc_offset_minutes):
    """None while new orders are taken; otherwise the sentence a customer reads."""
    if cfg.ordering_paused:
        return cfg.pause_message.strip() or PAUSED
    local = now_utc + timedelta(minutes=utc_offset_minutes)
    if is_open_at(cfg, local.hour * 60 + local.minute):
        return None
    return f'Kigali Eats takes orders from {cfg.opens_at} to {cfg.closes_at}. You can look around and order once we open.'
