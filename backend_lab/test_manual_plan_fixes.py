"""Problems found while writing the manual test plan (22 December 2026): settings that only fit together, a commission
"saved" that changed nothing, what stays on a device after sign-out, the error page's way home for staff, and what a
second cancel says. Page tests; they need Postgres like the other page tests.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

ADMIN, OWNER = '+250788300001', '+250788300002'


@unittest.skipUnless(READY, SKIP)
class ManualPlanFixTests(PageHarness, unittest.TestCase):
    def as_phone(self, phone):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token(phone))
        return b

    def clear_settings(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM settings'))

    def save(self, group, **values):
        data = {key.replace('__', '.'): value for key, value in values.items()}
        return self.as_phone(ADMIN).post(f'/app/admin/settings/{group}', data={**data, 'reason': 'raising both'})

    def stored(self, key):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT value FROM settings WHERE key = :k'), {'k': key}).scalar()

    # --- settings that are only valid together -------------------------------------------------------------------
    def test_two_alert_times_raised_together_are_saved(self):
        self.addCleanup(self.clear_settings)
        self.clear_settings()
        r = self.save('operations', operations__restaurant_slow_minutes='70', operations__late_order_minutes='120')
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual((self.stored('operations.restaurant_slow_minutes'),
                          self.stored('operations.late_order_minutes')), (70, 120))

    def test_the_wallet_limits_raised_together_are_saved(self):
        self.addCleanup(self.clear_settings)
        self.clear_settings()
        r = self.save('wallet', wallet__max_top_up_rwf='1100000', wallet__max_balance_rwf='1500000')
        self.assertEqual(r.status_code, 303, r.text)

    def test_values_that_do_not_fit_together_are_still_refused(self):
        self.addCleanup(self.clear_settings)
        self.clear_settings()
        r = self.save('operations', operations__restaurant_slow_minutes='90', operations__late_order_minutes='80')
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('late_order_minutes must not be shorter than restaurant_slow_minutes', r.text)
        self.assertIsNone(self.stored('operations.restaurant_slow_minutes'))
        self.assertIsNone(self.stored('operations.late_order_minutes'))

    # --- commission ----------------------------------------------------------------------------------------------
    def test_an_unchanged_commission_does_not_claim_the_owner_was_told(self):
        admin = self.as_phone(ADMIN)
        rid, bps = self.one('SELECT id, commission_bps FROM restaurants ORDER BY id LIMIT 1')
        url = f'/app/admin/settings/restaurants/{rid}/commission'
        r = admin.post(url, data={'commission': f'{bps / 100:g}', 'reason': 'no change'}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('The owner has been told', r.text)
        self.assertIn('Nothing changed', r.text)
        r = admin.post(url, data={'commission': f'{(bps + 100) / 100:g}', 'reason': 'new rate'}, follow_redirects=True)
        self.assertIn('Saved. The owner has been told.', r.text)
        admin.post(url, data={'commission': f'{bps / 100:g}', 'reason': 'put it back'})

    # --- sign-out ------------------------------------------------------------------------------------------------
    def test_signing_out_leaves_no_cart_or_address_on_the_device(self):
        for path in ('/app/sign-out', '/app/sign-out-everywhere'):
            with self.subTest(path=path):
                b = self.browser()
                self.add(b, 'm1')
                self.assertIn('ke_cart', b.cookies.keys())
                self.assertIn('ke_loc', b.cookies.keys())
                self.assertEqual(b.post(path).status_code, 303)
                self.assertNotIn('ke_cart', b.cookies.keys())
                self.assertNotIn('ke_loc', b.cookies.keys())

    # --- error page ----------------------------------------------------------------------------------------------
    def test_the_error_page_sends_each_role_to_its_own_home(self):
        cases = ((self.as_phone(ADMIN), '/app/admin/operations'),
                 (self.as_phone(OWNER), '/app/restaurant/dashboard'), (self.browser(), '/app/'))
        for browser, home in cases:
            with self.subTest(home=home):
                r = browser.get('/app/no-such-page', headers={'accept': 'text/html'})
                self.assertEqual(r.status_code, 404)
                self.assertIn(f'href="{home}">Go to home</a>', r.text)
                self.assertEqual(browser.get(home).status_code, 200)

    # --- cancelling twice ----------------------------------------------------------------------------------------
    def test_a_second_cancel_says_it_is_already_cancelled(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.assertEqual(b.post(f'/app/orders/{oid}/cancel').status_code, 303)
        r = b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(r.status_code, 409)
        self.assertIn('This order is already cancelled.', r.text)
        self.assertNotIn('already being prepared', r.text)


    def test_cancelling_a_delivered_order_says_it_was_delivered(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status = 'delivered' WHERE id = :o"), {'o': oid})
        r = b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(r.status_code, 409)
        self.assertIn('already delivered', r.text)

if __name__ == '__main__':
    unittest.main()
