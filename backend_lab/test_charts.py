"""Dashboard charts (app/web/charts.py): server-side SVG geometry from whole numbers. Standard library only."""
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.web import charts  # noqa: E402

TODAY = date(2026, 12, 18)  # a Friday


class DaysTests(unittest.TestCase):
    def test_seven_days_end_today_and_missing_days_count_zero(self):
        days = charts.days({date(2026, 12, 18): 5, date(2026, 12, 14): 2, date(2026, 12, 1): 99}, TODAY)
        self.assertEqual([d['label'] for d in days], ['Sat', 'Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri'])
        self.assertEqual([d['value'] for d in days], [0, 0, 2, 0, 0, 0, 5])  # 1 December is outside the week

    def test_totals_by_local_day_add_up_rows_in_the_kigali_day(self):
        rows = [(datetime(2026, 12, 17, 22, 30, tzinfo=timezone.utc), 1000),  # 00:30 on the 18th in Kigali (UTC+2)
                (datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc), 500)]    # 23:00 on the 17th
        self.assertEqual(charts.by_local_day(rows, 120), {date(2026, 12, 18): 1000, date(2026, 12, 17): 500})


class ShortTests(unittest.TestCase):
    def test_axis_labels_are_short_and_use_whole_number_arithmetic(self):
        cases = {0: '0', 950: '950', 1000: '1K', 1500: '1.5K', 120000: '120K', 1250000: '1.2M', 24500000: '24.5M'}
        for value, want in cases.items():
            self.assertEqual(charts.short(value), want, value)


class LineChartTests(unittest.TestCase):
    def setUp(self):
        self.days = charts.days({date(2026, 12, 15): 30000, date(2026, 12, 18): 120000, date(2026, 12, 17): 60000}, TODAY)

    def test_points_run_left_to_right_and_higher_values_sit_higher(self):
        c = charts.line(self.days)
        xs = [p['x'] for p in c['points']]
        self.assertEqual(xs, sorted(xs))
        self.assertEqual(len(c['points']), 7)
        by_value = {p['value']: p['y'] for p in c['points']}
        self.assertLess(by_value[120000], by_value[60000])  # SVG y grows downwards
        self.assertLess(by_value[60000], by_value[0])

    def test_the_scale_has_round_ticks_that_cover_the_peak(self):
        c = charts.line(self.days)
        values = [t['value'] for t in c['ticks']]
        self.assertEqual(values[0], 0)
        self.assertGreaterEqual(values[-1], 120000)
        self.assertEqual(len(set(b - a for a, b in zip(values, values[1:]))), 1)  # an even step
        self.assertEqual(c['ticks'][-1]['label'], charts.short(values[-1]))

    def test_the_path_and_area_are_drawable_and_the_peak_is_marked(self):
        c = charts.line(self.days)
        self.assertTrue(c['path'].startswith('M'))
        self.assertTrue(c['area'].endswith('Z'))
        self.assertEqual(c['peak']['value'], 120000)
        self.assertTrue(c['has_data'])

    def test_the_peak_label_stays_inside_the_drawing_on_the_last_day(self):
        c = charts.line(self.days)  # the peak is today, the right-most point
        tip = c['peak']['tip_x']
        self.assertLessEqual(tip + 36, c['width'])
        self.assertLessEqual(tip, c['peak']['x'])
        first = charts.line(charts.days({date(2026, 12, 12): 5}, TODAY))['peak']
        self.assertGreaterEqual(first['tip_x'] - 36, 0)

    def test_an_empty_week_says_so_instead_of_drawing_a_flat_line(self):
        self.assertFalse(charts.line(charts.days({}, TODAY))['has_data'])


class BarChartTests(unittest.TestCase):
    def test_bars_are_as_tall_as_their_values_and_the_top_day_is_marked(self):
        c = charts.bars(charts.days({date(2026, 12, 16): 4, date(2026, 12, 18): 8}, TODAY))
        heights = {b['value']: b['h'] for b in c['bars']}
        self.assertEqual(heights[0], 0)
        self.assertAlmostEqual(heights[8], 2 * heights[4], delta=1)
        self.assertEqual([b['top'] for b in c['bars']].count(True), 1)
        self.assertTrue(all(b['w'] > 0 for b in c['bars']))


if __name__ == '__main__':
    unittest.main()
