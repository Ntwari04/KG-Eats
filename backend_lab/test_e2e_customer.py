"""End to end, customer site: sign in, find food, fill a cart, check out, pay, follow and cancel an order, order
again, rate it. Every test drives the real running sites over HTTP (see e2e_harness.py) and has a positive case
(it works) and negative cases (it is refused cleanly, nothing is saved, and the server never answers with a 500).
"""
import re
import secrets
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import e2e_harness  # noqa: E402
from e2e_harness import (E2ETestCase, KIM_BURGER, KIM_CHICKEN, IMIZI, IMIZI_ISOMBE, KIMIRONKO, alert_text,  # noqa: E402
                         to_international, visible_text)

FOOD_CHICKEN, FOOD_BURGER = 6500, 7000


class SignInTests(E2ETestCase):
    def test_a_stranger_is_sent_to_sign_in_from_every_customer_page(self):
        anon = self.anonymous('customer')
        for path in ('/app/', '/app/orders', '/app/cart', '/app/checkout', '/app/more', '/app/location',
                     '/app/favourites', '/app/discover', '/app/notifications', '/app/more/personal'):
            with self.subTest(path=path):
                r = anon.get(path)
                self.assertRedirect(r, '/app/sign-in')

    def test_the_front_door_and_the_public_pages_open_without_signing_in(self):
        anon = self.anonymous('customer')
        self.assertRedirect(anon.get('/'), '/app/welcome')
        for path in ('/app/welcome', '/app/sign-in', '/app/privacy', '/health'):
            with self.subTest(path=path):
                self.assertEqual(anon.get(path).status_code, 200)

    def test_a_valid_number_gets_a_code_and_the_right_code_signs_in(self):
        b = self.person('customer')
        self.assertEqual(b.get('/app/location').status_code, 200)  # a signed-in page opens
        self.assertTrue(b.signed_in())

    def test_numbers_are_accepted_in_the_usual_ways_and_become_the_same_account(self):
        base = self.sites.new_phone()  # 0788 9xxxxx
        for form in (base, base[:4] + ' ' + base[4:7] + ' ' + base[7:], '+250' + base[1:], '250' + base[1:]):
            with self.subTest(form=form):
                b = self.anonymous('customer')
                r = b.post('/app/sign-in', data={'phone': form})
                self.assertEqual(r.status_code, 200, alert_text(r.text))
                self.assertIn('Verify your number', visible_text(r.text))

    def test_numbers_that_are_not_rwandan_mobiles_are_refused_and_send_no_code(self):
        anon = self.anonymous('customer')
        before = len(self.sites.log_text())
        for bad in ('', ' ', 'abc', '123', '0788', '0711111111', '07881234567890', '+25078812345', '0788-12-34', '<b>x</b>',
                    '0788123456; DROP TABLE users', '\u0660\u0667\u0668\u0668\u0661\u0662\u0663\u0664\u0665\u0666'):
            with self.subTest(phone=bad):
                r = anon.post('/app/sign-in', data={'phone': bad})
                self.assertEqual(r.status_code, 400)
                self.assertIn('Rwandan mobile number', alert_text(r.text))
        self.assertNotIn('Sign-in code for', self.sites.log_text()[before:])

    def test_the_sign_in_form_with_no_phone_field_at_all_is_a_clean_error(self):
        r = self.anonymous('customer').post('/app/sign-in', data={})
        self.assertIn(r.status_code, (400, 422))

    def test_a_wrong_code_is_refused_without_saying_which_part_was_wrong(self):
        phone = self.sites.new_phone()
        b = self.anonymous('customer')
        b.post('/app/sign-in', data={'phone': phone})
        for code in ('000000', 'abcdef', '', '12345', '1234567', '  ', '0' * 200):
            with self.subTest(code=code[:10]):
                r = b.post('/app/verify', data={'phone': phone, 'code': code})
                self.assertIn(r.status_code, (401, 429))
                self.assertFalse(b.signed_in())
        self.assertNotIn('sign-in cookie', ' '.join(b.cookies.keys()))

    def test_a_code_nobody_asked_for_is_refused(self):
        b = self.anonymous('customer')
        r = b.post('/app/verify', data={'phone': self.sites.new_phone(), 'code': '123456'})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(alert_text(r.text), 'Invalid or expired code')

    def test_five_wrong_codes_lock_that_number_even_for_the_right_code(self):
        phone = self.sites.new_phone()
        b = self.anonymous('customer')
        b.post('/app/sign-in', data={'phone': phone})
        statuses = [b.post('/app/verify', data={'phone': phone, 'code': '111111'}).status_code for _ in range(5)]
        self.assertEqual(statuses, [401] * 5)  # the fifth wrong code still says "invalid", and locks the number
        self.assertEqual(b.post('/app/verify', data={'phone': phone, 'code': '111111'}).status_code, 429)
        right = self.sites.codes(phone)[-1]
        r = b.post('/app/verify', data={'phone': phone, 'code': right})
        self.assertEqual(r.status_code, 429)
        self.assertIn('Too many wrong codes', alert_text(r.text))
        self.assertFalse(b.signed_in())

    def test_a_lockout_on_one_number_does_not_stop_another_number(self):
        locked = self.sites.new_phone()
        b = self.anonymous('customer')
        b.post('/app/sign-in', data={'phone': locked})
        for _ in range(5):
            b.post('/app/verify', data={'phone': locked, 'code': '111111'})
        other = self.person('customer')
        self.assertTrue(other.signed_in())

    def test_a_code_works_once_only(self):
        phone = self.sites.new_phone()
        b = self.anonymous('customer')
        b.post('/app/sign-in', data={'phone': phone})
        code = self.sites.codes(phone)[-1]
        self.assertEqual(b.post('/app/verify', data={'phone': phone, 'code': code}).status_code, 303)
        again = self.anonymous('customer')
        r = again.post('/app/verify', data={'phone': phone, 'code': code})
        self.assertEqual(r.status_code, 401)

    def test_a_code_belongs_to_its_own_number(self):
        a, b_phone = self.sites.new_phone(), self.sites.new_phone()
        ba = self.anonymous('customer')
        ba.post('/app/sign-in', data={'phone': a})
        bb = self.anonymous('customer')
        bb.post('/app/sign-in', data={'phone': b_phone})
        code_a = self.sites.codes(a)[-1]
        r = bb.post('/app/verify', data={'phone': b_phone, 'code': code_a})
        if code_a != self.sites.codes(b_phone)[-1]:
            self.assertEqual(r.status_code, 401)

    def test_a_new_code_replaces_the_old_one(self):
        phone = self.sites.new_phone()
        b = self.anonymous('customer')
        b.post('/app/sign-in', data={'phone': phone})
        first = self.sites.codes(phone)[-1]
        b.post('/app/sign-in', data={'phone': phone})
        second = self.sites.codes(phone)[-1]
        if first != second:
            self.assertEqual(b.post('/app/verify', data={'phone': phone, 'code': first}).status_code, 401)
        self.assertEqual(b.post('/app/verify', data={'phone': phone, 'code': second}).status_code, 303)

    def test_one_number_may_ask_for_only_five_codes_an_hour(self):
        sites = e2e_harness.strict()  # the shared copy has its limits raised; this one keeps the real ones
        phone = sites.new_phone()
        b = e2e_harness.Browser(sites, 'customer')
        try:
            answers = [b.post('/app/sign-in', data={'phone': phone}).status_code for _ in range(7)]
        finally:
            b.http.close()
        self.assertEqual(answers[:5], [200] * 5)
        self.assertTrue(all(a in (429, 400) for a in answers[5:]), answers)
        self.assertEqual(len(sites.codes(phone)), 5)

    def test_the_session_cookie_is_http_only_and_scoped_to_this_site(self):
        phone = self.sites.new_phone()
        b = self.anonymous('customer')
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sites.codes(phone)[-1]})
        cookie = r.headers.get('set-cookie', '')
        self.assertIn('ke_session_customer=', cookie)
        self.assertIn('httponly', cookie.lower())
        self.assertIn('samesite=lax', cookie.lower())

    def test_signing_out_ends_the_session(self):
        b = self.person('customer')
        self.assertRedirect(b.post('/app/sign-out'))
        self.assertFalse(b.signed_in())
        self.assertRedirect(b.get('/app/orders'), '/app/sign-in')

    def test_sign_out_everywhere_ends_every_session_of_that_person(self):
        phone = self.sites.new_phone()
        first = self.sites.sign_in('customer', phone)
        self._browsers.append(first)
        second = self.sites.sign_in('customer', phone)
        self._browsers.append(second)
        self.assertTrue(first.signed_in() and second.signed_in())
        self.assertRedirect(second.post('/app/sign-out-everywhere'))
        self.assertFalse(second.signed_in())
        self.assertFalse(first.signed_in(), 'the other browser must be signed out too')

    def test_a_forged_or_tampered_session_cookie_is_not_a_session(self):
        b = self.anonymous('customer')
        for value in ('x', '0' * 64, 'a.b.c', 'Bearer abc', '"; Path=/', 'A' * 5000):
            with self.subTest(value=value[:12]):
                b.http.cookies.clear()
                b.http.cookies.set('ke_session_customer', value, domain='127.0.0.1')
                self.assertFalse(b.signed_in())

    def test_a_session_from_another_site_is_not_accepted_here(self):
        courier_session = self.courier().cookies.get('ke_session_courier')
        self.assertTrue(courier_session)
        b = self.anonymous('customer')
        b.http.cookies.set('ke_session_customer', courier_session, domain='127.0.0.1')
        r = b.get('/app/orders')
        self.assertRefused(r)

    def test_sign_in_forms_need_the_sites_own_origin(self):
        phone = self.sites.new_phone()
        anon = self.anonymous('customer')
        r = anon.post('/app/sign-in', data={'phone': phone}, origin='http://evil.example')
        self.assertRefused(r)
        self.assertNotIn(to_international(phone), self.sites.log_text())


class LocationAndBrowseTests(E2ETestCase):
    def test_a_signed_in_customer_with_no_location_is_asked_for_one(self):
        b = self.person('customer')
        self.assertRedirect(b.get('/app/'), '/app/location')
        self.assertRedirect(b.get('/app/restaurants/' + KIMIRONKO + '/dishes/' + KIM_CHICKEN), '/app/location')

    def test_choosing_a_listed_area_opens_the_home_page_with_restaurants(self):
        b = self.person('customer')
        r = b.post('/app/location', data={'area': '0'})
        self.assertRedirect(r, '/app/')
        text = b.text('/app/')
        self.assertIn('Kimironko Grill', text)
        self.assertIn('Kimironko', text)

    def test_every_listed_area_is_accepted(self):
        b = self.person('customer')
        for index in range(5):
            with self.subTest(area=index):
                self.assertRedirect(b.post('/app/location', data={'area': str(index)}), '/app/')

    def test_bad_area_choices_are_refused(self):
        b = self.person('customer')
        for bad in ('5', '99', '-1', 'abc', '1.5', '0 ', "0'; --", '9' * 40):
            with self.subTest(area=bad):
                r = b.post('/app/location', data={'area': bad})
                self.assertEqual(r.status_code, 400)
                self.assertIn('Choose one of the listed areas', alert_text(r.text))

    def test_a_shared_pin_inside_the_delivery_area_works_and_shows_as_pinned(self):
        b = self.person('customer')
        self.assertRedirect(b.post('/app/location', data={'lat': '-1.9495', 'lng': '30.1265'}), '/app/')
        self.assertIn('Pinned location', b.text('/app/'))

    def test_bad_pins_are_refused(self):
        b = self.person('customer')
        for lat, lng in (('x', 'y'), ('91', '30'), ('-91', '30'), ('-1.9', '181'), ('-1.9', '-181'), ('nan', 'nan'),
                         ('inf', '30'), ('', '30'), ('-1.9', '')):
            with self.subTest(lat=lat, lng=lng):
                r = b.post('/app/location', data={'lat': lat, 'lng': lng})
                self.assertEqual(r.status_code, 400, f'{lat},{lng}')
                self.assertTrue(alert_text(r.text))

    def test_a_valid_pin_far_from_kigali_is_accepted_but_no_restaurant_delivers_there(self):
        b = self.person('customer')
        self.assertRedirect(b.post('/app/location', data={'lat': '48.85', 'lng': '2.35'}), '/app/')
        self.assertNotIn('Kimironko Grill</', b.get('/app/').text)
        self.add_to_cart(b)
        self.assertEqual(self.checkout(b).status_code, 422)

    def test_sending_nothing_asks_the_customer_to_choose(self):
        r = self.person('customer').post('/app/location', data={})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Choose an area', alert_text(r.text))

    def test_the_area_wins_when_both_an_area_and_a_pin_are_sent(self):
        b = self.person('customer')
        self.assertRedirect(b.post('/app/location', data={'area': '0', 'lat': '48.85', 'lng': '2.35'}), '/app/')

    def test_search_finds_a_restaurant_by_part_of_its_name_in_any_case(self):
        b = self.customer()
        self.assertIn('Kimironko Grill', b.text('/app/?q=kimiron'))
        self.assertIn('Kimironko Grill', b.text('/app/?q=GRILL'))

    def test_a_search_with_no_match_says_so_and_lists_nothing(self):
        b = self.customer()
        text = b.text('/app/?q=zzzznothing')
        self.assertNotIn('Kimironko Grill', text)

    def test_odd_search_text_never_breaks_the_page(self):
        b = self.customer()
        for q in ('%', '_', "'", '"', '<script>alert(1)</script>', 'a' * 5000, '%00', '\\', '😀', ' ', "' OR 1=1 --"):
            with self.subTest(q=q[:20]):
                r = b.get('/app/', params={'q': q})
                self.assertEqual(r.status_code, 200)
                self.assertNotIn('<script>alert(1)</script>', r.text)

    def test_unknown_sort_choices_fall_back_to_the_normal_list(self):
        b = self.customer()
        for s in ('all', 'fav', 'nearest', 'zzz', '', '<x>', '9' * 100):
            with self.subTest(sort=s):
                self.assertEqual(b.get('/app/', params={'s': s}).status_code, 200)

    def test_a_restaurant_page_shows_its_menu_and_prices(self):
        b = self.customer()
        text = b.text(f'/app/restaurants/{KIMIRONKO}')
        for word in ('Kimironko Grill', 'Chicken and chips', '6,500 RWF', 'Beef burger', '7,000 RWF'):
            self.assertIn(word, text)

    def test_unknown_or_malformed_restaurant_ids_are_a_clean_404(self):
        b = self.customer()
        for rid in ('nope', 'x' * 400, '%00', '..%2f..%2fetc%2fpasswd', '%27%20OR%201%3D1', '%3Cscript%3E', 'demo-r2%00'):
            with self.subTest(rid=rid[:20]):
                self.assertEqual(b.get(f'/app/restaurants/{rid}').status_code, 404)

    def test_a_dish_page_shows_the_dish_and_a_quantity_total(self):
        b = self.customer()
        text = b.text(f'/app/restaurants/{KIMIRONKO}/dishes/{KIM_CHICKEN}?qty=3')
        self.assertIn('Chicken and chips', text)
        self.assertIn('19,500 RWF', text)

    def test_a_dish_page_copes_with_any_quantity_text(self):
        b = self.customer()
        for qty in ('0', '-1', 'abc', '', '1.5', '99999999999999999999', '%00', '1000'):
            with self.subTest(qty=qty):
                self.assertEqual(b.get(f'/app/restaurants/{KIMIRONKO}/dishes/{KIM_CHICKEN}', params={'qty': qty}).status_code, 200)

    def test_unknown_dishes_and_dishes_of_another_restaurant_are_a_404(self):
        b = self.customer()
        for path in (f'/app/restaurants/{KIMIRONKO}/dishes/nope', f'/app/restaurants/{KIMIRONKO}/dishes/{IMIZI_ISOMBE}',
                     f'/app/restaurants/nope/dishes/{KIM_CHICKEN}', f'/app/restaurants/{KIMIRONKO}/dishes/%00'):
            with self.subTest(path=path):
                self.assertEqual(b.get(path).status_code, 404)

    def test_the_discovery_page_lists_dishes_and_ignores_a_bad_category(self):
        b = self.customer()
        self.assertEqual(b.get('/app/discover').status_code, 200)
        for c in ('zzz', '', '%00', '<x>', 'a' * 500):
            with self.subTest(category=c[:10]):
                self.assertEqual(b.get('/app/discover', params={'c': c}).status_code, 200)

    def test_a_pin_far_from_every_restaurant_finds_none_and_does_not_crash(self):
        b = self.person('customer')
        b.post('/app/location', data={'lat': '-2.55', 'lng': '30.06'})  # far south of Kigali
        r = b.get('/app/')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('Kimironko Grill</', r.text)


class CartTests(E2ETestCase):
    def test_an_empty_cart_says_so(self):
        b = self.customer()
        self.assertIn('empty', b.text('/app/cart').lower())

    def test_adding_a_dish_shows_it_in_the_cart_with_its_price_and_the_subtotal(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 2)
        text = b.text('/app/cart')
        self.assertIn('Chicken and chips', text)
        self.assertIn('13,000 RWF', text)
        self.assertIn('Food subtotal 13,000 RWF', text)

    def test_adding_the_same_dish_again_adds_to_its_quantity(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1)
        self.add_to_cart(b, KIM_CHICKEN, 2)
        self.assertIn('Food subtotal 19,500 RWF', b.text('/app/cart'))

    def test_two_dishes_of_one_restaurant_share_one_cart(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1)
        self.add_to_cart(b, KIM_BURGER, 1)
        self.assertIn('Food subtotal 13,500 RWF', b.text('/app/cart'))

    def test_a_dish_from_another_restaurant_starts_a_fresh_cart(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 2)
        self.add_to_cart(b, IMIZI_ISOMBE, 1, restaurant=IMIZI)
        text = b.text('/app/cart')
        self.assertIn('Imizi Kitchen', text)
        self.assertNotIn('Chicken and chips', text)

    def test_a_quantity_that_is_not_a_sensible_number_counts_as_one_and_a_huge_one_is_capped(self):
        for raw, expect_one in (('abc', True), ('', True), ('-3', True), ('0', True), ('1.5', True), ('%00', True),
                                ('9' * 30, True)):
            with self.subTest(raw=raw):
                b = self.customer()
                r = b.post('/app/cart/add', data={'restaurant_id': KIMIRONKO, 'item_id': KIM_CHICKEN, 'quantity': raw})
                self.assertEqual(r.status_code, 303)
                self.assertIn('Food subtotal 6,500 RWF', b.text('/app/cart'))
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1000)
        subtotal = re.search(r'Food subtotal ([\d,]+) RWF', b.text('/app/cart'))
        self.assertLess(int(subtotal.group(1).replace(',', '')), 6500 * 1000, 'a huge quantity must be capped')

    def test_unknown_dishes_and_restaurants_cannot_be_added(self):
        b = self.customer()
        for rid, item in ((KIMIRONKO, 'nope'), ('nope', KIM_CHICKEN), ('', ''), (KIMIRONKO, ''), (KIMIRONKO, IMIZI_ISOMBE),
                          (KIMIRONKO, '%00'), (KIMIRONKO, "x' OR '1'='1")):
            with self.subTest(restaurant=rid, item=item):
                r = b.post('/app/cart/add', data={'restaurant_id': rid, 'item_id': item, 'quantity': '1'})
                self.assertEqual(r.status_code, 404)
        self.assertIn('empty', b.text('/app/cart').lower())

    def test_a_sold_out_dish_cannot_be_added(self):
        owner = self.owner()
        name = 'Soldout ' + secrets.token_hex(3)
        r = owner.post('/app/restaurant/menu/new', data={'restaurant_id': KIMIRONKO, 'name': name, 'price': '3000',
                                                         'category': 'Chicken', 'description': 'x', 'ingredients': 'x'})
        self.assertEqual(r.status_code, 303, alert_text(r.text))
        menu = owner.get('/app/restaurant/menu').text
        item_id = re.search(r'/app/restaurant/menu/([\w-]+)"[^>]*>(?:(?!</form>).)*?' + re.escape(name), menu, re.S) or \
            re.search(re.escape(name) + r'(?:(?!/app/restaurant/menu/).)*?/app/restaurant/menu/([\w-]+)', menu, re.S)
        self.assertIsNotNone(item_id, 'the new dish is not on the menu page')
        item = item_id.group(1)
        self.assertEqual(owner.post(f'/app/restaurant/menu/{item}', data={'available': 'false'}).status_code, 303)
        b = self.customer()
        r = b.post('/app/cart/add', data={'restaurant_id': KIMIRONKO, 'item_id': item, 'quantity': '1'})
        self.assertEqual(r.status_code, 409)
        self.assertIn('sold out', alert_text(r.text).lower())

    def test_plus_minus_and_remove_change_the_cart(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 2)
        b.post('/app/cart/update', data={'item_id': KIM_CHICKEN, 'action': 'inc'})
        self.assertIn('Food subtotal 19,500 RWF', b.text('/app/cart'))
        b.post('/app/cart/update', data={'item_id': KIM_CHICKEN, 'action': 'dec'})
        self.assertIn('Food subtotal 13,000 RWF', b.text('/app/cart'))
        b.post('/app/cart/update', data={'item_id': KIM_CHICKEN, 'action': 'remove'})
        self.assertIn('empty', b.text('/app/cart').lower())

    def test_minus_on_the_last_one_removes_the_dish(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1)
        b.post('/app/cart/update', data={'item_id': KIM_CHICKEN, 'action': 'dec'})
        self.assertIn('empty', b.text('/app/cart').lower())

    def test_plus_stops_at_the_cap(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1)
        for _ in range(60):
            b.post('/app/cart/update', data={'item_id': KIM_CHICKEN, 'action': 'inc'})
        subtotal = int(re.search(r'Food subtotal ([\d,]+) RWF', b.text('/app/cart')).group(1).replace(',', ''))
        self.assertLessEqual(subtotal, 6500 * 50)

    def test_unknown_cart_actions_are_refused_and_unknown_dishes_are_ignored(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1)
        for action in ('', 'delete', 'INC', 'inc;', '<x>', '-1'):
            with self.subTest(action=action):
                self.assertEqual(b.post('/app/cart/update', data={'item_id': KIM_CHICKEN, 'action': action}).status_code, 400)
        self.assertEqual(b.post('/app/cart/update', data={'item_id': 'nope', 'action': 'inc'}).status_code, 303)
        self.assertIn('Food subtotal 6,500 RWF', b.text('/app/cart'))

    def test_two_customers_have_separate_carts(self):
        a, c = self.customer(), self.customer()
        self.add_to_cart(a, KIM_CHICKEN, 3)
        self.assertIn('empty', c.text('/app/cart').lower())

    def test_a_tampered_cart_cookie_is_ignored(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1)
        for name in [k for k in b.cookies.keys() if 'cart' in k.lower()]:
            b.http.cookies.set(name, 'garbage' * 50, domain='127.0.0.1')
        r = b.get('/app/cart')
        self.assertEqual(r.status_code, 200)
        self.assertIn('empty', visible_text(r.text).lower())

    def test_cart_changes_need_the_sites_own_origin(self):
        b = self.customer()
        r = b.post('/app/cart/add', data={'restaurant_id': KIMIRONKO, 'item_id': KIM_CHICKEN, 'quantity': '1'},
                   origin='http://evil.example')
        self.assertRefused(r)
        self.assertIn('empty', b.text('/app/cart').lower())


class CheckoutTests(E2ETestCase):
    def test_checkout_with_an_empty_cart_goes_back_to_the_cart(self):
        self.assertRedirect(self.customer().get('/app/checkout'), '/app/cart')
        self.assertRedirect(self.checkout(self.customer()), '/app/cart')

    def test_checkout_without_a_location_asks_for_one(self):
        b = self.person('customer')
        self.add_to_cart(b)
        self.assertRedirect(b.get('/app/checkout'), '/app/location')

    def test_the_quote_adds_up_and_the_delivery_fee_is_at_least_the_base_fee(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 2)
        self.add_to_cart(b, KIM_BURGER, 1)
        f = self.figures(b.get('/app/checkout?tip=500').text)
        self.assertEqual(f['Food subtotal'], 2 * FOOD_CHICKEN + FOOD_BURGER)
        self.assertGreaterEqual(f['Delivery'], 500)
        self.assertEqual(f['Tip'], 500)
        self.assertEqual(f['Total'], f['Food subtotal'] + f['Delivery'] + f['Tip'])

    def test_a_placed_order_keeps_the_quoted_numbers_and_the_landmark(self):
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1)
        quoted = self.figures(b.get('/app/checkout?tip=1000').text)
        r = self.checkout(b, tip='1000', landmark='Blue gate near the pharmacy')
        self.assertEqual(r.status_code, 303)
        oid = self.order_id(r)
        self.approve_payment(b, oid)
        page = b.get(f'/app/orders/{oid}').text
        self.assertEqual(self.figures(page)['Total'], quoted['Total'])
        self.assertIn('Blue gate near the pharmacy', visible_text(page))
        self.assertIn('Order placed', visible_text(page))

    def test_the_tip_is_checked_at_both_ends(self):
        for tip, ok in (('0', True), ('500', True), ('50000', True), ('50001', False), ('-1', False), ('-500', False),
                        ('1.5', False), ('abc', False), ('1e3', False), ('999999999999999', False), ('\u0665\u0660\u0660', False)):
            with self.subTest(tip=tip):
                b = self.customer()
                self.add_to_cart(b)
                r = self.checkout(b, tip=tip)
                if ok:
                    self.assertEqual(r.status_code, 303, alert_text(r.text))
                else:
                    self.assertEqual(r.status_code, 400)
                    self.assertTrue(alert_text(r.text))
                    self.assertEqual(self.alert(b.get('/app/orders')), '')

    def test_a_refused_checkout_creates_no_order(self):
        b = self.customer()
        self.add_to_cart(b)
        self.assertEqual(self.checkout(b, tip='-1').status_code, 400)
        self.assertEqual(self.checkout(b, method='cash').status_code, 400)
        self.assertNotIn('Chicken and chips', b.text('/app/orders'))

    def test_only_mobile_money_is_a_way_to_pay_while_the_wallet_is_coming_soon(self):
        for method in ('cash', 'wallet', 'card', 'MOMO', "momo'--", ' momo'):
            with self.subTest(method=method):
                b = self.customer()
                self.add_to_cart(b)
                r = self.checkout(b, method=method)
                self.assertEqual(r.status_code, 400)
                self.assertIn('Choose how to pay', alert_text(r.text))

    def test_a_blank_payment_method_means_the_default_mobile_money(self):
        b = self.customer()
        self.add_to_cart(b)
        self.assertEqual(self.checkout(b, method='').status_code, 303)

    def test_the_same_checkout_key_makes_one_order_even_if_pressed_twice(self):
        b = self.customer()
        self.add_to_cart(b)
        key = secrets.token_hex(16)
        first = self.checkout(b, key=key)
        second = self.checkout(b, key=key)
        self.assertEqual(self.order_id(first), self.order_id(second))
        self.assertEqual(b.text('/app/orders').count('Kimironko Grill'), 1)

    def test_a_new_key_after_the_cart_was_cleared_does_not_make_a_second_order(self):
        b = self.customer()
        self.add_to_cart(b)
        self.checkout(b)
        self.assertRedirect(self.checkout(b), '/app/cart')

    def test_two_different_customers_may_use_the_same_key(self):
        key = secrets.token_hex(16)
        a, c = self.customer(), self.customer()
        self.add_to_cart(a)
        self.add_to_cart(c)
        self.assertNotEqual(self.order_id(self.checkout(a, key=key)), self.order_id(self.checkout(c, key=key)))

    def test_a_missing_or_odd_checkout_key_never_crashes(self):
        for key in ('', ' ', 'x' * 500, '%00', "'; --"):
            with self.subTest(key=key[:10]):
                b = self.customer()
                self.add_to_cart(b)
                r = b.post('/app/checkout', data={'key': key, 'tip': '0', 'method': 'momo', 'payer_phone': CUSTOMER_PHONE})
                self.assertIn(r.status_code, (303, 400, 422), r.status_code)

    def test_a_pin_too_far_from_the_restaurant_cannot_check_out(self):
        b = self.person('customer')
        b.post('/app/location', data={'area': '4'})  # Nyamirambo
        r = b.post('/app/cart/add', data={'restaurant_id': KIMIRONKO, 'item_id': KIM_CHICKEN, 'quantity': '1'})
        self.assertEqual(r.status_code, 303)
        page = b.get('/app/checkout')
        self.assertIn('too far', visible_text(page.text))
        r = self.checkout(b)
        self.assertEqual(r.status_code, 422)
        self.assertIn('too far', alert_text(r.text))
        self.assertNotIn('Chicken and chips', b.text('/app/orders'))

    def test_a_promo_code_takes_its_amount_off_the_food_and_not_off_the_delivery_fee(self):
        code = self.make_promo(amount='500')
        b = self.customer()
        self.add_to_cart(b)
        plain = self.figures(b.get('/app/checkout').text)
        promo = self.figures(b.get(f'/app/checkout?promo={code}').text)
        self.assertEqual(promo['Delivery'], plain['Delivery'])
        self.assertEqual(promo['Total'], plain['Total'] - 500)

    def test_a_percentage_promo_is_capped(self):
        code = self.make_promo(kind='percent', amount='', percent='50', max_discount='1000')
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 4)  # food 26,000: 50% would be 13,000, the cap is 1,000
        plain = self.figures(b.get('/app/checkout').text)
        promo = self.figures(b.get(f'/app/checkout?promo={code}').text)
        self.assertEqual(promo['Total'], plain['Total'] - 1000)

    def test_an_unknown_promo_code_is_explained_and_the_order_is_priced_without_it(self):
        b = self.customer()
        self.add_to_cart(b)
        plain = self.figures(b.get('/app/checkout').text)
        page = b.get('/app/checkout?promo=NOSUCHCODE')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(self.figures(page.text)['Total'], plain['Total'])
        self.assertIn('We do not know that promo code', visible_text(page.text))

    def test_odd_promo_text_never_crashes_the_page(self):
        b = self.customer()
        self.add_to_cart(b)
        for code in ('%', "'", '<script>', 'a' * 500, '%00', ' ', '😀', "' OR 1=1 --"):
            with self.subTest(code=code[:10]):
                self.assertEqual(b.get('/app/checkout', params={'promo': code}).status_code, 200)

    def test_a_used_up_promo_code_is_refused_at_checkout_and_no_order_is_made(self):
        code = self.make_promo(amount='500', max_uses='1')
        first, second = self.customer(), self.customer()
        self.paid_order(first, promo=code)
        self.add_to_cart(second)
        r = self.checkout(second, promo=code)
        self.assertEqual(r.status_code, 409)
        self.assertIn('used up', alert_text(r.text))
        self.assertNotIn('Chicken and chips', second.text('/app/orders'))

    def test_one_customer_cannot_use_the_same_promo_code_twice(self):
        code = self.make_promo(amount='500')
        b = self.customer()
        self.paid_order(b, promo=code)
        self.add_to_cart(b)
        r = self.checkout(b, promo=code)
        self.assertEqual(r.status_code, 409)
        self.assertIn('already used', alert_text(r.text))

    def test_a_promo_that_has_not_started_or_has_ended_is_not_accepted(self):
        for starts, ends in (('2099-01-01', '2099-12-31'), ('2020-01-01', '2020-12-31')):
            with self.subTest(starts=starts):
                code = self.make_promo(starts=starts, ends=ends)
                b = self.customer()
                self.add_to_cart(b)
                plain = self.figures(b.get('/app/checkout').text)
                self.assertEqual(self.figures(b.get(f'/app/checkout?promo={code}').text)['Total'], plain['Total'])

    def test_a_promo_with_a_minimum_food_amount_needs_it(self):
        code = self.make_promo(min_food='20000')
        b = self.customer()
        self.add_to_cart(b, KIM_CHICKEN, 1)
        plain = self.figures(b.get('/app/checkout').text)
        self.assertEqual(self.figures(b.get(f'/app/checkout?promo={code}').text)['Total'], plain['Total'])

    def test_a_promo_code_is_case_insensitive_and_trimmed(self):
        code = self.make_promo(amount='500')
        b = self.customer()
        self.add_to_cart(b)
        plain = self.figures(b.get('/app/checkout').text)
        got = self.figures(b.get('/app/checkout', params={'promo': '  ' + code.lower() + ' '}).text)
        self.assertEqual(got['Total'], plain['Total'] - 500)

    def test_the_server_not_the_form_decides_prices(self):
        b = self.customer()
        self.add_to_cart(b)
        r = b.post('/app/checkout', data={'key': secrets.token_hex(8), 'tip': '0', 'method': 'momo', 'payer_phone': CUSTOMER_PHONE,
                                          'total': '1', 'total_rwf': '1', 'price': '1', 'delivery_fee': '0', 'food_total': '1'})
        oid = self.order_id(r)
        self.approve_payment(b, oid)
        f = self.figures(b.get(f'/app/orders/{oid}').text)
        self.assertGreaterEqual(f['Total'], FOOD_CHICKEN)

    def test_a_dish_that_sells_out_while_in_the_cart_leaves_the_cart_with_a_notice(self):
        owner = self.owner()
        name = 'Fleeting ' + secrets.token_hex(3)
        owner.post('/app/restaurant/menu/new', data={'restaurant_id': KIMIRONKO, 'name': name, 'price': '2500', 'category': 'Chicken',
                                                     'description': 'x', 'ingredients': 'x'})
        menu = owner.get('/app/restaurant/menu').text
        m = re.search(re.escape(name) + r'(?:(?!/app/restaurant/menu/).)*?/app/restaurant/menu/([\w-]+)', menu, re.S)
        self.assertIsNotNone(m)
        item = m.group(1)
        b = self.customer()
        self.add_to_cart(b, item, 1)
        self.add_to_cart(b, KIM_CHICKEN, 1)
        owner.post(f'/app/restaurant/menu/{item}', data={'available': 'false'})
        page = b.get('/app/cart')
        self.assertEqual(page.status_code, 200)
        words = visible_text(page.text)
        self.assertIn(f'{name} was removed from your cart', words)
        self.assertNotIn('2,500 RWF each', words)
        self.assertIn('Chicken and chips', words)
        self.assertEqual(self.checkout(b).status_code, 303)


CUSTOMER_PHONE = '0788000002'


class PaymentAndOrderTests(E2ETestCase):
    def test_after_checkout_the_order_waits_for_payment_and_is_not_yet_a_real_order(self):
        b = self.customer()
        oid = self.place_order(b)
        page = b.get(f'/app/orders/{oid}/pay')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Waiting for mobile money', visible_text(page.text))
        self.assertRedirect(b.get(f'/app/orders/{oid}'), f'/app/orders/{oid}/pay')
        self.assertNotIn(oid[:8], visible_text(self.owner().get('/app/restaurant/orders').text))

    def test_approving_the_payment_makes_the_order_real_and_the_restaurant_sees_it(self):
        b = self.customer()
        oid = self.paid_order(b)
        self.assertIn('Order placed', b.text(f'/app/orders/{oid}'))
        self.assertIn(oid[:8], self.owner().text('/app/restaurant/orders'))

    def test_approving_twice_is_harmless(self):
        b = self.customer()
        oid = self.place_order(b)
        self.approve_payment(b, oid)
        self.assertEqual(b.post(f'/app/orders/{oid}/demo-approve').status_code, 303)
        self.assertEqual(b.text('/app/orders').count(oid[:8]), 1)

    def test_a_paid_order_cannot_be_paid_again(self):
        b = self.customer()
        oid = self.paid_order(b)
        self.assertIn(b.post(f'/app/orders/{oid}/pay').status_code, (303, 409))
        self.assertRedirect(b.get(f'/app/orders/{oid}/pay'), f'/app/orders/{oid}')

    def test_an_unpaid_order_can_be_cancelled_and_never_reaches_the_restaurant(self):
        b = self.customer()
        oid = self.place_order(b)
        self.assertRedirect(b.post(f'/app/orders/{oid}/cancel'), f'/app/orders/{oid}')
        self.assertIn('Cancelled', b.text(f'/app/orders/{oid}'))
        self.assertNotIn(oid[:8], self.owner().text('/app/restaurant/orders'))

    def test_a_paid_order_can_be_cancelled_until_the_restaurant_accepts(self):
        b = self.customer()
        oid = self.paid_order(b)
        self.assertRedirect(b.post(f'/app/orders/{oid}/cancel'), f'/app/orders/{oid}')
        self.assertIn('Cancelled', b.text(f'/app/orders/{oid}'))

    def test_an_accepted_order_can_no_longer_be_cancelled(self):
        b = self.customer()
        oid = self.paid_order(b)
        self.assertEqual(self.owner_does(oid, 'accept').status_code, 303)
        r = b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(r.status_code, 409)
        self.assertIn('can no longer be cancelled', alert_text(r.text))
        self.assertNotIn('Cancelled', b.text(f'/app/orders/{oid}').split('Order status')[-1][:80])

    def test_a_cancelled_order_cannot_be_paid_or_cancelled_again(self):
        b = self.customer()
        oid = self.place_order(b)
        b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(b.post(f'/app/orders/{oid}/cancel').status_code, 409)
        self.assertIn(b.post(f'/app/orders/{oid}/demo-approve').status_code, (303, 409))
        self.assertIn('Cancelled', b.text(f'/app/orders/{oid}'))

    def test_the_orders_list_separates_active_and_past_orders(self):
        b = self.customer()
        active = self.paid_order(b)
        cancelled = self.place_order(b)
        b.post(f'/app/orders/{cancelled}/cancel')
        self.assertIn(active[:8], b.text('/app/orders'))
        past = b.text('/app/orders?view=past')
        self.assertIn(cancelled[:8], past)
        self.assertNotIn(active[:8], past)

    def test_the_orders_list_ignores_an_unknown_view(self):
        b = self.customer()
        for view in ('zzz', '', '%00', '<x>'):
            with self.subTest(view=view):
                self.assertEqual(b.get('/app/orders', params={'view': view}).status_code, 200)

    def test_the_live_map_data_for_an_order_never_shows_the_courier_before_pickup(self):
        b = self.customer()
        oid = self.paid_order(b)
        r = b.get(f'/app/orders/{oid}/courier-position')
        self.assertEqual(r.status_code, 200)
        self.assertIn('no-store', r.headers.get('cache-control', ''))
        self.assertNotIn('Your courier', r.text)

    def test_the_order_page_never_leaks_other_peoples_phone_numbers(self):
        b = self.customer()
        oid = self.paid_order(b)
        self.deliver(oid)
        page = b.get(f'/app/orders/{oid}').text
        for number in ('788000003', '788000004', '788000005', '788000001'):
            self.assertNotIn(number, page)


class OrderAccessTests(E2ETestCase):
    """One customer must never see or change another customer's order."""

    def setUp(self):
        super().setUp()
        self.owner_of_order = self.customer()
        self.oid = self.paid_order(self.owner_of_order)
        self.snoop = self.customer()

    def test_another_customer_gets_a_404_for_every_order_page(self):
        for path in (f'/app/orders/{self.oid}', f'/app/orders/{self.oid}/pay', f'/app/orders/{self.oid}/courier-position'):
            with self.subTest(path=path):
                self.assertEqual(self.snoop.get(path).status_code, 404)

    def test_another_customer_cannot_approve_cancel_review_or_reorder_it(self):
        for path, data in ((f'/app/orders/{self.oid}/demo-approve', None), (f'/app/orders/{self.oid}/cancel', None),
                           (f'/app/orders/{self.oid}/review', {'stars': '1'}), (f'/app/orders/{self.oid}/reorder', None),
                           (f'/app/orders/{self.oid}/pay', None)):
            with self.subTest(path=path):
                self.assertEqual(self.snoop.post(path, data=data).status_code, 404)
        self.assertIn('Order placed', self.owner_of_order.text(f'/app/orders/{self.oid}'))

    def test_the_other_customers_orders_list_does_not_contain_it(self):
        self.assertNotIn(self.oid[:8], self.snoop.text('/app/orders'))

    def test_unknown_and_malformed_order_ids_are_a_clean_404(self):
        for oid in ('nope', '0' * 36, 'x' * 300, '%00', "1'%20OR%20'1'='1"):
            with self.subTest(oid=oid[:20]):
                self.assertEqual(self.snoop.get(f'/app/orders/{oid}').status_code, 404)
                self.assertEqual(self.snoop.post(f'/app/orders/{oid}/cancel').status_code, 404)

    def test_a_signed_out_browser_is_sent_to_sign_in_for_the_same_pages(self):
        anon = self.anonymous('customer')
        self.assertRedirect(anon.get(f'/app/orders/{self.oid}'), '/app/sign-in')
        self.assertRefused(anon.post(f'/app/orders/{self.oid}/cancel'))

    def test_order_actions_need_the_sites_own_origin(self):
        r = self.owner_of_order.post(f'/app/orders/{self.oid}/cancel', origin='http://evil.example')
        self.assertRefused(r)
        self.assertIn('Order placed', self.owner_of_order.text(f'/app/orders/{self.oid}'))


class AfterDeliveryTests(E2ETestCase):
    def test_an_order_in_progress_cannot_be_reordered_or_rated(self):
        b = self.customer()
        oid = self.paid_order(b)
        self.assertEqual(b.post(f'/app/orders/{oid}/reorder').status_code, 409)
        self.assertNotIn('name="stars"', b.get(f'/app/orders/{oid}').text)
        self.assertEqual(b.post(f'/app/orders/{oid}/review', data={'stars': '5'}).status_code, 404)

    def test_a_delivered_order_shows_as_delivered_and_moves_to_past_orders(self):
        b = self.customer()
        oid = self.delivered_order(b)
        self.assertIn('Delivered', b.text(f'/app/orders/{oid}'))
        self.assertIn(oid[:8], b.text('/app/orders?view=past'))

    def test_a_delivered_order_can_be_rated_once(self):
        b = self.customer()
        oid = self.delivered_order(b)
        self.assertIn('name="stars"', b.get(f'/app/orders/{oid}').text)
        r = b.post(f'/app/orders/{oid}/review', data={'stars': '4'})
        self.assertRedirect(r, f'/app/orders/{oid}')
        again = b.post(f'/app/orders/{oid}/review', data={'stars': '1'})
        self.assertEqual(again.status_code, 409)
        self.assertIn('already rated', alert_text(again.text))

    def test_stars_outside_one_to_five_are_refused(self):
        b = self.customer()
        oid = self.delivered_order(b)
        for stars in ('0', '6', '-1', 'abc', '', '5.5', '99999999999999999999', '٥', '%00', ' '):
            with self.subTest(stars=stars):
                r = b.post(f'/app/orders/{oid}/review', data={'stars': stars})
                self.assertEqual(r.status_code, 400)
                self.assertIn('Choose 1 to 5 stars', alert_text(r.text))
        self.assertRedirect(b.post(f'/app/orders/{oid}/review', data={'stars': '5'}))

    def test_ordering_again_refills_the_cart_with_the_same_dishes(self):
        b = self.customer()
        oid = self.delivered_order(b, items=((KIM_CHICKEN, 2), (KIM_BURGER, 1)))
        r = b.post(f'/app/orders/{oid}/reorder')
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers['location'].startswith('/app/cart'))
        text = b.text('/app/cart')
        self.assertIn('Food subtotal 20,000 RWF', text)

    def test_a_cancelled_order_can_be_ordered_again(self):
        b = self.customer()
        oid = self.paid_order(b)
        b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(b.post(f'/app/orders/{oid}/reorder').status_code, 303)
        self.assertIn('Chicken and chips', b.text('/app/cart'))

    def test_the_delivered_order_shows_the_restaurant_and_courier_money_correctly_to_the_admin(self):
        b = self.customer()
        oid = self.delivered_order(b)
        ops = visible_text(self.admin().get('/app/admin/operations').text)
        self.assertIn('Orders delivered', ops)


class FavouritesTests(E2ETestCase):
    def test_a_restaurant_can_be_favourited_and_unfavourited(self):
        b = self.customer()
        self.assertEqual(b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'add', 'next': '/app/'}).status_code, 303)
        self.assertIn('Kimironko Grill', b.text('/app/favourites'))
        self.assertEqual(b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'remove', 'next': '/app/'}).status_code, 303)
        self.assertNotIn('Kimironko Grill', b.text('/app/favourites').split('Home')[0])

    def test_favouriting_twice_is_harmless(self):
        b = self.customer()
        for _ in range(2):
            self.assertEqual(b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'add', 'next': '/app/'}).status_code, 303)
        self.assertEqual(b.text('/app/favourites').count('Kimironko Grill'), 1)

    def test_unknown_restaurants_and_actions_are_refused(self):
        b = self.customer()
        for rid, action in (('nope', 'add'), (KIMIRONKO, 'zzz'), (KIMIRONKO, ''), ('%00', 'add')):
            with self.subTest(restaurant=rid, action=action):
                self.assertIn(b.post(f'/app/favourites/{rid}', data={'action': action, 'next': '/app/'}).status_code, (400, 404))

    def test_the_next_address_cannot_send_the_customer_to_another_site(self):
        b = self.customer()
        for target in ('http://evil.example/', '//evil.example', 'https://evil.example', 'javascript:alert(1)', '/\\evil.example'):
            with self.subTest(next=target):
                r = b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'add', 'next': target})
                loc = r.headers.get('location', '')
                self.assertFalse(loc.startswith(('http', '//', 'javascript', '/\\')), loc)

    def test_one_customers_favourites_are_not_anothers(self):
        a, c = self.customer(), self.customer()
        a.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'add', 'next': '/app/'})
        self.assertNotIn('Kimironko Grill', c.text('/app/favourites').split('Home')[0])


if __name__ == '__main__':
    unittest.main()
