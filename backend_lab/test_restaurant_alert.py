"""The restaurant's Orders page rings while a new order waits.

A browser only allows sound after a tap, and a full page reload would take that permission away, so the page
refreshes its order list by script. Without scripts it still reloads itself.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import test_web  # noqa: E402
from test_web import PageHarness, READY, SKIP  # noqa: E402

SCRIPT = ROOT / 'app' / 'web' / 'static' / 'order-alert.js'


class ScriptTests(unittest.TestCase):
    def test_it_rings_while_a_new_order_waits_and_needs_no_download(self):
        js = SCRIPT.read_text(encoding='utf-8')
        self.assertIn('AudioContext', js)  # made by the browser: no sound file
        self.assertIn('[data-new-order]', js)
        self.assertIn('/app/restaurant/notifications', js)  # the bell's count still updates
        self.assertIn('setInterval', js)
        self.assertIn('.resume()', js)  # after a reload the sound comes back on the first tap
        self.assertNotIn('http://', js)
        self.assertNotIn('https://', js)
        self.assertNotIn('eval(', js)


@unittest.skipUnless(READY, SKIP)
class OrdersPageTests(PageHarness, unittest.TestCase):
    owner_browser = test_web.PageTests.owner_browser
    placed_order_id = test_web.PageTests.placed_order_id
    place = test_web.PageTests.place
    add = test_web.PageTests.add
    pay = test_web.PageTests.pay

    def test_the_orders_page_has_the_button_and_marks_new_orders(self):
        customer = self.browser()
        oid = self.placed_order_id(customer)
        self.pay(customer, oid)
        page = self.owner_browser().get('/app/restaurant/orders').text
        self.assertIn('data-alert-button', page)
        self.assertIn('data-board', page)
        self.assertIn(f'data-new-order="{oid}"', page)
        self.assertIn('<script src="/app/static/order-alert.js" defer></script>', page)
        self.assertRegex(page, r'<noscript>\s*<meta http-equiv="refresh" content="15">\s*</noscript>')
        self.assertNotRegex(page, r'(?<!<noscript>)\s<meta http-equiv="refresh"')
        owner = self.owner_browser()
        owner.post(f'/app/restaurant/orders/{oid}/accept')
        self.assertNotIn(f'data-new-order="{oid}"', owner.get('/app/restaurant/orders').text)


if __name__ == '__main__':
    unittest.main()
