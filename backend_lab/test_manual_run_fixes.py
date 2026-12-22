"""The five bugs found when the manual test plan was run on 23 December 2026. Page tests; they need Postgres like the
other page tests.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import test_web  # noqa: E402  (the module, so its own tests are not collected here again)

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

ADMIN, OWNER = '+250788300001', '+250788300002'
CSS = (ROOT / 'app' / 'web' / 'static' / 'style.css').read_text(encoding='utf-8')


@unittest.skipUnless(test_web.READY, test_web.SKIP)
class ManualRunBugTests(test_web.PageHarness, unittest.TestCase):
    def as_phone(self, phone):
        b = test_web.client(self.app)
        b.cookies.set('ke_session', self.known_token(phone))
        return b

    def set_order(self, oid, **values):
        with self.engine.begin() as c:
            sets = ', '.join(f'{k} = :{k}' for k in values)
            c.execute(sa.text(f'UPDATE orders SET {sets} WHERE id = :o'), {'o': oid, **values})

    # ADM-004
    def test_a_cancelled_paid_order_stays_on_the_admin_live_list(self):
        c = self.browser()
        oid = self.placed_order_id(c)
        self.pay(c, oid)
        admin = self.as_phone(ADMIN)
        self.assertIn(oid[:8], admin.get('/app/admin/operations').text)
        self.assertEqual(c.post(f'/app/orders/{oid}/cancel').status_code, 303)
        page = admin.get('/app/admin/operations').text
        self.assertIn(oid[:8], page)
        self.assertIn('Cancelled', page[page.index(oid[:8]):page.index(oid[:8]) + 600])

    def test_an_order_cancelled_before_paying_never_reaches_the_live_list(self):
        c = self.browser()
        oid = self.placed_order_id(c)
        self.assertEqual(c.post(f'/app/orders/{oid}/cancel').status_code, 303)
        self.assertNotIn(oid[:8], self.as_phone(ADMIN).get('/app/admin/operations').text)

    # RES-164
    def test_the_restaurant_courier_map_notices_delivery(self):
        c = self.browser()
        oid = self.placed_order_id(c)
        self.pay(c, oid)
        owner = self.as_phone(OWNER)
        url = f'/app/restaurant/orders/{oid}/courier'
        self.set_order(oid, status='picked_up')
        self.assertIn('data-status="picked_up"', owner.get(url).text)
        self.set_order(oid, status='delivered')
        page = owner.get(url).text
        self.assertIn('This order has been delivered.', page)
        self.assertNotIn('id="courier-map"', page)
        self.set_order(oid, status='cancelled')
        page = owner.get(url).text
        self.assertIn('This order was cancelled.', page)
        self.assertNotIn('id="courier-map"', page)

    # ACC-209
    def test_back_on_the_privacy_notice_returns_to_about_us(self):
        b = self.browser()
        self.assertIn('href="/app/privacy?from=about"', b.get('/app/more/about').text)
        self.assertIn('class="link" href="/app/more/about">Back<', b.get('/app/privacy?from=about').text)
        other = b.get('/app/privacy?from=https://example.com').text
        self.assertIn('class="link" href="/app/welcome">Back<', other)
        self.assertNotIn('example.com', other)

    # ACC-252, ACC-253, ACC-258: the layout itself was checked in a browser
    def test_the_personal_tabs_may_wrap(self):
        self.assertIn('class="tabs tabs-wrap"', self.browser().get('/app/more/personal').text)
        self.assertRegex(CSS, r'\.tabs-wrap a \{[^}]*white-space: normal')

    def test_a_long_more_menu_tag_may_wrap(self):
        rule = CSS[CSS.index('.menu-tag {'):].split('}')[0]
        self.assertNotIn('nowrap', rule)
        self.assertIn('flex: 0 1 auto', rule)

    def test_a_long_address_label_wraps_inside_its_card(self):
        self.assertRegex(CSS, r'\.address-main \{[^}]*min-width: 0;[^}]*overflow-wrap: anywhere')


if __name__ == '__main__':
    unittest.main()
