"""Promo codes (app/promos.py, migration 0029, config/promos.json).

The platform pays for the discount: the customer pays less, the restaurant is still paid on the full food price with
its usual commission, and the courier's pay and tip do not change. The discount comes off the food only, never the
delivery fee or the tip, and the platform's take on the order goes down by the same amount (below zero if need be).

A code is a fixed amount off, or a percentage off up to a maximum. It has start and end dates, a minimum food amount,
a total number of uses and may be for first orders only. Each customer uses a code once. A use counts while its order
is not cancelled and its payment has not failed or timed out, so a failed payment gives the use back; paying that
order again checks the limits again.

Pure checks always run; the rest need Postgres like the page tests.
"""
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import promos  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app.api import create_app
    from app.payments import service as payments
except ImportError:
    sa = None

FOOD = 11_000  # m1 Isombe 4,500 + m3 Brochettes 6,500


def amount_promo(amount):
    return {'kind': 'amount', 'amount_rwf': amount, 'percent_bps': None, 'max_discount_rwf': None}


def percent_promo(bps, cap):
    return {'kind': 'percent', 'amount_rwf': None, 'percent_bps': bps, 'max_discount_rwf': cap}


class DiscountTests(unittest.TestCase):
    def test_a_fixed_amount_comes_off_but_never_more_than_the_food(self):
        self.assertEqual(promos.discount_for(amount_promo(2000), 11_000), 2000)
        self.assertEqual(promos.discount_for(amount_promo(2000), 1500), 1500)

    def test_a_percentage_is_rounded_half_up_to_whole_rwf_and_capped(self):
        self.assertEqual(promos.discount_for(percent_promo(2000, 3000), 11_000), 2200)
        self.assertEqual(promos.discount_for(percent_promo(2000, 3000), 20_000), 3000)
        self.assertEqual(promos.discount_for(percent_promo(1250, 9999), 4_502), 563)  # 562.75 -> 563
        self.assertEqual(promos.discount_for(percent_promo(1250, 9999), 4_500), 563)  # 562.5 -> 563 (half up)
        self.assertEqual(promos.discount_for(percent_promo(10_000, 50_000), 4_500), 4_500)

    def test_amounts_are_whole_numbers(self):
        for value in (11_000.0, '11000', True):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                promos.discount_for(amount_promo(2000), value)

    def test_codes_are_four_to_twenty_letters_or_digits_in_capitals(self):
        self.assertEqual(promos.normalize_code('  save2k '), 'SAVE2K')
        for bad in ('', 'abc', 'x' * 21, 'SAVE 2K', 'SAVE-2K', 'ÉTÉ2026', '١٢٣٤'):
            with self.subTest(bad=bad), self.assertRaises(promos.PromoError):
                promos.normalize_code(bad)

    def test_the_ceilings_come_from_config(self):
        cfg = promos.load_promos_config()
        self.assertEqual((cfg.max_percent_bps, cfg.max_discount_rwf), (5000, 20_000))
        with self.assertRaises(ValueError):
            promos.PromosConfig(max_percent_bps=12_000, max_discount_rwf=20_000)
        with self.assertRaises(ValueError):
            promos.PromosConfig(max_percent_bps=5000, max_discount_rwf=0)


class FormTests(unittest.TestCase):
    cfg = promos.PromosConfig(max_percent_bps=5000, max_discount_rwf=20_000)

    def form(self, **change):
        base = {'code': 'save2k', 'kind': 'amount', 'amount': '2000', 'percent': '', 'max_discount': '',
                'min_food': '', 'starts': '2026-12-01', 'ends': '2026-12-31', 'max_uses': '100', 'first_order': ''}
        base.update(change)
        return base

    def test_a_fixed_amount_code(self):
        got = promos.parse_form(self.form(), self.cfg, 120)
        self.assertEqual((got['code'], got['kind'], got['amount_rwf'], got['percent_bps'], got['min_food_rwf'],
                          got['max_uses'], got['first_order_only']), ('SAVE2K', 'amount', 2000, None, 0, 100, False))
        # dates are Kigali days: from the start of the first to the end of the last (UTC+2)
        self.assertEqual(got['starts_at'].isoformat(), '2026-11-30T22:00:00+00:00')
        self.assertEqual(got['ends_at'].isoformat(), '2026-12-31T22:00:00+00:00')

    def test_a_percentage_code_needs_a_maximum(self):
        got = promos.parse_form(self.form(kind='percent', amount='', percent='12.5', max_discount='3000',
                                          min_food='5000', first_order='on'), self.cfg, 120)
        self.assertEqual((got['percent_bps'], got['max_discount_rwf'], got['amount_rwf'], got['min_food_rwf'],
                          got['first_order_only']), (1250, 3000, None, 5000, True))
        with self.assertRaises(ValueError):
            promos.parse_form(self.form(kind='percent', amount='', percent='20', max_discount=''), self.cfg, 120)

    def test_nonsense_is_refused_with_a_reason(self):
        for label, change in {
                'bad code': {'code': 'no'}, 'no kind': {'kind': 'free'}, 'no amount': {'amount': ''},
                'zero amount': {'amount': '0'}, 'too much': {'amount': '20001'}, 'decimal amount': {'amount': '10.5'},
                'too big a percent': {'kind': 'percent', 'amount': '', 'percent': '51', 'max_discount': '1000'},
                'cap too high': {'kind': 'percent', 'amount': '', 'percent': '10', 'max_discount': '20001'},
                'ends before it starts': {'starts': '2026-12-31', 'ends': '2026-12-01'},
                'bad date': {'starts': '31/12/2026'}, 'no uses': {'max_uses': '0'},
                'negative minimum': {'min_food': '-1'}}.items():
            with self.subTest(label), self.assertRaises(ValueError):
                promos.parse_form(self.form(**change), self.cfg, 120)


@unittest.skipUnless(READY, SKIP)
class PromoCheckoutTests(PageHarness, unittest.TestCase):
    def promo(self, code, **kw):
        row = {'id': 'p-' + code.lower(), 'code': code, 'kind': 'amount', 'amount_rwf': 2000, 'percent_bps': None,
               'max_discount_rwf': None, 'min_food_rwf': 0, 'starts_at': NOW - timedelta(days=1),
               'ends_at': NOW + timedelta(days=7), 'max_uses': 100, 'first_order_only': False, 'active': True}
        row.update(kw)
        with self.engine.begin() as c:
            c.execute(sa.text(
                'INSERT INTO promo_codes (id, code, kind, amount_rwf, percent_bps, max_discount_rwf, min_food_rwf, '
                'starts_at, ends_at, max_uses, first_order_only, active, created_by) VALUES (:id, :code, :kind, '
                ":amount_rwf, :percent_bps, :max_discount_rwf, :min_food_rwf, :starts_at, :ends_at, :max_uses, "
                ":first_order_only, :active, 'admin-1')"), row)
        return row['id']

    def fill(self, b):
        self.add(b, 'm1')
        self.add(b, 'm3')

    def order_row(self, oid):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT * FROM orders WHERE id = :o'), {'o': oid}).mappings().one()

    def placed(self, b, code):
        self.fill(b)
        r, _ = self.place(b, promo=code)
        self.assertEqual(r.status_code, 303, r.text)
        return re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)

    def fail_payment(self, oid):
        with self.engine.begin() as c:
            pid = c.execute(sa.text("SELECT id FROM payments WHERE order_id = :o AND status = 'pending'"),
                            {'o': oid}).scalar()
            payments.apply_outcome(c, pid, 'failed', NOW)

    # --- checkout ---------------------------------------------------------------------------------------------
    def test_checkout_has_a_promo_field(self):
        b = self.browser()
        self.fill(b)
        html = b.get('/app/checkout').text
        self.assertRegex(html, r'(?s)<form[^>]*method="get"[^>]*action="/app/checkout".*?name="promo"')
        self.assertIn('<label for="promo"', html)

    def test_applying_a_code_shows_the_discount_and_the_lower_total(self):
        self.promo('SAVE2K')
        b = self.browser()
        self.fill(b)
        plain = b.get('/app/checkout').text
        total = int(re.search(r'<div class="row total"><span>Total</span><span>([\d,]+) RWF', plain).group(1)
                    .replace(',', ''))
        html = b.get('/app/checkout?promo=save2k').text
        self.assertIn('Promo SAVE2K', html)
        self.assertIn('−2,000 RWF', html)
        self.assertIn(f'<div class="row total"><span>Total</span><span>{total - 2000:,} RWF', html)
        self.assertIn('name="promo" value="SAVE2K"', html)  # carried into the order form
        self.assertRegex(html, r'href="/app/checkout\?tip=\d+&amp;promo=SAVE2K"')  # the tip chips keep it
        self.assertIn('href="/app/checkout?tip=0"', html)  # and one link takes it off

    def test_a_code_that_cannot_be_used_says_why_and_the_order_is_priced_without_it(self):
        self.promo('LATE01', ends_at=NOW - timedelta(minutes=1))
        self.promo('SOON01', starts_at=NOW + timedelta(days=1))
        self.promo('OFF001', active=False)
        self.promo('BIGONE', min_food_rwf=20_000)
        b = self.browser()
        self.fill(b)
        for code, reason in (('NOPE99', 'We do not know that promo code'), ('LATE01', 'has expired'),
                             ('SOON01', 'is not valid yet'), ('OFF001', 'no longer available'),
                             ('BIGONE', 'at least 20,000 RWF of food'), ('x', 'We do not know that promo code')):
            with self.subTest(code):
                html = b.get(f'/app/checkout?promo={code}').text
                self.assertIn(reason, html)
                self.assertNotIn('Promo ' + code.upper(), html)
                self.assertRegex(html, r'id="promo-error"')

    def test_placing_the_order_takes_the_discount_off_the_food_and_out_of_the_platform_take_only(self):
        self.promo('TAKE2K')
        b = self.browser()
        oid = self.placed(b, 'take2k')
        row = self.order_row(oid)
        self.assertEqual((row['subtotal_rwf'], row['discount_rwf'], row['promo_code_id']), (FOOD, 2000, 'p-take2k'))
        self.assertEqual(row['total_rwf'], FOOD + row['delivery_rwf'] + row['tip_rwf'] - 2000)
        self.assertEqual(row['commission_rwf'], FOOD * 1500 // 10_000)  # the restaurant's share is unchanged
        self.assertEqual(row['platform_take_rwf'],
                         row['commission_rwf'] + row['delivery_rwf'] - row['courier_pay_rwf'] - 2000)
        amount = self.one("SELECT amount_rwf FROM payments WHERE order_id = :o", o=oid)[0]
        self.assertEqual(amount, row['total_rwf'])  # the customer is asked for the lower total
        self.pay(b, oid)
        page = b.get(f'/app/orders/{oid}').text
        self.assertIn('Promo TAKE2K', page)
        self.assertIn('−2,000 RWF', page)

    def test_a_big_discount_can_take_the_platform_below_zero_but_never_the_customer(self):
        self.promo('HUGE01', amount_rwf=20_000)
        b = self.browser()
        oid = self.placed(b, 'HUGE01')
        row = self.order_row(oid)
        self.assertEqual(row['discount_rwf'], FOOD)  # never more than the food
        self.assertEqual(row['total_rwf'], row['delivery_rwf'] + row['tip_rwf'])
        self.assertLess(row['platform_take_rwf'], 0)

    def test_an_order_without_a_code_is_unchanged(self):
        b = self.browser()
        self.fill(b)
        r, _ = self.place(b)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        row = self.order_row(oid)
        self.assertEqual((row['discount_rwf'], row['promo_code_id']), (0, None))

    def test_the_finance_report_still_balances_with_discounted_orders(self):
        from app.payments.service import load_payments_config
        from app.reconciliation import reconciliation_report
        self.promo('BOOKS1')
        b = self.browser()
        oid = self.placed(b, 'BOOKS1')
        self.pay(b, oid)
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status = 'delivered' WHERE id = :o"), {'o': oid})
        with self.engine.connect() as c:
            totals = reconciliation_report(c, NOW, load_payments_config())['totals']
        self.assertGreaterEqual(totals['discount_rwf'], 2000)
        self.assertTrue(totals['balanced'], totals)

    # --- limits ----------------------------------------------------------------------------------------------
    def test_each_customer_uses_a_code_once(self):
        self.promo('ONCE01')
        b = self.browser()
        self.placed(b, 'ONCE01')
        self.fill(b)
        r, _ = self.place(b, promo='ONCE01')
        self.assertEqual(r.status_code, 409)
        self.assertIn('already used this promo code', r.text)
        self.assertIn('already used this promo code', b.get('/app/checkout?promo=ONCE01').text)

    def test_a_code_runs_out_after_its_uses(self):
        self.promo('TWICE1', max_uses=2)
        for _ in range(2):
            self.placed(self.browser(), 'TWICE1')
        b = self.browser()
        self.fill(b)
        r, _ = self.place(b, promo='TWICE1')
        self.assertEqual(r.status_code, 409)
        self.assertIn('has been used up', r.text)

    def test_a_failed_payment_gives_the_use_back(self):
        self.promo('BACK01', max_uses=1)
        first = self.browser()
        oid = self.placed(first, 'BACK01')
        self.fail_payment(oid)
        self.placed(self.browser(), 'BACK01')  # the one use is free again

    def test_paying_a_failed_order_again_checks_the_code_again(self):
        self.promo('RETRY1', max_uses=1)
        first = self.browser()
        oid = self.placed(first, 'RETRY1')
        self.fail_payment(oid)
        self.placed(self.browser(), 'RETRY1')  # someone else took the use meanwhile
        r = first.post(f'/app/orders/{oid}/pay', data={'payer_phone': '0788123456'})
        self.assertEqual(r.status_code, 409)
        self.assertIn('promo code', r.text)
        self.assertIn('place the order again', r.text.lower())

    def test_paying_a_failed_order_again_works_while_the_code_is_free(self):
        self.promo('RETRY2', max_uses=1)
        b = self.browser()
        oid = self.placed(b, 'RETRY2')
        self.fail_payment(oid)
        r = b.post(f'/app/orders/{oid}/pay', data={'payer_phone': '0788123456'})
        self.assertEqual(r.status_code, 303, r.text)

    def test_cancelling_gives_the_use_back(self):
        self.promo('CANCEL', max_uses=1)
        b = self.browser()
        oid = self.placed(b, 'CANCEL')
        self.assertEqual(b.post(f'/app/orders/{oid}/cancel').status_code, 303)
        self.placed(self.browser(), 'CANCEL')

    def test_a_first_order_code_is_refused_after_a_paid_order(self):
        self.promo('FIRST1', first_order_only=True)
        b = self.browser()
        self.assertNotIn('only for your first order', b.get('/app/checkout').text)
        self.fill(b)
        self.assertIn('Promo FIRST1', b.get('/app/checkout?promo=FIRST1').text)
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        self.fill(b)
        self.assertIn('only for your first order', b.get('/app/checkout?promo=FIRST1').text)

    def test_the_same_request_sent_twice_makes_one_order_with_one_use(self):
        self.promo('DOUBLE', max_uses=1)
        b = self.browser()
        self.fill(b)
        page = b.get('/app/checkout?promo=DOUBLE').text
        key = re.search(r'name="key" value="([^"]+)"', page).group(1)
        data = {'key': key, 'tip': '0', 'landmark': 'Blue gate near the pharmacy', 'payer_phone': '0788123456',
                'promo': 'DOUBLE'}
        first = b.post('/app/checkout', data=data)
        self.fill(b)
        second = b.post('/app/checkout', data=data)
        self.assertEqual(first.headers['location'], second.headers['location'])
        self.assertEqual(self.one("SELECT COUNT(*) FROM orders WHERE promo_code_id = 'p-double'")[0], 1)

    # --- the API ---------------------------------------------------------------------------------------------
    def test_the_api_quotes_and_places_with_a_code(self):
        self.promo('APIONE')
        token = self.api_token(self.phone())
        body = {'restaurant_id': 'r1', 'items': [{'item_id': 'm1', 'quantity': 1}, {'item_id': 'm3', 'quantity': 1}],
                'lat': -1.9351, 'lng': 30.0619, 'tip_rwf': 0}
        q = self.api(token, 'POST', '/quotes', json={**body, 'promo_code': 'apione'})
        self.assertEqual(q.status_code, 200, q.text)
        self.assertEqual((q.json()['discount_rwf'], q.json()['promo_code']), (2000, 'APIONE'))
        self.assertEqual(q.json()['total_rwf'], FOOD + q.json()['delivery_fee_rwf'] - 2000)
        bad = self.api(token, 'POST', '/quotes', json={**body, 'promo_code': 'NOPE99'})
        self.assertEqual(bad.status_code, 422)
        self.assertIn('promo code', bad.json()['detail'])
        o = client(self.app).post('/orders', headers={'Authorization': f'Bearer {token}', 'Idempotency-Key': 'api-promo-1'},
                                  json={**body, 'promo_code': 'APIONE', 'address': 'Kimihurura, blue gate',
                                        'payer_phone': '0788123456'})
        self.assertEqual(o.status_code, 201, o.text)
        self.assertEqual(o.json()['order']['discount_rwf'], 2000)


@unittest.skipUnless(READY, SKIP)
class AdminPromoTests(PageHarness, unittest.TestCase):
    def admin(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        return b

    def form(self, **change):
        base = {'code': 'WELCOME', 'kind': 'amount', 'amount': '1500', 'percent': '', 'max_discount': '',
                'min_food': '3000', 'starts': '2026-12-01', 'ends': '2026-12-31', 'max_uses': '50', 'first_order': 'on'}
        base.update(change)
        return base

    def test_the_admin_sidebar_has_promo_codes(self):
        self.assertIn('href="/app/admin/promos"', self.admin().get('/app/admin/operations').text)

    def test_an_admin_creates_a_code_and_sees_it_listed_with_its_uses(self):
        b = self.admin()
        r = b.post('/app/admin/promos', data=self.form())
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/admin/promos'))
        row = self.one("SELECT kind, amount_rwf, min_food_rwf, max_uses, first_order_only, active, created_by "
                       "FROM promo_codes WHERE code = 'WELCOME'")
        self.assertEqual(tuple(row), ('amount', 1500, 3000, 50, True, True, 'admin-1'))
        page = b.get('/app/admin/promos').text
        self.assertIn('WELCOME', page)
        self.assertIn('1,500 RWF off', page)
        self.assertIn('0 of 50', page)
        self.assertIn('First order only', page)

    def test_a_bad_code_keeps_what_was_typed_and_says_why(self):
        b = self.admin()
        r = b.post('/app/admin/promos', data=self.form(code='OK', min_food='7777'))
        self.assertEqual(r.status_code, 400)
        self.assertIn('class="error"', r.text)
        self.assertIn('7777', r.text)

    def test_the_same_code_cannot_be_made_twice(self):
        b = self.admin()
        b.post('/app/admin/promos', data=self.form(code='TWINS1'))
        r = b.post('/app/admin/promos', data=self.form(code='twins1'))
        self.assertEqual(r.status_code, 409)
        self.assertIn('already exists', r.text)

    def test_an_admin_switches_a_code_off_and_on(self):
        b = self.admin()
        b.post('/app/admin/promos', data=self.form(code='SWITCH'))
        pid = self.one("SELECT id FROM promo_codes WHERE code = 'SWITCH'")[0]
        self.assertEqual(b.post(f'/app/admin/promos/{pid}/off').status_code, 303)
        self.assertFalse(self.one('SELECT active FROM promo_codes WHERE id = :i', i=pid)[0])
        self.assertIn('Switched off', b.get('/app/admin/promos').text)
        b.post(f'/app/admin/promos/{pid}/on')
        self.assertTrue(self.one('SELECT active FROM promo_codes WHERE id = :i', i=pid)[0])
        self.assertEqual(b.post('/app/admin/promos/nope/off').status_code, 404)

    def test_only_admins_reach_the_page(self):
        b = self.browser()
        self.assertEqual(b.get('/app/admin/promos').status_code, 403)
        self.assertEqual(b.post('/app/admin/promos', data=self.form(code='SNEAKY')).status_code, 403)
        self.assertEqual(self.one("SELECT COUNT(*) FROM promo_codes WHERE code = 'SNEAKY'")[0], 0)


if __name__ == '__main__':
    unittest.main()
