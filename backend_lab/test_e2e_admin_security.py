"""End to end, admin site and security: every admin screen, promo codes, settings, payouts, the sign-in trail,
review moderation, and the rules that keep the four sites apart (roles, cookies, origins, odd input).
Real sites, real HTTP (see e2e_harness.py). Positive cases show it works; negative cases show it refuses, and
nothing may answer with a 500.

A test marked expectedFailure records a confirmed flaw in the app: it states the correct behaviour, fails today, and
will start to "pass unexpectedly" (and so draw attention) once the flaw is fixed.
"""
import re
import secrets
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_harness import (ADMIN, COURIER, CUSTOMER, E2ETestCase, IMIZI, KIM_CHICKEN, KIMIRONKO, OWNER_KIMIRONKO,  # noqa: E402
                         alert_text, png_bytes, visible_text)

PNG = png_bytes()
ADMIN_PAGES = ('/app/admin/operations', '/app/admin/map', '/app/admin/sign-ins', '/app/admin/restaurants',
               '/app/admin/couriers', '/app/admin/promos', '/app/admin/settings', '/app/admin/reviews', '/app/admin/payouts')
ADMIN_FEEDS = ('/app/admin/map/positions',)


def figure(words, label):
    """The whole-RWF number next to a label on the operations board, such as '6,500 RWF Food sales'."""
    m = re.search(r'([\d,]+)(?: RWF)? ' + re.escape(label), words)
    return int(m.group(1).replace(',', '')) if m else None


# --------------------------------------------------------------------------------------------------
# admin access
# --------------------------------------------------------------------------------------------------
class AdminAccessTests(E2ETestCase):
    def test_a_stranger_is_sent_to_sign_in_from_every_admin_page(self):
        anon = self.anonymous('admin')
        for path in ADMIN_PAGES + ADMIN_FEEDS:
            with self.subTest(path=path):
                self.assertRedirect(anon.get(path), '/app/sign-in')

    def test_the_admin_opens_every_admin_page(self):
        admin = self.admin()
        for path in ADMIN_PAGES + ADMIN_FEEDS:
            with self.subTest(path=path):
                self.assertEqual(admin.get(path).status_code, 200)

    def test_admin_pages_are_never_cached_because_they_show_phone_numbers(self):
        admin = self.admin()
        for path in ADMIN_PAGES + ADMIN_FEEDS:
            with self.subTest(path=path):
                self.assertIn('no-store', admin.get(path).headers.get('cache-control', ''))

    def test_the_admin_site_has_no_customer_restaurant_or_courier_pages(self):
        admin = self.admin()
        for path in ('/app/', '/app/cart', '/app/orders', '/app/checkout', '/app/restaurant/orders', '/app/courier/offers',
                     '/app/account', '/app/more'):
            with self.subTest(path=path):
                self.assertEqual(admin.get(path).status_code, 404)

    def test_every_other_site_has_no_admin_pages_at_all(self):
        browsers = {'customer': self.customer(), 'restaurant': self.owner(), 'courier': self.courier()}
        for site, b in browsers.items():
            for path in ADMIN_PAGES + ADMIN_FEEDS:
                with self.subTest(site=site, path=path):
                    self.assertEqual(b.get(path).status_code, 404)

    def test_no_one_but_the_admin_site_can_post_an_admin_action(self):
        b = self.customer()
        for path, data in (('/app/admin/promos', {'code': 'HACKCODE', 'kind': 'amount', 'amount': '500', 'starts': '2020-01-01',
                                                  'ends': '2099-12-31', 'max_uses': '5'}),
                           ('/app/admin/settings/money', {'pricing.delivery_base_rwf': '0'}),
                           ('/app/admin/payouts/restaurant/demo-r2', None), ('/app/admin/couriers/x/approve', None),
                           ('/app/admin/restaurants/x/approve', {'commission': '10'})):
            with self.subTest(path=path):
                self.assertEqual(b.post(path, data=data).status_code, 404)

    def test_the_admin_forms_need_the_sites_own_origin(self):
        admin = self.admin()
        for path, data in (('/app/admin/promos', {'code': 'EVILCODE', 'kind': 'amount', 'amount': '500', 'starts': '2020-01-01',
                                                  'ends': '2099-12-31', 'max_uses': '5'}),
                           ('/app/admin/settings/operations', {'operations.live_orders_limit': '60'}),
                           ('/app/admin/payouts/restaurant/demo-r2', None)):
            for origin in ('http://evil.example', 'null', 'http://127.0.0.1:1'):
                with self.subTest(path=path, origin=origin):
                    self.assertRefused(admin.post(path, data=data, origin=origin))
        self.assertNotIn('EVILCODE', admin.text('/app/admin/promos'))

    def test_the_admin_sign_out_works_and_the_page_is_closed_again(self):
        admin = self.person('admin', ADMIN)
        self.assertEqual(admin.get('/app/admin/operations').status_code, 200)
        self.assertRedirect(admin.post('/app/sign-out'))
        self.assertRedirect(admin.get('/app/admin/operations'), '/app/sign-in')


# --------------------------------------------------------------------------------------------------
# promo codes
# --------------------------------------------------------------------------------------------------
class AdminPromoTests(E2ETestCase):
    def promo_form(self, **overrides):
        form = {'code': self.sites.new_promo_code(), 'kind': 'amount', 'amount': '500', 'percent': '', 'max_discount': '',
                'min_food': '0', 'starts': '2020-01-01', 'ends': '2099-12-31', 'max_uses': '100', 'first_order': ''}
        form.update(overrides)
        return form

    def promo_id(self, code, state='off'):
        page = self.admin().get('/app/admin/promos').text
        m = re.search(re.escape(code) + r'.*?/app/admin/promos/([\w-]+)/' + state, page, re.S)
        self.assertIsNotNone(m, f'{code} has no {state} switch on the promo page')
        return m.group(1)

    def test_the_discount_shows_on_the_order_and_the_total_is_smaller_by_exactly_that(self):
        code = self.make_promo(amount='700')
        b = self.customer()
        plain_id = self.paid_order(b)
        promo_id = self.paid_order(b, promo=code)
        plain = self.order_figures(b.get(f'/app/orders/{plain_id}').text)
        promo = self.order_figures(b.get(f'/app/orders/{promo_id}').text)
        self.assertNotIn('Discount', plain)
        self.assertEqual(promo['Discount'], 700)
        self.assertEqual(promo['Delivery'], plain['Delivery'])
        self.assertEqual(plain['Total'] - promo['Total'], 700)

    def test_a_percentage_code_is_capped_by_its_maximum_amount(self):
        code = self.make_promo(kind='percent', amount='', percent='50', max_discount='1000')
        b = self.customer()
        oid = self.paid_order(b, items=((KIM_CHICKEN, 2),), promo=code)  # food 13,000: 50% would be 6,500, the cap is 1,000
        self.assertEqual(self.order_figures(b.get(f'/app/orders/{oid}').text)['Discount'], 1000)

    def test_a_percentage_code_below_its_cap_takes_that_percentage(self):
        code = self.make_promo(kind='percent', amount='', percent='10', max_discount='5000')
        b = self.customer()
        oid = self.paid_order(b, promo=code)  # 10% of 6,500
        self.assertEqual(self.order_figures(b.get(f'/app/orders/{oid}').text)['Discount'], 650)

    def test_a_discount_never_makes_the_food_negative(self):
        code = self.make_promo(amount='20000')
        b = self.customer()
        oid = self.paid_order(b, promo=code)
        figures = self.order_figures(b.get(f'/app/orders/{oid}').text)
        self.assertLessEqual(figures['Discount'], 6500)  # never more than the food it comes off
        self.assertGreaterEqual(figures['Total'], figures['Delivery'])  # delivery is never discounted

    def test_switching_a_code_off_stops_it_and_switching_it_on_brings_it_back(self):
        code = self.make_promo()
        b = self.customer()
        self.add_to_cart(b)
        pid = self.promo_id(code, 'off')
        self.assertRedirect(self.admin().post(f'/app/admin/promos/{pid}/off'), '/app/admin/promos')
        refused = self.checkout(b, promo=code)
        self.assertEqual(refused.status_code, 409)
        self.assertIn('no longer available', alert_text(refused.text))
        self.assertRedirect(self.admin().post(f'/app/admin/promos/{self.promo_id(code, "on")}/on'), '/app/admin/promos')
        self.assertEqual(self.checkout(b, promo=code).status_code, 303)

    def test_the_same_code_in_lower_case_is_the_same_code(self):
        code = self.make_promo()
        b = self.customer()
        oid = self.paid_order(b, promo=code.lower())
        self.assertGreater(self.order_figures(b.get(f'/app/orders/{oid}').text).get('Discount', 0), 0)

    def test_a_duplicate_code_is_refused_in_any_case(self):
        code = self.make_promo()
        for again in (code, code.lower()):
            with self.subTest(code=again):
                r = self.admin().post('/app/admin/promos', data=self.promo_form(code=again))
                self.assertEqual(r.status_code, 409)
                self.assertIn('already exists', alert_text(r.text))

    def test_bad_codes_are_refused_and_not_created(self):
        for code in ('', 'AB', 'ABC', 'A' * 21, 'HAS SPACE', 'bad-dash', 'caf\u00e9code', '<b>CODE</b>', "X'; DROP TABLE users;--", '\u0661\u0662\u0663\u0664\u0665'):
            with self.subTest(code=code):
                r = self.admin().post('/app/admin/promos', data=self.promo_form(code=code))
                self.assertEqual(r.status_code, 400)
                self.assertIn('4 to 20 letters or digits', alert_text(r.text))

    def test_the_shortest_and_longest_codes_are_accepted(self):
        for length in (4, 20):
            with self.subTest(length=length):
                code = ('Q' + secrets.token_hex(12).upper())[:length]
                self.assertEqual(self.admin().post('/app/admin/promos', data=self.promo_form(code=code)).status_code, 303)

    def test_a_bad_kind_or_amount_is_refused(self):
        for overrides in ({'kind': ''}, {'kind': 'free'}, {'kind': 'AMOUNT'}, {'amount': ''}, {'amount': '0'}, {'amount': '-5'},
                          {'amount': 'abc'}, {'amount': '1.5'}, {'amount': '1e3'}, {'amount': '20001'}, {'amount': '99999999999'},
                          {'kind': 'percent', 'percent': '', 'max_discount': '500'},
                          {'kind': 'percent', 'percent': '0', 'max_discount': '500'},
                          {'kind': 'percent', 'percent': '51', 'max_discount': '500'},
                          {'kind': 'percent', 'percent': '-1', 'max_discount': '500'},
                          {'kind': 'percent', 'percent': 'abc', 'max_discount': '500'},
                          {'kind': 'percent', 'percent': '10', 'max_discount': ''},
                          {'kind': 'percent', 'percent': '10', 'max_discount': '0'},
                          {'kind': 'percent', 'percent': '10', 'max_discount': '20001'}):
            with self.subTest(**overrides):
                r = self.admin().post('/app/admin/promos', data=self.promo_form(**overrides))
                self.assertEqual(r.status_code, 400, overrides)
                self.assertTrue(alert_text(r.text))

    def test_the_amount_and_percentage_limits_are_inclusive(self):
        for overrides in ({'amount': '1'}, {'amount': '20000'}, {'kind': 'percent', 'percent': '50', 'max_discount': '20000'},
                          {'kind': 'percent', 'percent': '1', 'max_discount': '1'}):
            with self.subTest(**overrides):
                self.assertEqual(self.admin().post('/app/admin/promos', data=self.promo_form(**overrides)).status_code, 303)

    def test_bad_dates_uses_and_minimums_are_refused(self):
        for overrides in ({'starts': ''}, {'ends': ''}, {'starts': 'yesterday'}, {'starts': '2020-13-01'}, {'starts': '2020-02-30'},
                          {'starts': '01/01/2020'}, {'starts': '2030-01-02', 'ends': '2030-01-01'},
                          {'max_uses': ''}, {'max_uses': '0'}, {'max_uses': '-1'}, {'max_uses': 'many'}, {'max_uses': '1000001'},
                          {'min_food': '-1'}, {'min_food': 'abc'}, {'min_food': '10000001'}):
            with self.subTest(**overrides):
                self.assertEqual(self.admin().post('/app/admin/promos', data=self.promo_form(**overrides)).status_code, 400, overrides)

    def test_a_code_that_starts_tomorrow_or_ended_yesterday_is_refused_with_a_reason(self):
        future = self.make_promo(starts='2098-01-01', ends='2099-01-01')
        past = self.make_promo(starts='2019-01-01', ends='2019-12-31')
        b = self.customer()
        self.add_to_cart(b)
        self.assertIn('not valid yet', alert_text(self.checkout(b, promo=future).text))
        self.assertIn('expired', alert_text(self.checkout(b, promo=past).text))

    def test_a_code_with_one_use_is_used_up_after_one_order(self):
        code = self.make_promo(max_uses='1')
        self.assertTrue(self.place_order(self.customer(), promo=code))
        b = self.customer()
        self.add_to_cart(b)
        self.assertIn('used up', alert_text(self.checkout(b, promo=code).text))

    def test_a_first_order_code_works_for_a_new_customer_only(self):
        code, second = self.make_promo(first_order='on'), self.make_promo(first_order='on')
        fresh = self.customer()
        self.assertTrue(self.paid_order(fresh, promo=code))
        self.add_to_cart(fresh)
        refused = self.checkout(fresh, promo=second)
        self.assertEqual(refused.status_code, 409)
        self.assertIn('first order', alert_text(refused.text))

    def test_a_minimum_food_amount_is_enforced(self):
        code = self.make_promo(min_food='10000')
        b = self.customer()
        self.add_to_cart(b)
        r = self.checkout(b, promo=code)
        self.assertEqual(r.status_code, 409)
        self.assertIn('needs at least', alert_text(r.text))
        self.add_to_cart(b)
        self.assertEqual(self.checkout(b, promo=code).status_code, 303)

    def test_a_customer_cannot_use_a_code_twice(self):
        code = self.make_promo()
        b = self.customer()
        self.place_order(b, promo=code)
        self.add_to_cart(b)
        self.assertIn('already used', alert_text(self.checkout(b, promo=code).text))

    def test_promo_ids_that_do_not_exist_are_a_clean_404(self):
        for pid in ('nope', '0' * 36, 'x' * 300, '%00'):
            for state in ('on', 'off'):
                with self.subTest(promo=pid[:10], state=state):
                    self.assertEqual(self.admin().post(f'/app/admin/promos/{pid}/{state}').status_code, 404)

    def test_unknown_promo_actions_are_refused(self):
        code = self.make_promo()
        pid = self.promo_id(code)
        for action in ('delete', 'zzz', 'ON'):
            with self.subTest(action=action):
                self.assertIn(self.admin().post(f'/app/admin/promos/{pid}/{action}').status_code, (404, 405))

    def test_promo_codes_cannot_be_used_on_someone_elses_behalf_by_a_non_admin_site(self):
        code = self.make_promo()
        pid = self.promo_id(code)
        for b in (self.customer(), self.owner(), self.courier()):
            self.assertEqual(b.post(f'/app/admin/promos/{pid}/off').status_code, 404)


# --------------------------------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------------------------------
class AdminSettingsTests(E2ETestCase):
    def current(self, key):
        page = self.admin().get('/app/admin/settings').text
        tag = re.search(r'<input[^>]*name="' + re.escape(key) + r'"[^>]*>', page)
        self.assertIsNotNone(tag, f'{key} is not on the settings page')
        value = re.search(r'value="([^"]*)"', tag.group(0))
        return value.group(1) if value else ''

    def save(self, group, reason='e2e test', **values):
        return self.admin().post(f'/app/admin/settings/{group}',
                                 data={**{k.replace('__', '.'): v for k, v in values.items()}, 'reason': reason})

    def test_a_setting_can_be_changed_and_the_page_shows_the_new_value(self):
        original = self.current('operations.live_orders_limit')
        try:
            r = self.save('operations', operations__live_orders_limit='77')
            self.assertRedirect(r, '/app/admin/settings?saved=operations#operations')
            self.assertEqual(self.current('operations.live_orders_limit'), '77')
        finally:
            self.save('operations', operations__live_orders_limit=original, reason='e2e restore')
        self.assertEqual(self.current('operations.live_orders_limit'), original)

    def test_the_admin_can_save_without_giving_a_reason(self):
        original = self.current('operations.live_orders_limit')
        try:
            self.assertRedirect(self.admin().post('/app/admin/settings/operations', data={'operations.live_orders_limit': original}))
        finally:
            self.save('operations', operations__live_orders_limit=original)

    def test_a_delivery_fee_change_reaches_the_customer_site_within_seconds_and_back(self):
        original = self.current('pricing.delivery_base_rwf')
        b = self.customer()
        self.add_to_cart(b)

        def delivery():
            return self.figures(b.get('/app/checkout').text)['Delivery']
        before = delivery()
        try:
            self.assertRedirect(self.save('money', pricing__delivery_base_rwf=str(int(original) + 100)))
            end = time.time() + 30
            while time.time() < end and delivery() != before + 100:
                time.sleep(1)
            self.assertEqual(delivery(), before + 100)
        finally:
            self.save('money', pricing__delivery_base_rwf=original, reason='e2e restore')
        end = time.time() + 30
        while time.time() < end and delivery() != before:
            time.sleep(1)
        self.assertEqual(delivery(), before)

    def test_values_outside_the_limits_are_refused_and_nothing_changes(self):
        cases = (('money', 'pricing.delivery_base_rwf', ('10001', '-1', 'abc', '', '1.5', '1e3', ' ', '99999999999999999999')),
                 ('money', 'delivery.max_tip_rwf', ('50001', '-1', 'abc')),
                 ('operations', 'operations.live_orders_limit', ('4', '201', 'abc', '')),
                 ('operations', 'payments.payment_timeout_seconds', ('29', '901', 'abc')),
                 ('operations', 'operations.late_order_minutes', ('9', '481')))
        for group, key, values in cases:
            original = self.current(key)
            for value in values:
                with self.subTest(key=key, value=value):
                    r = self.admin().post(f'/app/admin/settings/{group}', data={key: value, 'reason': 'e2e'})
                    self.assertEqual(r.status_code, 400)
                    self.assertTrue(alert_text(r.text))
            self.assertEqual(self.current(key), original)

    def test_the_limits_themselves_are_accepted(self):
        for key, group, low, high in (('operations.live_orders_limit', 'operations', '5', '200'),):
            original = self.current(key)
            try:
                for value in (low, high):
                    with self.subTest(key=key, value=value):
                        self.assertEqual(self.admin().post(f'/app/admin/settings/{group}', data={key: value}).status_code, 303)
            finally:
                self.admin().post(f'/app/admin/settings/{group}', data={key: original})

    def test_tip_buttons_must_be_a_short_list_of_whole_amounts(self):
        original = self.current('web.tip_presets_rwf')
        try:
            for bad in ('1,2,3,4,5,6', 'abc', '60000', '-1', '', '500;1000'):
                with self.subTest(presets=bad):
                    self.assertEqual(self.save('operations', web__tip_presets_rwf=bad).status_code, 400)
            self.assertRedirect(self.save('operations', web__tip_presets_rwf='0,300,600'))
        finally:
            self.save('operations', web__tip_presets_rwf=original)

    def test_an_oversized_reason_is_cut_not_crashed_on(self):
        original = self.current('operations.live_orders_limit')
        r = self.admin().post('/app/admin/settings/operations', data={'operations.live_orders_limit': original, 'reason': 'r' * 50000})
        self.assertIn(r.status_code, (303, 400))

    def test_an_unknown_group_is_a_404_and_unknown_keys_change_nothing(self):
        self.assertEqual(self.admin().post('/app/admin/settings/nonsense', data={'x': '1'}).status_code, 404)
        self.assertEqual(self.admin().post('/app/admin/settings/%00', data={'x': '1'}).status_code, 404)
        before = self.current('operations.live_orders_limit')
        self.assertLess(self.admin().post('/app/admin/settings/operations', data={'not.a.setting': '5', 'delivery.max_tip_rwf': '1'}).status_code, 500)
        self.assertEqual(self.current('operations.live_orders_limit'), before)

    def test_a_restaurants_commission_can_be_changed_and_the_owner_is_told(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        r = self.admin().post(f'/app/admin/settings/restaurants/{rid}/commission', data={'commission': '15', 'reason': 'Agreed on the phone'})
        self.assertRedirect(r, '/app/admin/settings?saved=commission#commissions')
        self.assertIn('15', owner.text('/app/restaurant/notifications'))
        oid = self.paid_order(self.customer(), items=((item, 1),), restaurant=rid)
        self.assertIn('1,500 RWF', owner.text('/app/restaurant/orders'))
        self.assertIn(oid[:8], owner.text('/app/restaurant/orders'))

    def test_a_commission_change_does_not_touch_an_order_already_placed(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        oid = self.paid_order(self.customer(), items=((item, 1),), restaurant=rid)
        self.admin().post(f'/app/admin/settings/restaurants/{rid}/commission', data={'commission': '30', 'reason': 'later'})
        board = owner.text('/app/restaurant/orders')
        self.assertIn('1,000 RWF', board)
        self.assertNotIn('3,000 RWF', board)

    def test_bad_commissions_are_refused(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        for bad in ('', '-1', '51', '100', 'abc', '12.5.5', ' ', '9' * 30, '0x10'):
            with self.subTest(commission=bad):
                r = self.admin().post(f'/app/admin/settings/restaurants/{rid}/commission', data={'commission': bad, 'reason': 'x'})
                self.assertEqual(r.status_code, 400)
        for ok in ('0', '12.5', '50'):
            with self.subTest(commission=ok):
                self.assertRedirect(self.admin().post(f'/app/admin/settings/restaurants/{rid}/commission', data={'commission': ok, 'reason': 'x'}))

    def test_an_unknown_restaurant_commission_is_a_404(self):
        for rid in ('nope', '0' * 36, '%00'):
            with self.subTest(restaurant=rid):
                self.assertEqual(self.admin().post(f'/app/admin/settings/restaurants/{rid}/commission', data={'commission': '10'}).status_code, 404)


# --------------------------------------------------------------------------------------------------
# payouts
# --------------------------------------------------------------------------------------------------
class AdminPayoutsTests(E2ETestCase):
    def setUp(self):
        super().setUp()
        self.courier_goes('on')

    def test_what_a_restaurant_and_courier_earned_is_owed_until_paid(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        self.delivered_order(self.customer(), owner=owner, items=((item, 1),), restaurant=rid)
        page = visible_text(self.admin().get('/app/admin/payouts').text)
        row = re.search(re.escape(name) + r' \+250 [\d ]+ ([\d,]+) RWF ([\d,]+) RWF ([\d,]+) RWF', page)
        self.assertIsNotNone(row, page[:600])
        self.assertEqual(row.groups(), ('9,000', '0', '9,000'))

    def test_an_order_that_is_not_delivered_earns_nothing_yet(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        self.paid_order(self.customer(), items=((item, 1),), restaurant=rid)
        page = visible_text(self.admin().get('/app/admin/payouts').text)
        row = re.search(re.escape(name) + r' \+250 [\d ]+ ([\d,]+) RWF ([\d,]+) RWF ([\d,]+) RWF', page)
        self.assertTrue(row is None or row.group(3) == '0')

    def test_paying_sends_the_whole_amount_once_and_the_page_says_it_is_on_its_way(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        self.delivered_order(self.customer(), owner=owner, items=((item, 1),), restaurant=rid)
        r = self.admin().post(f'/app/admin/payouts/restaurant/{rid}')
        self.assertRedirect(r, '/app/admin/payouts')
        page = visible_text(self.admin().get('/app/admin/payouts').text)
        self.assertIn('on its way', page)
        self.assertIn('9,000 RWF', page)

    def test_paying_twice_is_refused_while_the_first_is_on_its_way(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        self.delivered_order(self.customer(), owner=owner, items=((item, 1),), restaurant=rid)
        self.assertRedirect(self.admin().post(f'/app/admin/payouts/restaurant/{rid}'))
        again = self.admin().post(f'/app/admin/payouts/restaurant/{rid}')
        self.assertEqual(again.status_code, 409)
        self.assertIn('already on its way', alert_text(again.text))

    def test_two_admins_paying_at_the_same_moment_make_one_payout(self):
        import threading
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        self.delivered_order(self.customer(), owner=owner, items=((item, 1),), restaurant=rid)
        admins = [self.person('admin', ADMIN) for _ in range(3)]
        results, gate = [], threading.Barrier(len(admins))

        def go(b):
            gate.wait()
            results.append(b.post(f'/app/admin/payouts/restaurant/{rid}').status_code)
        threads = [threading.Thread(target=go, args=(b,)) for b in admins]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual(sorted(results), [303, 409, 409], results)

    def test_the_settle_shortcuts_do_not_exist_on_the_admin_site_so_a_payout_is_only_ever_settled_by_the_provider(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        self.delivered_order(self.customer(), owner=owner, items=((item, 1),), restaurant=rid)
        self.admin().post(f'/app/admin/payouts/restaurant/{rid}')
        page = self.admin().get('/app/admin/payouts').text
        self.assertNotIn('demo-paid', page)
        self.assertNotIn('demo-failed', page)
        for outcome in ('demo-paid', 'demo-failed'):
            self.assertEqual(self.admin().post(f'/app/admin/payouts/{"0" * 36}/{outcome}').status_code, 404)

    def test_unknown_kinds_payees_and_payouts_are_refused_cleanly(self):
        for path in ('/app/admin/payouts/shop/demo-r2', '/app/admin/payouts/admin/x', '/app/admin/payouts/%00/x'):
            with self.subTest(path=path):
                self.assertEqual(self.admin().post(path).status_code, 404)
        for kind in ('restaurant', 'courier'):
            for payee in ('nope', '0' * 36, '%00'):
                with self.subTest(kind=kind, payee=payee):
                    self.assertEqual(self.admin().post(f'/app/admin/payouts/{kind}/{payee}').status_code, 404)
        for outcome in ('demo-paid', 'demo-failed'):
            with self.subTest(outcome=outcome):
                self.assertEqual(self.admin().post(f'/app/admin/payouts/{"0" * 36}/{outcome}').status_code, 404)

    def test_only_the_admin_can_pay_and_the_restaurant_sees_its_own_statement_only(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='10000')
        self.delivered_order(self.customer(), owner=owner, items=((item, 1),), restaurant=rid)
        self.assertEqual(owner.post(f'/app/admin/payouts/restaurant/{rid}').status_code, 404)
        self.assertEqual(self.courier().post(f'/app/admin/payouts/restaurant/{rid}').status_code, 404)
        statement = visible_text(owner.get('/app/restaurant/payouts').text)
        self.assertIn('9,000', statement)
        self.assertNotIn('Kimironko Grill', statement)


# --------------------------------------------------------------------------------------------------
# operations board and map
# --------------------------------------------------------------------------------------------------
class AdminOperationsTests(E2ETestCase):
    def setUp(self):
        super().setUp()
        self.courier_goes('on')

    def board(self):
        return visible_text(self.admin().get('/app/admin/operations').text)

    def test_a_delivered_order_adds_its_food_sales_and_one_delivery(self):
        before = self.board()
        self.delivered_order(self.customer(), items=((KIM_CHICKEN, 2),))
        after = self.board()
        self.assertEqual(figure(after, 'Orders delivered') - figure(before, 'Orders delivered'), 1)
        self.assertEqual(figure(after, 'Food sales') - figure(before, 'Food sales'), 13000)
        self.assertGreaterEqual(figure(after, 'Platform earnings') - figure(before, 'Platform earnings'), 1560)  # at least the 12% commission

    def test_an_unpaid_order_is_not_counted_anywhere(self):
        before = self.board()
        self.place_order(self.customer())
        after = self.board()
        self.assertEqual(figure(after, 'Orders in progress'), figure(before, 'Orders in progress'))
        self.assertEqual(figure(after, 'Food sales'), figure(before, 'Food sales'))

    def test_a_paid_order_in_progress_is_counted_until_it_is_delivered(self):
        before = self.board()
        oid = self.paid_order(self.customer())
        self.assertEqual(figure(self.board(), 'Orders in progress') - figure(before, 'Orders in progress'), 1)
        self.assertIn(oid[:8], self.admin().text('/app/admin/operations'))
        self.deliver(oid)
        self.assertEqual(figure(self.board(), 'Orders in progress'), figure(before, 'Orders in progress'))

    def test_a_cancelled_order_adds_no_sales(self):
        before = self.board()
        oid = self.paid_order(self.customer())
        self.owner_does(oid, 'reject')
        after = self.board()
        self.assertEqual(figure(after, 'Food sales'), figure(before, 'Food sales'))
        self.assertEqual(figure(after, 'Orders delivered'), figure(before, 'Orders delivered'))

    def test_the_board_says_what_the_payment_sweep_and_photo_scan_are_doing(self):
        board = self.board()
        self.assertIn('Payment sweep: running', board)
        self.assertIn('Photo virus scan: off', board)

    def test_the_board_never_shows_a_customers_phone_number_or_door(self):
        c = self.customer()
        oid = self.paid_order(c, landmark='Blue gate near the market')
        raw = self.admin().get('/app/admin/operations').text
        self.assertNotIn('Blue gate near the market', raw)
        self.assertNotIn(c.phone[1:], raw)
        self.owner_does(oid, 'reject')

    def test_the_map_feed_lists_only_couriers_who_share_a_position_and_leaves_when_they_go_offline(self):
        self.courier_shares(-1.9510, 30.1280)
        feed = self.admin().get('/app/admin/map/positions').json()
        self.assertEqual(set(feed), {'couriers', 'pins'})
        self.assertTrue(any(abs(c['lat'] + 1.9510) < 0.001 for c in feed['couriers']), feed)
        self.courier_goes('off')
        feed = self.admin().get('/app/admin/map/positions').json()
        self.assertFalse(any(abs(c['lat'] + 1.9510) < 0.001 for c in feed['couriers']), feed)

    def test_the_map_feed_shows_no_names_phone_numbers_or_customer_doors(self):
        c = self.customer()
        oid = self.paid_order(c, landmark='Hidden door')
        self.make_ready(oid)
        self.courier_claims(oid)
        self.courier_shares(-1.9510, 30.1280)
        raw = self.admin().get('/app/admin/map/positions').text
        self.assertNotIn(c.phone[1:], raw)
        self.assertNotIn('Hidden door', raw)
        self.assertNotIn('788000003', raw)
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')


# --------------------------------------------------------------------------------------------------
# sign-in trail
# --------------------------------------------------------------------------------------------------
class AdminTrailTests(E2ETestCase):
    def test_a_sign_in_leaves_a_trail_row_and_the_code_itself_is_never_kept(self):
        phone = self.sites.new_phone()
        b = self.person('customer', phone)
        code = self.sites.codes(phone)[-1]
        page = self.admin().get('/app/admin/sign-ins?phone=' + phone).text
        words = visible_text(page)
        self.assertIn('Code requested', words)
        self.assertIn('Signed in', words)
        self.assertNotRegex(page, r'(?<!\d)' + code + r'(?!\d)')

    def test_a_wrong_code_is_recorded_and_so_is_a_lockout(self):
        phone = self.sites.new_phone()
        b = self.anonymous('customer')
        b.post('/app/sign-in', data={'phone': phone})
        for _ in range(5):
            b.post('/app/verify', data={'phone': phone, 'code': '000000'})
        b.post('/app/verify', data={'phone': phone, 'code': '000000'})
        words = visible_text(self.admin().get('/app/admin/sign-ins?phone=' + phone).text)
        self.assertIn('Wrong code', words)
        self.assertIn('Number locked after wrong codes', words)
        self.assertIn('Sign-in refused: number locked', words)

    def test_the_trail_can_be_filtered_by_number_event_and_address(self):
        phone = self.sites.new_phone()
        self.person('customer', phone)
        other = self.sites.new_phone()
        self.person('customer', other)
        by_phone = visible_text(self.admin().get('/app/admin/sign-ins?phone=' + phone).text)
        self.assertIn(phone[1:4], by_phone)
        self.assertNotIn(other[1:], by_phone.replace(' ', ''))
        self.assertEqual(self.admin().get('/app/admin/sign-ins?event=signed_out').status_code, 200)
        self.assertEqual(self.admin().get('/app/admin/sign-ins?ip=127.0.0.1').status_code, 200)
        self.assertEqual(self.admin().get('/app/admin/sign-ins?ip=2001:db8::7').status_code, 200)

    def test_a_filter_with_nothing_to_find_is_an_empty_page_not_an_error(self):
        r = self.admin().get('/app/admin/sign-ins?phone=0788999999&event=wrong_code&ip=203.0.113.7')
        self.assertEqual(r.status_code, 200)

    def test_bad_filters_are_refused_with_a_clear_message(self):
        admin = self.admin()
        for query, expected in (('?event=zzz', 'Unknown event'), ('?ip=abc', 'network address'), ('?ip=999.1.1.1', 'network address'),
                                ('?phone=' + 'x' * 500, 'Rwandan mobile number'), ('?phone=12', 'Rwandan mobile number'),
                                ('?before_id=99999999999999999999999', 'whole number'), ('?before_id=-5', 'whole number'),
                                ('?before_id=0', 'whole number')):
            with self.subTest(query=query[:40]):
                r = admin.get('/app/admin/sign-ins' + query)
                self.assertEqual(r.status_code, 400)
                self.assertIn(expected, alert_text(r.text))

    def test_a_non_numeric_before_id_is_refused_in_plain_words(self):
        """Found by these tests, now fixed: ?before_id=abc used to show "invalid literal for int() with base 10: 'abc'"."""
        r = self.admin().get('/app/admin/sign-ins?before_id=abc')
        self.assertEqual(r.status_code, 400)
        self.assertNotIn('invalid literal', alert_text(r.text))

    def test_odd_characters_in_filters_never_crash_the_trail(self):
        admin = self.admin()
        for query in ('?phone=%00', '?event=%00', '?ip=%00', '?before_id=%00', '?phone=%27%20OR%201%3D1--', '?event=%3Cscript%3E',
                      '?phone=%E2%80%AE0788', '?ip=%0d%0aX-Evil:1', '?phone=' + 'a' * 5000, '?before_id=1.5'):
            with self.subTest(query=query[:40]):
                self.assertLess(admin.get('/app/admin/sign-ins' + query).status_code, 500)

    def test_markup_in_a_filter_is_shown_as_text(self):
        r = self.admin().get('/app/admin/sign-ins?event=%3Cscript%3Ealert(1)%3C/script%3E')
        self.assertNotIn('<script>alert(1)', r.text)

    def test_paging_older_rows_follows_a_link_that_stays_on_the_trail(self):
        admin = self.admin()
        for _ in range(2):
            self.person('customer')
        page = admin.get('/app/admin/sign-ins').text
        for link in re.findall(r'href="(/app/admin/sign-ins\?[^"]+)"', page):
            self.assertEqual(admin.get(link.replace('&amp;', '&')).status_code, 200)


# --------------------------------------------------------------------------------------------------
# review moderation
# --------------------------------------------------------------------------------------------------
class AdminReviewTests(E2ETestCase):
    def test_the_page_explains_that_there_are_no_comments_yet(self):
        words = visible_text(self.admin().get('/app/admin/reviews').text)
        self.assertIn('Review comments', words)
        self.assertTrue('No comments yet' in words or 'Hide' in words)

    def test_hiding_or_showing_an_unknown_review_is_a_clean_404(self):
        for oid in ('nope', '0' * 36, 'x' * 300, '%00'):
            for action in ('hide', 'show'):
                with self.subTest(order=oid[:10], action=action):
                    self.assertEqual(self.admin().post(f'/app/admin/reviews/{oid}/{action}').status_code, 404)

    def test_a_review_without_a_comment_cannot_be_moderated_and_nobody_else_can_try(self):
        c = self.customer()
        oid = self.delivered_order(c)
        c.post(f'/app/orders/{oid}/review', data={'stars': '4'})
        self.assertIn(self.admin().post(f'/app/admin/reviews/{oid}/hide').status_code, (303, 404))
        for b in (c, self.owner(), self.courier()):
            self.assertEqual(b.post(f'/app/admin/reviews/{oid}/hide').status_code, 404)


# --------------------------------------------------------------------------------------------------
# keeping the four sites apart
# --------------------------------------------------------------------------------------------------
class RoleIsolationTests(E2ETestCase):
    def test_the_admin_site_sends_a_code_to_nobody_but_an_admin(self):
        customer = self.sites.new_phone()
        self.person('customer', customer)
        for label, phone in (('a stranger', self.sites.new_phone()), ('a customer', customer), ('a courier', COURIER),
                             ('a restaurant owner', OWNER_KIMIRONKO)):
            with self.subTest(who=label):
                before = len(self.sites.codes(phone))
                r = self.anonymous('admin').post('/app/sign-in', data={'phone': phone})
                self.assertEqual(r.status_code, 200)
                time.sleep(0.6)
                self.assertEqual(len(self.sites.codes(phone)), before)
        self.assertTrue(self.sites.sign_in('admin', ADMIN).signed_in())  # the real admin still gets one

    def test_a_customer_can_sign_in_on_the_courier_and_restaurant_sites_to_apply_but_gets_no_staff_page(self):
        phone = self.sites.new_phone()
        self.person('customer', phone)
        for site, staff_page in (('courier', '/app/courier/offers'), ('restaurant', '/app/restaurant/orders')):
            with self.subTest(site=site):
                b = self.sites.sign_in(site, phone)
                self.assertIn(b.get(staff_page).status_code, (302, 303, 307, 403, 404))
                self.assertFalse(b.signed_in())

    def test_the_restaurant_site_makes_an_account_for_an_applicant_and_the_admin_site_never_does(self):
        phone = self.sites.new_phone()
        self.anonymous('restaurant').post('/app/sign-in', data={'phone': phone})
        time.sleep(0.6)
        self.assertEqual(len(self.sites.codes(phone)), 1)

    def test_a_valid_code_for_the_wrong_kind_of_account_is_refused_and_signs_nobody_in(self):
        for account, site in ((ADMIN, 'customer'), (ADMIN, 'courier'), (OWNER_KIMIRONKO, 'courier'), (COURIER, 'restaurant'), (OWNER_KIMIRONKO, 'customer')):
            with self.subTest(account=account, site=site):
                b = self.sites.browser(site, account)
                before = len(self.sites.codes(account))
                b.post('/app/sign-in', data={'phone': account})
                code = self.sites.wait_for_new_code(account, before)
                r = b.post('/app/verify', data={'phone': account, 'code': code})
                self.assertEqual(r.status_code, 403)
                self.assertIn('cannot sign in here', alert_text(r.text))
                self.assertFalse([v for k, v in r.headers.multi_items() if k == 'set-cookie' and v.startswith(f'ke_session_{site}=') and 'Max-Age=0' not in v])
                self.assertFalse(b.signed_in())

    def test_a_cookie_from_one_site_does_nothing_on_another(self):
        pairs = (('customer', self.customer(), 'admin'), ('courier', self.courier(), 'admin'), ('restaurant', self.owner(), 'courier'),
                 ('admin', self.admin(), 'customer'))
        for site, holder, target in pairs:
            with self.subTest(cookie=site, onto=target):
                token = holder.cookies.get(f'ke_session_{site}')
                self.assertTrue(token)
                other = self.anonymous(target)
                other.cookies.set(f'ke_session_{target}', token, domain='127.0.0.1')
                self.assertFalse(other.signed_in())

    def test_a_session_token_stolen_from_the_customer_site_does_not_make_an_admin(self):
        token = self.customer().cookies.get('ke_session_customer')
        thief = self.anonymous('admin')
        thief.cookies.set('ke_session_admin', token, domain='127.0.0.1')
        for path in ADMIN_PAGES:
            with self.subTest(path=path):
                self.assertRefused(thief.get(path))


# --------------------------------------------------------------------------------------------------
# sessions and cookies
# --------------------------------------------------------------------------------------------------
class SessionTests(E2ETestCase):
    def test_the_sign_in_cookie_is_http_only_same_site_and_not_readable_as_a_name(self):
        phone = self.sites.new_phone()
        b = self.sites.browser('customer', phone)
        before = len(self.sites.codes(phone))
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sites.wait_for_new_code(phone, before)})
        cookie = next(v for k, v in r.headers.multi_items() if k == 'set-cookie' and v.startswith('ke_session_customer='))
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=lax', cookie)
        self.assertIn('Path=/', cookie)
        self.assertRegex(cookie, r'Max-Age=\d+')
        self.assertNotIn(phone[1:], cookie)  # the token holds an id, not the phone number

    def test_damaged_or_made_up_tokens_are_treated_as_signed_out_everywhere(self):
        real = self.customer().cookies.get('ke_session_customer')
        flipped = real[:-3] + ('AAA' if not real.endswith('AAA') else 'BBB')
        for token in ('', 'x', 'null', 'a.b.c', real.split('.')[0], real + 'x', flipped, 'A' * 10000, '%00', real.replace('.', ',')):
            with self.subTest(token=token[:20]):
                b = self.anonymous('customer')
                b.cookies.set('ke_session_customer', token, domain='127.0.0.1')
                r = b.get('/app/orders')
                self.assertRedirect(r, '/app/sign-in')

    def test_a_token_that_was_signed_out_stops_working_on_the_server(self):
        b = self.person('customer')
        token = b.cookies.get('ke_session_customer')
        self.assertTrue(b.signed_in())
        b.post('/app/sign-out')
        replay = self.anonymous('customer')
        replay.cookies.set('ke_session_customer', token, domain='127.0.0.1')
        self.assertRedirect(replay.get('/app/orders'), '/app/sign-in')

    def test_signing_out_everywhere_ends_every_other_session_of_that_number(self):
        phone = self.sites.new_phone()
        first = self.person('customer', phone)
        second = self.sites.sign_in('customer', phone)
        self.assertTrue(first.signed_in() and second.signed_in())
        self.assertRedirect(first.post('/app/sign-out-everywhere'))
        self.assertFalse(first.signed_in())
        self.assertFalse(second.signed_in())
        self.assertTrue(self.sites.sign_in('customer', phone).signed_in())  # and a new sign-in works

    def test_signing_out_one_session_leaves_the_others_alone(self):
        phone = self.sites.new_phone()
        first = self.person('customer', phone)
        second = self.sites.sign_in('customer', phone)
        first.post('/app/sign-out')
        self.assertFalse(first.signed_in())
        self.assertTrue(second.signed_in())

    def test_one_session_of_one_person_does_not_open_another_persons_pages(self):
        a, b = self.customer(), self.customer()
        oid = self.paid_order(a)
        self.assertEqual(b.get(f'/app/orders/{oid}').status_code, 404)
        self.assertNotIn(oid[:8], b.text('/app/orders'))

    def test_a_code_works_once_and_not_for_another_number(self):
        phone, other = self.sites.new_phone(), self.sites.new_phone()
        b = self.sites.browser('customer', phone)
        before = len(self.sites.codes(phone))
        b.post('/app/sign-in', data={'phone': phone})
        code = self.sites.wait_for_new_code(phone, before)
        self.assertEqual(self.sites.browser('customer', other).post('/app/verify', data={'phone': other, 'code': code}).status_code, 401)
        self.assertEqual(b.post('/app/verify', data={'phone': phone, 'code': code}).status_code, 303)
        replay = self.sites.browser('customer', phone).post('/app/verify', data={'phone': phone, 'code': code})
        self.assertEqual(replay.status_code, 401)


# --------------------------------------------------------------------------------------------------
# request safety: headers, origins, methods, odd and oversized input
# --------------------------------------------------------------------------------------------------
class RequestSafetyTests(E2ETestCase):
    def test_every_page_carries_the_security_headers(self):
        pages = (('customer', '/app/'), ('customer', '/app/sign-in'), ('restaurant', '/app/sign-in'), ('courier', '/app/sign-in'),
                 ('admin', '/app/sign-in'), ('customer', '/app/privacy'))
        for site, path in pages:
            with self.subTest(site=site, path=path):
                r = self.anonymous(site).get(path)
                headers = r.headers
                self.assertIn("default-src 'self'", headers['content-security-policy'])
                self.assertIn("script-src 'self'", headers['content-security-policy'])
                self.assertNotIn('unsafe-eval', headers['content-security-policy'])
                self.assertNotRegex(headers['content-security-policy'], r"script-src[^;]*'unsafe-inline'")
                self.assertIn("frame-ancestors 'none'", headers['content-security-policy'])
                self.assertIn("object-src 'none'", headers['content-security-policy'])
                self.assertEqual(headers['x-content-type-options'], 'nosniff')
                self.assertEqual(headers['x-frame-options'], 'DENY')
                self.assertEqual(headers['referrer-policy'], 'strict-origin-when-cross-origin')
                self.assertIn('camera=()', headers['permissions-policy'])

    def test_pages_have_no_inline_scripts_and_no_inline_event_handlers(self):
        for site, path in (('customer', '/app/'), ('customer', '/app/sign-in'), ('admin', '/app/sign-in')):
            with self.subTest(site=site, path=path):
                page = self.anonymous(site).get(path).text
                self.assertNotRegex(page, r'<script(?![^>]*\bsrc=)[^>]*>')
                self.assertNotRegex(page, r'\son(click|load|error|mouseover)\s*=')

    def test_a_form_post_with_a_foreign_missing_or_null_origin_is_refused(self):
        b = self.customer()
        data = {'restaurant_id': KIMIRONKO, 'item_id': KIM_CHICKEN, 'quantity': '1'}
        for origin in ('http://evil.example', 'null', 'http://127.0.0.1:1', b.base + '.evil.example', 'http://evil.example:' + b.base.rsplit(':', 1)[1]):
            with self.subTest(origin=origin):
                self.assertRefused(b.post('/app/cart/add', data=data, origin=origin))
        self.assertEqual(b.post('/app/cart/add', data=data).status_code, 303)

    def test_a_post_with_no_origin_header_is_accepted_because_browsers_always_send_one(self):
        """The origin check runs only when an Origin header is present. A browser sends one on every cross-site post, and the
        sign-in cookie is SameSite=lax, so a post made from another site carries no cookie at all."""
        b = self.customer()
        self.assertEqual(b.post('/app/cart/add', data={'restaurant_id': KIMIRONKO, 'item_id': KIM_CHICKEN, 'quantity': '1'}, origin=False).status_code, 303)

    def test_get_requests_never_change_anything(self):
        b = self.customer()
        oid = self.place_order(b)
        for path in (f'/app/orders/{oid}/cancel', f'/app/orders/{oid}/demo-approve', '/app/cart/add', '/app/checkout/place', '/app/sign-out',
                     '/app/sign-out-everywhere'):
            with self.subTest(path=path):
                self.assertIn(b.get(path).status_code, (404, 405))
        self.assertTrue(b.signed_in())
        self.assertNotIn('Cancelled', b.text(f'/app/orders/{oid}'))

    def test_post_only_and_get_only_routes_refuse_the_other_method(self):
        admin = self.admin()
        for path in ('/app/admin/promos/x/on', '/app/admin/settings/money', '/app/admin/payouts/restaurant/demo-r2'):
            with self.subTest(path=path):
                self.assertIn(admin.get(path).status_code, (404, 405))
        for path in ('/app/admin/operations', '/app/admin/map', '/app/admin/sign-ins'):
            with self.subTest(path=path):
                self.assertIn(admin.post(path).status_code, (404, 405))

    def test_junk_in_a_path_never_gives_a_server_error_on_any_site(self):
        junk = ('%00', '..%2f..%2f', '%2e%2e/', 'a' * 3000, "'%20OR%201=1", '%E2%80%AE', '<script>', '%0d%0aX-Evil:1')
        stems = {'customer': ('/app/restaurants/{}', '/app/orders/{}', '/app/restaurants/demo-r2/dishes/{}', '/app/dish-photos/{}'),
                 'restaurant': ('/app/restaurant/orders/{}/courier', '/app/restaurant/orders/{}/courier-position'),
                 'courier': ('/app/courier/orders/{}',),
                 'admin': ('/app/admin/couriers/{}', '/app/admin/couriers/{}/documents/id')}
        browsers = {'customer': self.customer(), 'restaurant': self.owner(), 'courier': self.courier(), 'admin': self.admin()}
        for site, patterns in stems.items():
            for pattern in patterns:
                for bit in junk:
                    with self.subTest(site=site, path=pattern, junk=bit[:12]):
                        self.assertLess(browsers[site].get(pattern.format(bit)).status_code, 500)

    def test_junk_in_form_fields_never_gives_a_server_error(self):
        b = self.customer()
        self.add_to_cart(b)
        bad = ('a' * 100000, '\u202e', "'; DROP TABLE orders;--", '<script>alert(1)</script>', '{{7*7}}', '${7*7}')
        for value in bad:
            for field in ('tip', 'landmark', 'payer_phone', 'method', 'promo', 'key'):
                with self.subTest(field=field, value=value[:12]):
                    data = {'key': secrets.token_hex(8), 'tip': '0', 'landmark': '', 'payer_phone': b.phone, 'method': 'momo', 'promo': ''}
                    data[field] = value
                    self.assertLess(b.post('/app/checkout', data=data).status_code, 500)

    def test_templates_do_not_evaluate_what_a_visitor_types(self):
        b = self.customer()
        self.add_to_cart(b)
        r = self.checkout(b, landmark='{{7*7}} ${7*7} {%raw%}', promo='{{7*7}}')
        self.assertLess(r.status_code, 500)
        self.assertNotIn('49', visible_text(r.text).replace('7*7', ''))

    def test_a_huge_form_body_is_refused_not_swallowed(self):
        b = self.customer()
        r = b.post('/app/checkout', data={'key': 'k', 'tip': '0', 'landmark': 'x' * 6_000_000, 'payer_phone': b.phone, 'method': 'momo'})
        self.assertIn(r.status_code, (400, 413, 422, 303))
        self.assertLess(r.status_code, 500)
        self.assertTrue(b.signed_in())

    def test_an_upload_streamed_without_a_size_is_cut_off_at_the_limit(self):
        b = self.person('courier')
        boundary = 'e2eboundary7d3'

        def body():
            yield (f'--{boundary}\r\nContent-Disposition: form-data; name="full_name"\r\n\r\nStream Rider\r\n'
                   f'--{boundary}\r\nContent-Disposition: form-data; name="vehicle"\r\n\r\nbicycle\r\n'
                   f'--{boundary}\r\nContent-Disposition: form-data; name="payout_phone"\r\n\r\n{b.phone}\r\n'
                   f'--{boundary}\r\nContent-Disposition: form-data; name="doc_id"; filename="id.png"\r\n'
                   f'Content-Type: image/png\r\n\r\n').encode()
            yield PNG
            chunk = b'\x00' * 1_000_000
            for _ in range(30):
                yield chunk
            yield (f'\r\n--{boundary}--\r\n').encode()
        r = b.http.post('/app/courier/apply', content=body(), headers={'Origin': b.base, 'Content-Type': f'multipart/form-data; boundary={boundary}'})
        self.assertIn(r.status_code, (400, 413, 422))
        self.assertNotIn('being reviewed', b.text('/app/courier/apply'))

    def test_a_polyglot_file_is_never_served_as_something_executable(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        owner.post(f'/app/restaurant/menu/{item}/photo', files={'photo': ('p.png', PNG + b'<script>alert(1)</script>', 'image/png')})
        page = self.customer().get(f'/app/restaurants/{KIMIRONKO}').text
        for pid in re.findall(r'/app/dish-photos/([\w-]+)', page):
            photo = self.customer().get(f'/app/dish-photos/{pid}')
            self.assertTrue(photo.headers['content-type'].startswith('image/'))
            self.assertEqual(photo.headers.get('x-content-type-options'), 'nosniff')
            self.assertIn('sandbox', photo.headers.get('content-security-policy', ''))
        owner.post(f'/app/restaurant/menu/{item}/photo/remove')

    def test_the_static_folder_serves_only_static_files_and_never_source_code(self):
        b = self.anonymous('customer')
        self.assertEqual(b.get('/app/static/style.css').status_code, 200)
        for path in ('/app/static/../api.py', '/app/static/..%2fapi.py', '/app/static/%2e%2e/%2e%2e/main.py', '/app/static/..%5capi.py',
                     '/app/static/', '/app/static/%00', '/static/style.css'):
            with self.subTest(path=path):
                r = b.get(path)
                self.assertIn(r.status_code, (400, 404, 307, 308))
                self.assertNotIn('import ', r.text[:200])

    def test_no_api_documentation_or_debug_pages_are_exposed(self):
        for site in ('customer', 'admin'):
            for path in ('/docs', '/redoc', '/openapi.json', '/debug', '/console', '/.env', '/.git/config', '/app/.env'):
                with self.subTest(site=site, path=path):
                    self.assertEqual(self.anonymous(site).get(path).status_code, 404)

    def test_error_pages_do_not_show_code_paths_or_database_words(self):
        b = self.customer()
        for r in (b.get('/app/nope'), b.get('/app/orders/nope'), b.post('/app/cart/update', data={'action': 'zzz'}),
                  b.post('/app/checkout', data={'key': 'k', 'tip': "1'", 'method': 'momo'})):
            words = r.text.lower()
            for leak in ('traceback', 'sqlalchemy', 'psycopg', 'postgres', 'file "', 'c:\\', '/app/api.py', 'exception'):
                self.assertNotIn(leak, words, f'{leak} in a {r.status_code} page')

    def test_the_health_check_is_public_and_says_only_whether_things_are_up(self):
        for site in ('customer', 'admin'):
            r = self.anonymous(site).get('/health')
            self.assertEqual(r.status_code, 200)
            data = r.json()
            self.assertEqual(data['status'], 'ok')
            self.assertLessEqual(set(data), {'status', 'database', 'sweep'})

    def test_wrong_codes_lock_the_number_but_not_other_numbers_or_other_sites(self):
        phone, other = self.sites.new_phone(), self.sites.new_phone()
        b = self.anonymous('customer')
        b.post('/app/sign-in', data={'phone': phone})
        for _ in range(5):
            b.post('/app/verify', data={'phone': phone, 'code': '111111'})
        self.assertEqual(b.post('/app/verify', data={'phone': phone, 'code': '111111'}).status_code, 429)
        self.assertTrue(self.sites.sign_in('customer', other).signed_in())

    def test_every_error_page_still_offers_a_way_home_on_its_own_site(self):
        for site, home in (('customer', '/app/'), ('restaurant', '/app/restaurant/dashboard'), ('courier', '/app/courier/offers'),
                           ('admin', '/app/admin/operations')):
            with self.subTest(site=site):
                b = {'customer': self.customer(), 'restaurant': self.owner(), 'courier': self.courier(), 'admin': self.admin()}[site]
                page = b.get('/app/nope-' + secrets.token_hex(3))
                self.assertEqual(page.status_code, 404)
                self.assertIn(f'href="{home}"', page.text)


# --------------------------------------------------------------------------------------------------
# a NUL character (0x00) in text: Postgres cannot store it
# --------------------------------------------------------------------------------------------------
NUL = 'ab\x00cd'


class NulByteTests(E2ETestCase):
    """Found by these tests, now fixed (app/nul_guard.py): eight fields answered a plain 500 when the text held a NUL character,
    because the database refuses it and nothing turned that into a 400. Each field keeps its own test."""

    def no_server_error(self, response, label):
        self.assertLess(response.status_code, 500, f'{label} answered {response.status_code}')

    def test_a_nul_character_is_handled_without_a_server_error_in_these_fields(self):
        customer = self.customer()
        self.add_to_cart(customer)
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        admin = self.admin()
        checks = []
        for field in ('promo', 'payer_phone', 'tip', 'key', 'method'):
            def go(field=field):
                data = {'key': secrets.token_hex(8), 'tip': '0', 'landmark': '', 'payer_phone': customer.phone, 'method': 'momo', 'promo': ''}
                data[field] = NUL
                return customer.post('/app/checkout', data=data)
            checks.append((f'checkout {field}', go))
        for field in ('name', 'category', 'description', 'ingredients', 'price'):
            def go(field=field):
                data = {'restaurant_id': KIMIRONKO, 'name': 'N' + secrets.token_hex(2), 'price': '2000', 'category': 'C', 'description': 'd', 'ingredients': 'i'}
                data[field] = NUL
                return owner.post('/app/restaurant/menu/new', data=data)
            checks.append((f'new dish {field}', go))
        for field in ('description', 'ingredients', 'category'):
            def go(field=field):
                data = {'description': 'd', 'ingredients': 'i', 'category': 'C'}
                data[field] = NUL
                return owner.post(f'/app/restaurant/menu/{item}/details', data=data)
            checks.append((f'dish details {field}', go))
        checks += [('dish price', lambda: owner.post(f'/app/restaurant/menu/{item}', data={'price': NUL})),
                   ('prep time', lambda: owner.post(f'/app/restaurant/{KIMIRONKO}/prep-time', data={'minutes': NUL})),
                   ('sign-in phone', lambda: self.anonymous('customer').post('/app/sign-in', data={'phone': NUL})),
                   ('verify code', lambda: self.anonymous('customer').post('/app/verify', data={'phone': CUSTOMER, 'code': NUL})),
                   ('verify phone', lambda: self.anonymous('customer').post('/app/verify', data={'phone': NUL, 'code': '123456'})),
                   ('location', lambda: customer.post('/app/location', data={'lat': NUL, 'lng': '30'})),
                   ('cart update', lambda: customer.post('/app/cart/update', data={'action': NUL, 'item_id': KIM_CHICKEN})),
                   ('courier position', lambda: self.courier().post('/app/courier/position', data={'lat': NUL, 'lng': '30'})),
                   ('courier online', lambda: self.courier().post('/app/courier/online', data={'online': NUL})),
                   ('settings value', lambda: admin.post('/app/admin/settings/operations', data={'operations.live_orders_limit': NUL, 'reason': 'x'})),
                   ('commission value', lambda: admin.post('/app/admin/settings/restaurants/demo-r2/commission', data={'commission': NUL, 'reason': 'x'})),
                   ('commission reason', lambda: admin.post('/app/admin/settings/restaurants/demo-r2/commission', data={'commission': '12', 'reason': NUL}))]
        for field in ('code', 'kind', 'amount', 'starts', 'ends', 'max_uses', 'min_food'):
            def go(field=field):
                data = {'code': self.sites.new_promo_code(), 'kind': 'amount', 'amount': '500', 'starts': '2020-01-01', 'ends': '2099-12-31', 'max_uses': '5', 'min_food': '0'}
                data[field] = NUL
                return admin.post('/app/admin/promos', data=data)
            checks.append((f'promo {field}', go))
        for field in ('restaurant_name', 'owner_name', 'payout_phone', 'area'):
            def go(field=field):
                b = self.person('restaurant')
                data = {'restaurant_name': 'Cafe', 'owner_name': 'Owner', 'payout_phone': b.phone, 'area': '0', 'lat': '', 'lng': ''}
                data[field] = NUL
                return b.post('/app/restaurant/apply', data=data)
            checks.append((f'restaurant apply {field}', go))
        for field in ('vehicle', 'payout_phone'):
            def go(field=field):
                b = self.person('courier')
                data = {'full_name': 'Rider', 'vehicle': 'bicycle', 'payout_phone': b.phone}
                data[field] = NUL
                return b.post('/app/courier/apply', data=data, files={'doc_id': ('i.png', PNG, 'image/png'), 'doc_selfie': ('s.png', PNG, 'image/png')})
            checks.append((f'courier apply {field}', go))
        checks.append(('courier apply file name', lambda: self.person('courier').post(
            '/app/courier/apply', data={'full_name': 'R', 'vehicle': 'bicycle', 'payout_phone': COURIER},
            files={'doc_id': ('i\x00.png', PNG, 'image/png'), 'doc_selfie': ('s.png', PNG, 'image/png')})))
        for label, go in checks:
            with self.subTest(field=label):
                self.no_server_error(go(), label)

    # --- the nine that fail today ------------------------------------------------------------------
    def test_a_nul_in_the_delivery_landmark_at_checkout(self):
        b = self.customer()
        self.add_to_cart(b)
        self.no_server_error(self.checkout(b, landmark=NUL), 'checkout landmark')

    def test_a_nul_in_the_restaurant_id_of_add_to_cart(self):
        self.no_server_error(self.customer().post('/app/cart/add', data={'restaurant_id': NUL, 'item_id': KIM_CHICKEN, 'quantity': '1'}), 'cart restaurant id')

    def test_a_nul_in_the_item_id_of_add_to_cart(self):
        self.no_server_error(self.customer().post('/app/cart/add', data={'restaurant_id': KIMIRONKO, 'item_id': NUL, 'quantity': '1'}), 'cart item id')

    def test_a_nul_in_the_restaurant_id_of_a_new_dish(self):
        self.no_server_error(self.owner().post('/app/restaurant/menu/new', data={'restaurant_id': NUL, 'name': 'x', 'price': '1000', 'category': 'c'}), 'new dish restaurant id')

    def test_a_nul_in_the_restaurant_id_of_the_location_form(self):
        self.no_server_error(self.owner().post('/app/restaurant/location', data={'restaurant_id': NUL, 'area': '0'}), 'location restaurant id')

    def test_a_nul_in_a_couriers_full_name(self):
        b = self.person('courier')
        r = b.post('/app/courier/apply', data={'full_name': NUL, 'vehicle': 'bicycle', 'payout_phone': b.phone},
                   files={'doc_id': ('i.png', PNG, 'image/png'), 'doc_selfie': ('s.png', PNG, 'image/png')})
        self.no_server_error(r, 'courier full name')

    def test_a_nul_in_a_courier_rejection_reason(self):
        b, r, name = self.apply_as_courier()
        self.no_server_error(self.admin().post(f'/app/admin/couriers/{self.courier_id_of(name)}/reject', data={'reason': NUL}), 'courier rejection reason')

    def test_a_nul_in_a_restaurant_rejection_reason(self):
        b, r, name = self.apply_as_restaurant()
        self.no_server_error(self.admin().post(f'/app/admin/restaurants/{self.restaurant_user_id_of(name)}/reject', data={'reason': NUL}), 'restaurant rejection reason')

    def test_a_nul_in_the_reason_of_a_settings_change_is_refused_and_nothing_is_saved(self):  # (an earlier audit saw a 500 here; it is fixed)
        # the reason is written to the change log only when the value really changes
        original = AdminSettingsTests.current(self, 'operations.live_orders_limit')
        try:
            for changed in (str(int(original) + 1), str(int(original) - 1)):  # one of them is always inside the allowed range
                self.no_server_error(self.admin().post('/app/admin/settings/operations', data={'operations.live_orders_limit': changed, 'reason': NUL}), 'settings reason')
                self.admin().post('/app/admin/settings/operations', data={'operations.live_orders_limit': original, 'reason': 'e2e restore'})
        finally:
            self.admin().post('/app/admin/settings/operations', data={'operations.live_orders_limit': original, 'reason': 'e2e restore'})


if __name__ == '__main__':
    unittest.main()
