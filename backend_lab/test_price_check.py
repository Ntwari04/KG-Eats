"""The price the customer saw is the price they are charged. The checkout form (and, optionally, the JSON API) sends the
total it showed; if the order now prices differently (a menu price or a fee changed in between), nothing is ordered or
charged and the customer is shown the new total. The sent figure is only compared: the server still calculates every
price. Page tests; they need Postgres like the other page tests.
"""
import json
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import CITY, PageHarness, NOW, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app import wallet
except ImportError:
    sa = None


@unittest.skipUnless(READY, SKIP)
class PriceCheckTests(PageHarness, unittest.TestCase):
    def setUp(self):
        with self.engine.connect() as c:
            self.price = c.execute(sa.text("SELECT price_rwf FROM menu_items WHERE id = 'm1'")).scalar()

    def tearDown(self):
        self.set_price(self.price)

    def set_price(self, price):
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE menu_items SET price_rwf = :p WHERE id = 'm1'"), {'p': price})

    def counts(self):
        with self.engine.connect() as c:
            return tuple(c.execute(sa.text(f'SELECT count(*) FROM {t}')).scalar() for t in ('orders', 'payments'))

    def checkout_form(self, b):
        page = b.get('/app/checkout').text
        hidden = dict(re.findall(r'<input type="hidden" name="(key|tip|quoted)" value="([^"]*)"', page))
        return {**hidden, 'landmark': 'Blue gate', 'payer_phone': '0788123456'}, page

    def shopper(self):
        b = self.browser()
        self.add(b, 'm1')
        return b

    def test_the_form_carries_the_total_it_shows(self):
        data, page = self.checkout_form(self.shopper())
        shown = re.search(r'class="row total"><span>Total</span><span>([\d,]+) RWF', page).group(1)
        self.assertEqual(int(data['quoted']), int(shown.replace(',', '')))

    def test_a_price_that_went_up_orders_and_charges_nothing_and_shows_the_new_total(self):
        b = self.shopper()
        data, _ = self.checkout_form(b)
        before = self.counts()
        self.set_price(self.price + 700)
        r = b.post('/app/checkout', data=data)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.counts(), before)
        new = int(data['quoted']) + 700
        self.assertIn('The price changed', r.text)
        self.assertIn(f'now {new:,} RWF', r.text)
        self.assertIn(f'name="quoted" value="{new}"', r.text)
        self.assertIn('value="Blue gate"', r.text)  # what they typed stays
        fresh = dict(re.findall(r'<input type="hidden" name="(key|tip|quoted)" value="([^"]*)"', r.text))
        again = b.post('/app/checkout', data={**data, **fresh})
        self.assertEqual(again.status_code, 303, again.text)
        oid = re.search(r'/app/orders/([^/]+)/pay', again.headers['location']).group(1)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text('SELECT total_rwf FROM orders WHERE id = :o'), {'o': oid}).scalar(), new)

    def test_a_price_that_went_down_is_shown_first_too(self):
        b = self.shopper()
        data, _ = self.checkout_form(b)
        before = self.counts()
        self.set_price(self.price - 100)
        r = b.post('/app/checkout', data=data)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.counts(), before)

    def test_an_unchanged_price_orders_as_before(self):
        b = self.shopper()
        data, _ = self.checkout_form(b)
        self.assertEqual(b.post('/app/checkout', data=data).status_code, 303)

    def test_sending_the_same_order_again_after_a_change_returns_that_order(self):
        b = self.shopper()
        data, _ = self.checkout_form(b)
        cart = {k: v for k, v in b.cookies.items()}
        first = b.post('/app/checkout', data=data)
        self.assertEqual(first.status_code, 303)
        made = self.counts()
        self.set_price(self.price + 700)
        for name, value in cart.items():
            b.cookies.set(name, value)  # the back button: the same cart and the same form sent again
        second = b.post('/app/checkout', data=data)
        self.assertEqual(second.status_code, 303, second.text)
        self.assertEqual(second.headers['location'], first.headers['location'])
        self.assertEqual(self.counts(), made)

    def test_a_made_up_total_never_sets_the_price(self):
        b = self.shopper()
        data, _ = self.checkout_form(b)
        before = self.counts()
        for junk in ('1', '-5', '0', 'abc', '1e3', '9' * 40):
            with self.subTest(junk=junk[:10]):
                r = b.post('/app/checkout', data={**data, 'quoted': junk})
                self.assertEqual(r.status_code, 409, r.text)
                self.assertEqual(self.counts(), before)

    def test_a_form_without_the_total_still_orders(self):
        b = self.shopper()
        data, _ = self.checkout_form(b)
        data.pop('quoted')
        self.assertEqual(b.post('/app/checkout', data=data).status_code, 303)

    def test_paying_from_the_wallet_is_checked_the_same_way(self):
        b = self.shopper()
        uid = self.api(b.cookies.get('ke_session'), 'GET', '/me').json()['id']
        with self.engine.begin() as c:
            wallet.set_pin(c, uid, '4827', self.auth.pin_secret(), self.wallet_on, NOW)
            wallet.credit(c, uid, 'top_up', 100_000, f'price-check-{uid}')
        data, _ = self.checkout_form(b)
        data.update(method='wallet', pin='4827')
        before = self.counts()
        self.set_price(self.price + 700)
        r = b.post('/app/checkout', data=data)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn('The price changed', r.text)
        self.assertEqual(self.counts(), before)
        with self.engine.connect() as c:
            self.assertEqual(wallet.balance(c, uid), 100_000)
        fresh = dict(re.findall(r'<input type="hidden" name="(key|tip|quoted)" value="([^"]*)"', r.text))
        self.assertEqual(b.post('/app/checkout', data={**data, **fresh}).status_code, 303)

    def test_the_total_after_a_promo_code_is_the_one_checked(self):
        with self.engine.begin() as c:
            c.execute(sa.text(
                'INSERT INTO promo_codes (id, code, kind, amount_rwf, min_food_rwf, starts_at, ends_at, max_uses, '
                "first_order_only, active, created_by) VALUES ('price-check-promo', 'CHECK500', 'amount', 500, 0, "
                ":a, :b, 100, false, true, 'admin-1')"), {'a': NOW - timedelta(days=1), 'b': NOW + timedelta(days=1)})
        b = self.shopper()
        page = b.get('/app/checkout?promo=CHECK500').text
        data = dict(re.findall(r'<input type="hidden" name="(key|tip|quoted|promo)" value="([^"]*)"', page))
        data.update(landmark='Blue gate', payer_phone='0788123456')
        self.assertEqual(data['promo'], 'CHECK500')
        r = b.post('/app/checkout', data=data)
        self.assertEqual(r.status_code, 303, r.text)

    def test_the_json_api_checks_it_when_it_is_sent(self):
        token = self.browser().cookies.get('ke_session')
        body = {'restaurant_id': 'r1', 'items': [{'item_id': 'm1', 'quantity': 1}], 'lat': CITY[0], 'lng': CITY[1],
                'address': 'Kigali, blue gate', 'payer_phone': '0788123456'}
        total = self.api(token, 'POST', '/quotes', json={k: body[k] for k in ('restaurant_id', 'items', 'lat', 'lng')}
                         ).json()['total_rwf']
        before = self.counts()

        def order(key, **extra):
            return client(self.app).post('/orders', json={**body, **extra},
                                         headers={'Authorization': f'Bearer {token}', 'Idempotency-Key': key})
        r = order('price-check-1', quoted_total_rwf=total - 1)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn(f'now {total:,} RWF', r.text)
        self.assertEqual(self.counts(), before)
        self.assertEqual(order('price-check-1', quoted_total_rwf=total).status_code, 201)
        self.assertEqual(order('price-check-2').status_code, 201)


if __name__ == '__main__':
    unittest.main()
