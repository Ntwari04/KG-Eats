"""Delivery fee, courier pay, commission and the money split. Pure functions.

Rules (docs/build-plan.md):
- Money is whole RWF integers; percentages are basis points; no floats.
- Distance is whole metres. Per-km amounts use integer arithmetic and are
  rounded half up to a whole RWF once, at the end.
- Rates come from config/pricing.json (or the file named by KE_PRICING_CONFIG),
  never from constants in this module. Commission is a per-restaurant value in
  basis points and is passed in.
- Tip goes 100% to the courier and is never platform revenue.
"""
import json
import os
from dataclasses import dataclass, fields
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'pricing.json'
ENV_CONFIG_PATH = 'KE_PRICING_CONFIG'

_METRES_PER_KM = 1000
_BPS_DENOMINATOR = 10_000


def _check_int(value, name, minimum=0, maximum=None):
    # bool is a subclass of int, so reject it explicitly.
    if type(value) is not int:
        raise TypeError(f'{name} must be a whole number, got {type(value).__name__}')
    if value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f'{name} must be at least {minimum}'
                         + (f' and at most {maximum}' if maximum is not None else ''))
    return value


@dataclass(frozen=True)
class PricingConfig:
    delivery_base_rwf: int
    delivery_per_km_rwf: int
    courier_base_rwf: int
    courier_per_km_rwf: int

    def __post_init__(self):
        for f in fields(self):
            value = getattr(self, f.name)
            if type(value) is not int:
                raise ValueError(f'{f.name} must be a whole number of RWF, got {value!r}')
            if value < 0:
                raise ValueError(f'{f.name} must not be negative, got {value}')


def load_pricing_config(path=None):
    """Read rates from `path`, else $KE_PRICING_CONFIG, else config/pricing.json."""
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected a JSON object')
    expected = {f.name for f in fields(PricingConfig)}
    if set(data) != expected:
        missing, extra = sorted(expected - set(data)), sorted(set(data) - expected)
        raise ValueError(f'{path}: missing keys {missing}, unknown keys {extra}')
    return PricingConfig(**data)


def _per_km_rwf(rate_per_km_rwf, distance_m):
    """rate * km as whole RWF, rounded half up once."""
    return (rate_per_km_rwf * distance_m + _METRES_PER_KM // 2) // _METRES_PER_KM


def delivery_fee_rwf(distance_m, cfg):
    """What the customer pays for delivery."""
    _check_int(distance_m, 'distance_m')
    return cfg.delivery_base_rwf + _per_km_rwf(cfg.delivery_per_km_rwf, distance_m)


def courier_pay_rwf(distance_m, cfg):
    """What the courier earns for the trip, before any tip."""
    _check_int(distance_m, 'distance_m')
    return cfg.courier_base_rwf + _per_km_rwf(cfg.courier_per_km_rwf, distance_m)


def platform_delivery_margin_rwf(distance_m, cfg):
    """What the platform keeps from delivery: customer fee minus courier pay."""
    return delivery_fee_rwf(distance_m, cfg) - courier_pay_rwf(distance_m, cfg)


def commission_rwf(food_rwf, commission_bps):
    """Restaurant commission on the food subtotal, rounded half up."""
    _check_int(food_rwf, 'food_rwf')
    _check_int(commission_bps, 'commission_bps', 0, _BPS_DENOMINATOR)
    return (food_rwf * commission_bps + _BPS_DENOMINATOR // 2) // _BPS_DENOMINATOR


@dataclass(frozen=True)
class OrderSplit:
    food_rwf: int
    delivery_fee_rwf: int
    tip_rwf: int
    total_rwf: int                 # food + delivery + tip: what the customer pays
    commission_rwf: int
    restaurant_receives_rwf: int   # food - commission
    courier_pay_rwf: int           # trip pay, excluding tip
    courier_earns_rwf: int         # trip pay + tip
    platform_take_rwf: int         # commission + delivery margin; never includes tip


def order_split(food_rwf, distance_m, tip_rwf, commission_bps, cfg):
    """Every money figure for one order, calculated on the server."""
    _check_int(food_rwf, 'food_rwf')
    _check_int(distance_m, 'distance_m')
    _check_int(tip_rwf, 'tip_rwf')
    fee = delivery_fee_rwf(distance_m, cfg)
    pay = courier_pay_rwf(distance_m, cfg)
    commission = commission_rwf(food_rwf, commission_bps)
    return OrderSplit(
        food_rwf=food_rwf,
        delivery_fee_rwf=fee,
        tip_rwf=tip_rwf,
        total_rwf=food_rwf + fee + tip_rwf,
        commission_rwf=commission,
        restaurant_receives_rwf=food_rwf - commission,
        courier_pay_rwf=pay,
        courier_earns_rwf=pay + tip_rwf,
        platform_take_rwf=commission + (fee - pay),
    )
