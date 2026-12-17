"""The wallet is "coming soon": it ships switched off (config/wallet.json "enabled": false).

While it is off, customers pay for orders only through the payment methods at checkout (mobile money), the Wallet row in
More says Coming soon, and nothing about the wallet can be used: not the pages, not top-ups, not PINs, and not paying an
order from it. All the wallet code and its tests stay (test_wallet.py, test_wallet_pages.py run with it switched on),
so turning it on later is one setting.
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import wallet  # noqa: E402
from app.api import create_app  # noqa: E402
from test_web import NEAR, NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

WALLET = '/app/more/wallet'


def visible(html):
    return re.sub(r'<[^>]+>', ' ', html).replace('&#39;', "'").replace('&amp;', '&')


@unittest.skipUnless(READY, SKIP)
class WalletComingSoonTests(PageHarness, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # the app a customer gets today: the shipped wallet.json, which has the wallet off
        cls.soon_app = create_app(cls.engine, cls.auth, lambda: NOW, provider=cls.provider, simulated_payments=True)

    def soon_browser(self, located=True):
        b = client(self.soon_app)
        phone = self.phone()
        b.phone = phone
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual(r.status_code, 303, r.text)
        if located:
            b.post('/app/location', data={'lat': str(NEAR[0]), 'lng': str(NEAR[1])})
        return b

    def count(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).scalar()

    def test_the_shipped_setting_is_off_and_the_test_app_for_the_wallet_tests_is_on(self):
        self.assertIs(wallet.load_wallet_config().enabled, False)
        self.assertIs(self.wallet_on.enabled, True)

    # --- More --------------------------------------------------------------------------------------------------
    def test_the_more_menu_marks_the_wallet_row_coming_soon_and_only_that_row(self):
        html = self.soon_browser().get('/app/more').text
        row = re.search(r'<a class="menu-row" href="/app/more/wallet">(.*?)</a>', html, re.S).group(1)
        self.assertIn('Coming soon', visible(row))
        self.assertEqual(html.count('Coming soon'), 1)
        self.assertRegex(row, r'class="menu-tag"')

    def test_the_wallet_row_is_a_plain_row_when_the_wallet_is_on(self):
        html = self.browser().get('/app/more').text
        self.assertNotIn('Coming soon', html)

    def test_the_coming_soon_words_come_in_french_too(self):
        b = self.soon_browser()
        b.post('/app/more/language', data={'language': 'fr'})
        self.assertIn('Bientôt disponible', b.get('/app/more').text)
        text = visible(b.get(WALLET).text)
        self.assertIn('Le portefeuille arrive bientôt', text)

    # --- the wallet screen -------------------------------------------------------------------------------------
    def test_the_wallet_page_says_it_is_coming_soon_and_offers_nothing(self):
        b = self.soon_browser()
        r = b.get(WALLET)
        html, text = r.text, visible(r.text)
        self.assertEqual(r.status_code, 200)
        self.assertRegex(html, r'<a class="link" href="/app/more">Back to More</a>')
        self.assertRegex(html, r'<h2>Wallet</h2>')
        self.assertIn('The wallet is coming soon', text)
        self.assertIn('mobile money at checkout', text)
        for gone in ('Balance', 'Top up', 'top-up', 'PIN', 'history', 'History', '<form'):
            self.assertNotIn(gone, html, gone)

    def test_every_other_wallet_address_sends_the_customer_back_to_the_coming_soon_page(self):
        b = self.soon_browser()
        gets = ('/top-up', '/top-up/anything', '/verify', '/verify?next=pin', '/pin', '/pin/reset')
        posts = ('/top-up', '/top-up/anything/demo-approve', '/verify/send', '/verify', '/pin', '/pin/reset')
        for path in gets:
            r = b.get(WALLET + path)
            self.assertEqual((r.status_code, r.headers.get('location')), (303, WALLET), path)
        for path in posts:
            r = b.post(WALLET + path, data={'amount': '5000', 'method': 'mtn_momo', 'payer_phone': '0788123456',
                                            'code': '123456', 'pin': '7391', 'new_pin': '7391', 'confirm_pin': '7391',
                                            'key': 'k1', 'next': 'pin'})
            self.assertEqual((r.status_code, r.headers.get('location')), (303, WALLET), path)

    def test_nothing_is_written_when_someone_tries_the_wallet_anyway(self):
        b = self.soon_browser()
        uid = self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]
        b.post(WALLET + '/top-up', data={'amount': '5000', 'method': 'mtn_momo', 'payer_phone': '0788123456', 'key': 'k2'})
        b.post(WALLET + '/pin', data={'new_pin': '7391', 'confirm_pin': '7391'})
        for table in ('wallet_top_ups', 'wallet_entries', 'wallet_accounts'):
            self.assertEqual(self.count(f'SELECT count(*) FROM {table} WHERE user_id = :u', u=uid), 0, table)

    def test_a_signed_out_visitor_still_goes_to_sign_in(self):
        anon = client(self.soon_app)
        r = anon.get(WALLET)
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))

    # --- checkout and paying -----------------------------------------------------------------------------------
    def test_checkout_offers_mobile_money_and_shows_the_wallet_as_coming_soon(self):
        b = self.soon_browser()
        self.add(b, 'm1')
        html = b.get('/app/checkout').text
        self.assertRegex(html, r'<input[^>]*type="radio"[^>]*name="method"[^>]*value="momo"[^>]*checked')
        self.assertEqual(len(re.findall(r'name="method"', html)), 1)  # the only choice you can make
        self.assertNotIn('value="wallet"', html)
        self.assertRegex(html, r'(?s)<li class="pay-option off">.*?Wallet.*?Coming soon.*?</li>')
        self.assertRegex(html, r'(?s)<li class="pay-option off">.*?Card.*?Coming later.*?</li>')
        self.assertNotIn('name="pin"', html)
        self.assertNotIn('Create a PIN', html)
        self.assertNotIn('Add money', html)

    def test_checkout_with_the_wallet_on_still_offers_it(self):
        b = self.browser()
        self.add(b, 'm1')
        html = b.get('/app/checkout').text
        self.assertRegex(html, r'<input[^>]*name="method"[^>]*value="wallet"')

    def test_an_order_cannot_be_placed_by_naming_the_wallet(self):
        b = self.soon_browser()
        self.add(b, 'm1')
        before = self.count('SELECT count(*) FROM orders o JOIN users u ON u.id = o.customer_id WHERE u.phone = :p', p=b.phone)
        r, _ = self.place(b, method='wallet', pin='7391')
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('Choose how to pay', visible(r.text))
        self.assertEqual(self.count('SELECT count(*) FROM orders o JOIN users u ON u.id = o.customer_id WHERE u.phone = :p',
                                    p=b.phone), before)

    def test_the_refusal_page_still_has_mobile_money_selected(self):
        b = self.soon_browser()
        self.add(b, 'm1')
        r, _ = self.place(b, method='wallet', pin='7391')
        self.assertEqual(r.status_code, 400)
        self.assertRegex(r.text, r'<input[^>]*type="radio"[^>]*name="method"[^>]*value="momo"[^>]*checked')
        self.assertNotIn('value="wallet"', r.text)

    def test_paying_by_mobile_money_works_as_before(self):
        b = self.soon_browser()
        self.add(b, 'm1')
        r, _ = self.place(b, method='momo')
        self.assertEqual(r.status_code, 303, r.text)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        pay = b.get(f'/app/orders/{oid}/pay')
        self.assertEqual(pay.status_code, 200)
        self.assertNotIn('Your wallet', pay.text)
        self.assertNotIn('pay-wallet', pay.text)
        self.pay(b, oid)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :i', i=oid)[0], 'paid')

    def test_the_pay_from_wallet_address_does_nothing_while_the_wallet_is_off(self):
        b = self.soon_browser()
        self.add(b, 'm1')
        r, _ = self.place(b, method='momo')
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        r = b.post(f'/app/orders/{oid}/pay-wallet', data={'pin': '7391'})
        self.assertEqual((r.status_code, r.headers['location']), (303, f'/app/orders/{oid}/pay'))
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :i', i=oid)[0], 'pending')
        self.assertEqual(self.count("SELECT count(*) FROM payments WHERE order_id = :i AND provider = 'wallet'", i=oid), 0)

    def test_the_pay_from_wallet_address_still_checks_the_order_belongs_to_the_customer(self):
        a, other = self.soon_browser(), self.soon_browser()
        self.add(a, 'm1')
        r, _ = self.place(a, method='momo')
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.assertEqual(other.post(f'/app/orders/{oid}/pay-wallet', data={'pin': '7391'}).status_code, 404)


if __name__ == '__main__':
    unittest.main()
