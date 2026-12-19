"""Delivery distance: the road distance from restaurant to drop-off when road routing answers (app/routing.py),
otherwise the straight line plus a margin.

The server works the distance out; the client only sends its pin. Roads are
longer than straight lines, so the straight line gets a safety margin (basis
points); a road distance gets its own, usually smaller, margin. Either way the
result is billed. Everything is whole metres; the margin is rounded half up in
integers, once. The haversine itself uses floats (geometry, not money) and is
rounded to a whole metre at the end.

Limits come from config/delivery.json (or the file named by KE_DELIVERY_CONFIG):
    safety_margin_bps         extra distance added to a straight line, 3000 = +30%
    road_margin_bps           extra distance added to a road distance, 0 = none
    max_delivery_distance_m   the longest billed distance we deliver
    min_order_rwf             smallest food total accepted (0 = no minimum)
    max_tip_rwf               largest tip accepted (0 = no tips)
"""
import json
import math
import os
from dataclasses import dataclass, fields
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'delivery.json'
ENV_CONFIG_PATH = 'KE_DELIVERY_CONFIG'
EARTH_RADIUS_M = 6_371_000
_BPS = 10_000
MAX_MARGIN_BPS = 50_000
MAX_TIP_LIMIT_RWF = 10_000_000  # the limit itself must keep every total far inside the database's integers


class OutOfDeliveryRange(ValueError):
    """The drop-off is further than we deliver."""


def _whole(value, name, minimum, maximum=None):
    if type(value) is not int:
        raise ValueError(f'{name} must be a whole number, got {value!r}')
    if value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f'{name} must be at least {minimum}'
                         + (f' and at most {maximum}' if maximum is not None else ''))
    return value


@dataclass(frozen=True)
class DeliveryConfig:
    safety_margin_bps: int
    max_delivery_distance_m: int
    min_order_rwf: int
    max_tip_rwf: int
    road_margin_bps: int = 0  # last, with a default, so configs built in code before road routing still work

    def __post_init__(self):
        _whole(self.safety_margin_bps, 'safety_margin_bps', 0, MAX_MARGIN_BPS)
        _whole(self.max_delivery_distance_m, 'max_delivery_distance_m', 1)
        _whole(self.min_order_rwf, 'min_order_rwf', 0)
        _whole(self.max_tip_rwf, 'max_tip_rwf', 0, MAX_TIP_LIMIT_RWF)
        _whole(self.road_margin_bps, 'road_margin_bps', 0, MAX_MARGIN_BPS)


def load_delivery_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(DeliveryConfig)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError(f'{path}: keys must be exactly {sorted(expected)}')
    return DeliveryConfig(**data)


def _coordinate(value, name, limit):
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > limit:
        raise ValueError(f'{name} must be a number between -{limit} and {limit}')
    return float(value)


def check_point(lat, lng):
    """Validate a latitude/longitude pair and return it as floats."""
    return _coordinate(lat, 'Latitude', 90), _coordinate(lng, 'Longitude', 180)


def haversine_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in whole metres."""
    lat1, lng1 = check_point(lat1, lng1)
    lat2, lng2 = check_point(lat2, lng2)
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return int(2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a))) + 0.5)


def billed_distance_m(straight_m, cfg):
    """Straight-line metres plus the safety margin, rounded half up."""
    _whole(straight_m, 'distance', 0)
    return (straight_m * (_BPS + cfg.safety_margin_bps) + _BPS // 2) // _BPS


def billed_road_m(road_m, straight_m, cfg):
    """Road metres plus the road margin, rounded half up, and never less than the straight line itself (a router
    snaps pins to the nearest road, which can shave a few metres off a very short trip)."""
    _whole(road_m, 'road distance', 0)
    _whole(straight_m, 'distance', 0)
    return max((road_m * (_BPS + cfg.road_margin_bps) + _BPS // 2) // _BPS, straight_m)


def check_range(billed_m, cfg):
    if billed_m > cfg.max_delivery_distance_m:
        raise OutOfDeliveryRange('That address is too far from this restaurant')
    return billed_m


def delivery_distance_m(lat1, lng1, lat2, lng2, cfg):
    """The billed distance between two points, refusing anything out of range."""
    return check_range(billed_distance_m(haversine_m(lat1, lng1, lat2, lng2), cfg), cfg)
