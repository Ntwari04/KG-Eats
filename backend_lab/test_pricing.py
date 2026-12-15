"""Tests for app/pricing.py: fees, courier pay, commission and the money split.

Vectors come from docs/build-plan.md. All amounts are whole RWF integers.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import pricing  # noqa: E402
from app.pricing import PricingConfig  # noqa: E402

# distance_m, customer delivery fee, courier pay, platform keeps from delivery
VECTORS = [
    (500, 650, 525, 125),
    (1000, 800, 650, 150),
    (1200, 860, 700, 160),
    (3000, 1400, 1150, 250),
    (5000, 2000, 1650, 350),
]


class PricingVectorTests(unittest.TestCase):
    def setUp(self):
        self.cfg = pricing.load_pricing_config()

    def test_vectors(self):
        for metres, fee, pay, keep in VECTORS:
            with self.subTest(metres=metres):
                self.assertEqual(pricing.delivery_fee_rwf(metres, self.cfg), fee)
                self.assertEqual(pricing.courier_pay_rwf(metres, self.cfg), pay)
                self.assertEqual(pricing.platform_delivery_margin_rwf(metres, self.cfg), keep)

    def test_worked_order(self):
        s = pricing.order_split(10_000, 3000, 0, 1500, self.cfg)
        self.assertEqual(s.total_rwf, 11_400)
        self.assertEqual(s.restaurant_receives_rwf, 8_500)
        self.assertEqual(s.courier_pay_rwf, 1_150)
        self.assertEqual(s.commission_rwf, 1_500)
        self.assertEqual(s.platform_take_rwf, 1_750)

    def test_tip_goes_wholly_to_courier_and_not_to_platform(self):
        base = pricing.order_split(10_000, 3000, 0, 1500, self.cfg)
        tipped = pricing.order_split(10_000, 3000, 700, 1500, self.cfg)
        self.assertEqual(tipped.total_rwf, base.total_rwf + 700)
        self.assertEqual(tipped.platform_take_rwf, base.platform_take_rwf)
        self.assertEqual(tipped.courier_pay_rwf, base.courier_pay_rwf)
        self.assertEqual(tipped.courier_earns_rwf, base.courier_pay_rwf + 700)

    def test_total_is_food_plus_delivery_plus_tip(self):
        s = pricing.order_split(12_300, 2200, 500, 1500, self.cfg)
        self.assertEqual(s.total_rwf, s.food_rwf + s.delivery_fee_rwf + s.tip_rwf)


class RoundingTests(unittest.TestCase):
    def setUp(self):
        self.cfg = pricing.load_pricing_config()

    def test_per_km_part_rounds_half_up_once(self):
        # courier: 250 RWF/km. 2 m = 0.5 RWF -> 1; 1 m = 0.25 -> 0; 6 m = 1.5 -> 2
        base = self.cfg.courier_base_rwf
        self.assertEqual(pricing.courier_pay_rwf(1, self.cfg), base + 0)
        self.assertEqual(pricing.courier_pay_rwf(2, self.cfg), base + 1)
        self.assertEqual(pricing.courier_pay_rwf(6, self.cfg), base + 2)

    def test_delivery_just_below_and_above_half(self):
        base = self.cfg.delivery_base_rwf  # 300 RWF/km: 1 m = 0.3, 2 m = 0.6
        self.assertEqual(pricing.delivery_fee_rwf(1, self.cfg), base + 0)
        self.assertEqual(pricing.delivery_fee_rwf(2, self.cfg), base + 1)

    def test_zero_distance_is_the_base_only(self):
        self.assertEqual(pricing.delivery_fee_rwf(0, self.cfg), self.cfg.delivery_base_rwf)
        self.assertEqual(pricing.courier_pay_rwf(0, self.cfg), self.cfg.courier_base_rwf)

    def test_commission_rounds_half_up_like_the_lab(self):
        self.assertEqual(pricing.commission_rwf(10_000, 1500), 1500)
        self.assertEqual(pricing.commission_rwf(333, 1500), 50)   # 49.95
        self.assertEqual(pricing.commission_rwf(10, 1500), 2)     # 1.5
        self.assertEqual(pricing.commission_rwf(3, 1500), 0)      # 0.45
        self.assertEqual(pricing.commission_rwf(0, 1500), 0)
        self.assertEqual(pricing.commission_rwf(10_000, 0), 0)
        self.assertEqual(pricing.commission_rwf(10_000, 10_000), 10_000)

    def test_results_are_ints(self):
        s = pricing.order_split(9_999, 1777, 123, 1500, self.cfg)
        for value in vars(s).values():
            self.assertIs(type(value), int)


class ConfigDrivenTests(unittest.TestCase):
    def test_other_rates_change_results(self):
        cfg = PricingConfig(delivery_base_rwf=1000, delivery_per_km_rwf=100,
                            courier_base_rwf=200, courier_per_km_rwf=50)
        self.assertEqual(pricing.delivery_fee_rwf(2000, cfg), 1200)
        self.assertEqual(pricing.courier_pay_rwf(2000, cfg), 300)
        self.assertEqual(pricing.platform_delivery_margin_rwf(2000, cfg), 900)

    def test_shipped_config_file_loads(self):
        cfg = pricing.load_pricing_config()
        self.assertEqual(cfg.delivery_base_rwf, 500)
        self.assertEqual(cfg.delivery_per_km_rwf, 300)
        self.assertEqual(cfg.courier_base_rwf, 400)
        self.assertEqual(cfg.courier_per_km_rwf, 250)

    def _load_from(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'pricing.json'
            path.write_text(json.dumps(data))
            return pricing.load_pricing_config(path)

    def test_loader_reads_given_path(self):
        cfg = self._load_from({'delivery_base_rwf': 1, 'delivery_per_km_rwf': 2,
                               'courier_base_rwf': 3, 'courier_per_km_rwf': 4})
        self.assertEqual(cfg, PricingConfig(1, 2, 3, 4))

    def test_loader_honours_env_variable(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'p.json'
            path.write_text(json.dumps({'delivery_base_rwf': 9, 'delivery_per_km_rwf': 9,
                                        'courier_base_rwf': 9, 'courier_per_km_rwf': 9}))
            old = os.environ.get('KE_PRICING_CONFIG')
            os.environ['KE_PRICING_CONFIG'] = str(path)
            try:
                self.assertEqual(pricing.load_pricing_config().delivery_base_rwf, 9)
            finally:
                if old is None:
                    del os.environ['KE_PRICING_CONFIG']
                else:
                    os.environ['KE_PRICING_CONFIG'] = old

    def test_loader_rejects_bad_files(self):
        good = {'delivery_base_rwf': 1, 'delivery_per_km_rwf': 2,
                'courier_base_rwf': 3, 'courier_per_km_rwf': 4}
        missing = dict(good)
        del missing['courier_base_rwf']
        for label, data in [('missing key', missing),
                            ('float rate', {**good, 'delivery_per_km_rwf': 300.5}),
                            ('string rate', {**good, 'delivery_base_rwf': '500'}),
                            ('negative rate', {**good, 'courier_per_km_rwf': -1}),
                            ('boolean rate', {**good, 'courier_base_rwf': True}),
                            ('unknown key', {**good, 'service_fee_pct': 0})]:
            with self.subTest(label), self.assertRaises(ValueError):
                self._load_from(data)

    def test_config_object_rejects_floats(self):
        with self.assertRaises(ValueError):
            PricingConfig(500.0, 300, 400, 250)


class InputValidationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = pricing.load_pricing_config()

    def test_rejects_floats_negatives_and_bools(self):
        for bad in (-1, 1.5, True, '100', None):
            with self.subTest(bad=bad):
                with self.assertRaises((TypeError, ValueError)):
                    pricing.delivery_fee_rwf(bad, self.cfg)
                with self.assertRaises((TypeError, ValueError)):
                    pricing.courier_pay_rwf(bad, self.cfg)
                with self.assertRaises((TypeError, ValueError)):
                    pricing.commission_rwf(bad, 1500)
                with self.assertRaises((TypeError, ValueError)):
                    pricing.order_split(1000, 1000, bad, 1500, self.cfg)

    def test_commission_bps_range(self):
        for bad in (-1, 10_001, 1500.0):
            with self.subTest(bad=bad):
                with self.assertRaises((TypeError, ValueError)):
                    pricing.commission_rwf(1000, bad)


class ReconciliationTests(unittest.TestCase):
    """Whatever the customer pays is fully accounted for."""

    def test_split_always_adds_up(self):
        cfg = pricing.load_pricing_config()
        for food in (0, 500, 1_000, 7_777, 10_000, 123_456):
            for metres in (0, 1, 499, 500, 1_234, 3_000, 9_999, 20_000):
                for tip in (0, 100, 999):
                    for bps in (0, 1_000, 1_500, 2_345, 10_000):
                        s = pricing.order_split(food, metres, tip, bps, cfg)
                        paid_out = (s.restaurant_receives_rwf + s.courier_pay_rwf
                                    + s.tip_rwf + s.platform_take_rwf)
                        self.assertEqual(s.total_rwf, paid_out, (food, metres, tip, bps))
                        self.assertGreaterEqual(s.platform_take_rwf, 0)


if __name__ == '__main__':
    unittest.main()
