"""Pausing all new orders and the hours the platform takes orders (app/service_hours.py, config/service.json).

The rules alone need no database; the checkout tests use the shared page harness (Postgres)."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import service_hours  # noqa: E402
from app.service_hours import ServiceConfig, closed_message, load_service_config  # noqa: E402

OPEN_ALL_DAY = ServiceConfig(ordering_paused=False, pause_message='', opens_at='00:00', closes_at='00:00')
UTC = timezone.utc


def at(hour, minute=0):
    """A UTC moment whose Kigali time (UTC+2) is hour:minute."""
    return datetime(2026, 12, 21, (hour - 2) % 24, minute, tzinfo=UTC)


class RulesTest(unittest.TestCase):
    def test_the_shipped_file_takes_orders_all_day(self):
        cfg = load_service_config()
        self.assertFalse(cfg.ordering_paused)
        self.assertEqual(cfg.opens_at, cfg.closes_at)
        for hour in range(24):
            self.assertIsNone(closed_message(cfg, at(hour), 120))

    def test_hours_within_one_day(self):
        cfg = ServiceConfig(False, '', '07:00', '23:00')
        self.assertIsNone(closed_message(cfg, at(7), 120))
        self.assertIsNone(closed_message(cfg, at(22, 59), 120))
        late = closed_message(cfg, at(23), 120)
        self.assertIn('07:00', late)
        self.assertIn('23:00', late)
        self.assertIsNotNone(closed_message(cfg, at(6, 59), 120))

    def test_hours_past_midnight(self):
        cfg = ServiceConfig(False, '', '10:00', '02:00')
        for hour in (10, 15, 23, 0, 1):
            self.assertIsNone(closed_message(cfg, at(hour), 120), hour)
        for hour in (2, 5, 9):
            self.assertIsNotNone(closed_message(cfg, at(hour), 120), hour)

    def test_a_pause_wins_and_shows_the_admins_message(self):
        cfg = ServiceConfig(True, 'Heavy rain: back at 18:00.', '00:00', '00:00')
        self.assertEqual(closed_message(cfg, at(12), 120), 'Heavy rain: back at 18:00.')
        plain = ServiceConfig(True, '', '00:00', '00:00')
        self.assertIn('paused', closed_message(plain, at(12), 120).lower())

    def test_bad_values_are_refused(self):
        for bad in ({'opens_at': '7:00'}, {'opens_at': '24:00'}, {'closes_at': '12:60'}, {'ordering_paused': 'no'},
                    {'pause_message': 'x' * 201}, {'pause_message': '<b>'}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ServiceConfig(**{**OPEN_ALL_DAY.__dict__, **bad})

    def test_the_refusal_is_a_value_error_with_its_message(self):
        exc = service_hours.OrderingClosed('Closed now.')
        self.assertIsInstance(exc, ValueError)
        self.assertEqual(str(exc), 'Closed now.')



# --- the pages and the API (Postgres) ----------------------------------------------------------------------------
import re  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None


@unittest.skipUnless(READY, SKIP)
class OrderingPagesTest(PageHarness, unittest.TestCase):
    """The harness clock is 12:00 UTC, 14:00 in Kigali."""

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM setting_changes'))
            c.execute(sa.text('DELETE FROM settings'))
        self.app.state.settings.invalidate()

    tearDown = setUp

    def admin(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        return b

    def save(self, **values):
        form = {f'service.{k}': v for k, v in values.items()}
        r = self.admin().post('/app/admin/settings/service', data={**form, 'reason': 'test'})
        self.assertEqual(r.status_code, 303, r.text)
        return r

    def order(self, token, body, key):
        return client(self.app).post('/orders', json=body,
                                     headers={'Authorization': f'Bearer {token}', 'Idempotency-Key': key})

    def test_the_settings_page_has_the_ordering_group(self):
        page = self.admin().get('/app/admin/settings').text
        self.assertIn('>Ordering<', page)
        self.assertRegex(page, r'<select id="service\.ordering_paused" name="service\.ordering_paused"')
        self.assertRegex(page, r'<input id="service\.opens_at" name="service\.opens_at" value="00:00"[^>]*type="time"')

    def test_a_pause_stops_checkout_and_shows_the_message_but_browsing_goes_on(self):
        b = self.browser()
        self.add(b, 'm1')
        self.save(ordering_paused='on', pause_message='Heavy rain: back at 18:00.')
        home = b.get('/app/')
        self.assertEqual(home.status_code, 200)
        self.assertIn('data-ordering="closed"', home.text)
        self.assertIn('Heavy rain: back at 18:00.', home.text)
        page = b.get('/app/checkout')
        self.assertRegex(page.text, r'<button class="btn btn-pill btn-lime" type="submit" disabled')
        r, _ = self.place(b)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn('Heavy rain: back at 18:00.', r.text)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text("SELECT count(*) FROM orders o JOIN users u ON u.id = o.customer_id "
                                               "WHERE u.phone = :p"), {'p': b.phone}).scalar(), 0)
        self.save(ordering_paused='off')
        self.assertNotIn('data-ordering="closed"', b.get('/app/').text)
        r, _ = self.place(b)
        self.assertEqual(r.status_code, 303, r.text)

    def test_a_retry_of_an_order_placed_before_the_pause_still_finds_it(self):
        b = self.browser()
        token = self.api_token(b.phone)
        body = {'restaurant_id': 'r1', 'items': [{'item_id': 'm1', 'quantity': 1}], 'address': 'Blue gate here',
                'lat': -1.9351, 'lng': 30.0619, 'tip_rwf': 0, 'payer_phone': '0788123456'}
        first = self.order(token, body, 'before-the-pause-1')
        self.assertEqual(first.status_code, 201, first.text)
        self.save(ordering_paused='on')
        again = self.order(token, body, 'before-the-pause-1')
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()['order']['id'], first.json()['order']['id'])
        fresh = self.order(token, body, 'after-the-pause-1')
        self.assertEqual(fresh.status_code, 409, fresh.text)
        self.assertIn('paused', fresh.json()['detail'].lower())

    def test_outside_the_hours_orders_are_refused_with_the_hours(self):
        b = self.browser()
        self.add(b, 'm1')
        self.save(opens_at='18:00', closes_at='02:00')  # 14:00 in Kigali: closed
        r, _ = self.place(b)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn('from 18:00 to 02:00', r.text)
        self.save(opens_at='07:00', closes_at='23:00')
        r, _ = self.place(b)
        self.assertEqual(r.status_code, 303, r.text)

    def test_bad_times_are_refused(self):
        r = self.admin().post('/app/admin/settings/service', data={'service.opens_at': '25:00', 'reason': ''})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Orders open at: enter a time such as 07:00 or 23:30.', r.text)

    def test_admins_see_that_ordering_is_closed(self):
        self.assertNotIn('data-ordering="closed"', self.admin().get('/app/admin/operations').text)
        self.save(ordering_paused='on')
        page = self.admin().get('/app/admin/operations').text
        self.assertIn('data-ordering="closed"', page)
        self.assertIn('href="/app/admin/settings#service"', page)

    def test_staff_sites_are_not_affected(self):
        self.save(ordering_paused='on')
        owner = client(self.app)
        owner.cookies.set('ke_session', self.known_token('+250788300002'))
        self.assertNotIn('data-ordering="closed"', owner.get('/app/restaurant/orders').text)


if __name__ == '__main__':
    unittest.main()
