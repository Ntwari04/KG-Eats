"""End to end, restaurant and courier sites: sign-up and approval, the order board, the menu, going online, claiming,
picking up and delivering, tracking and earnings. Real sites, real HTTP (see e2e_harness.py); each area has positive
cases and negative ones (wrong person, wrong state, bad input), and nothing may answer with a 500.
"""
import re
import secrets
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_harness import (E2ETestCase, IMIZI, IMIZI_ISOMBE, KIM_BURGER, KIM_CHICKEN, KIMIRONKO, alert_text,  # noqa: E402
                         png_bytes, visible_text)

PNG = png_bytes()
HTML = b'<html><script>alert(1)</script></html>'
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


# --------------------------------------------------------------------------------------------------
# restaurant
# --------------------------------------------------------------------------------------------------
class RestaurantAccessTests(E2ETestCase):
    def test_a_stranger_is_sent_to_sign_in_from_every_restaurant_page(self):
        anon = self.anonymous('restaurant')
        for path in ('/app/restaurant/dashboard', '/app/restaurant/orders', '/app/restaurant/menu', '/app/restaurant/payouts',
                     '/app/restaurant/reviews', '/app/restaurant/location', '/app/restaurant/notifications'):
            with self.subTest(path=path):
                self.assertRedirect(anon.get(path), '/app/sign-in')

    def test_an_owner_opens_every_restaurant_page(self):
        owner = self.owner()
        for path in ('/app/restaurant/dashboard', '/app/restaurant/orders', '/app/restaurant/menu', '/app/restaurant/payouts',
                     '/app/restaurant/reviews', '/app/restaurant/location', '/app/restaurant/notifications'):
            with self.subTest(path=path):
                r = owner.get(path)
                self.assertEqual(r.status_code, 200)
                self.assertIn('Kimironko Grill', visible_text(r.text))

    def test_a_plain_customer_on_the_restaurant_site_cannot_use_the_kitchen_pages(self):
        b = self.person('restaurant')
        for path in ('/app/restaurant/orders', '/app/restaurant/menu', '/app/restaurant/dashboard', '/app/restaurant/payouts'):
            with self.subTest(path=path):
                r = b.get(path)
                self.assertIn(r.status_code, (302, 303, 307, 403, 404), r.status_code)
                if r.status_code in (302, 303, 307):
                    self.assertIn(r.headers['location'], ('/app/restaurant/apply', '/app/sign-in'))

    def test_a_plain_customer_cannot_change_the_menu_or_act_on_orders(self):
        b = self.person('restaurant')
        owner_order = self.paid_order(self.customer())
        for path, data in (('/app/restaurant/menu/new', {'restaurant_id': KIMIRONKO, 'name': 'Hack', 'price': '1000', 'category': 'x',
                                                         'description': '', 'ingredients': ''}),
                           (f'/app/restaurant/menu/{KIM_CHICKEN}', {'price': '100'}),
                           (f'/app/restaurant/orders/{owner_order}/accept', None),
                           (f'/app/restaurant/{KIMIRONKO}/prep-time', {'minutes': '5'})):
            with self.subTest(path=path):
                self.assertIn(b.post(path, data=data).status_code, (302, 303, 307, 403, 404))
        self.assertNotIn('Hack', self.customer().text(f'/app/restaurants/{KIMIRONKO}'))
        self.assertIn('6,500 RWF', self.customer().text(f'/app/restaurants/{KIMIRONKO}'))

    def test_the_customer_site_has_no_restaurant_pages_at_all(self):
        b = self.customer()
        for path in ('/app/restaurant/orders', '/app/restaurant/menu', '/app/courier/offers', '/app/admin/operations'):
            with self.subTest(path=path):
                self.assertEqual(b.get(path).status_code, 404)

    def test_restaurant_forms_need_the_sites_own_origin(self):
        r = self.owner().post(f'/app/restaurant/{KIMIRONKO}/prep-time', data={'minutes': '30'}, origin='http://evil.example')
        self.assertRefused(r)


class OrderBoardTests(E2ETestCase):
    def test_an_unpaid_order_is_not_on_the_board_and_a_paid_one_is(self):
        b = self.customer()
        unpaid = self.place_order(b)
        paid = self.paid_order(b)
        board = self.owner().text('/app/restaurant/orders')
        self.assertNotIn(unpaid[:8], board)
        self.assertIn(paid[:8], board)

    def test_the_board_shows_the_dishes_and_the_commission(self):
        b = self.customer()
        oid = self.paid_order(b, items=((KIM_CHICKEN, 2),))
        board = self.owner().text('/app/restaurant/orders')
        self.assertIn(oid[:8], board)
        self.assertIn('Chicken and chips', board)
        self.assertIn('13,000 RWF', board)
        self.assertIn('ommission', board)

    def test_the_whole_kitchen_flow_works_in_order(self):
        b = self.customer()
        oid = self.paid_order(b)
        for action, shown in (('accept', 'Restaurant accepted'), ('preparing', 'Being prepared'), ('ready', 'On the way')):
            r = self.owner_does(oid, action)
            self.assertRedirect(r, '/app/restaurant/orders')
        self.assertIn(oid[:8], b.text('/app/orders'))

    def test_steps_cannot_be_skipped_or_repeated(self):
        b = self.customer()
        oid = self.paid_order(b)
        for action in ('preparing', 'ready'):
            with self.subTest(early=action):
                r = self.owner_does(oid, action)
                self.assertEqual(r.status_code, 409)
                self.assertIn('cannot move that way', alert_text(r.text))
        self.assertRedirect(self.owner_does(oid, 'accept'))
        self.assertEqual(self.owner_does(oid, 'accept').status_code, 409)
        self.assertEqual(self.owner_does(oid, 'ready').status_code, 409)
        self.assertRedirect(self.owner_does(oid, 'preparing'))
        self.assertEqual(self.owner_does(oid, 'preparing').status_code, 409)

    def test_rejecting_a_new_order_cancels_it_for_the_customer(self):
        b = self.customer()
        oid = self.paid_order(b)
        self.assertRedirect(self.owner_does(oid, 'reject'))
        self.assertIn('Cancelled', b.text(f'/app/orders/{oid}'))
        self.assertEqual(self.owner_does(oid, 'accept').status_code, 409)

    def test_an_order_that_is_already_being_prepared_cannot_be_rejected(self):
        b = self.customer()
        oid = self.paid_order(b)
        self.owner_does(oid, 'accept')
        self.assertEqual(self.owner_does(oid, 'reject').status_code, 409)

    def test_a_cancelled_order_cannot_be_accepted(self):
        b = self.customer()
        oid = self.paid_order(b)
        b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(self.owner_does(oid, 'accept').status_code, 409)

    def test_unknown_actions_and_orders_are_a_clean_404_or_405(self):
        owner = self.owner()
        oid = self.paid_order(self.customer())
        for action in ('delivered', 'picked-up', 'cancel', 'zzz', '%00'):
            with self.subTest(action=action):
                self.assertIn(owner.post(f'/app/restaurant/orders/{oid}/{action}').status_code, (404, 405))
        for bad in ('nope', '0' * 36, 'x' * 300, '%00'):
            with self.subTest(order=bad[:10]):
                self.assertEqual(owner.post(f'/app/restaurant/orders/{bad}/accept').status_code, 404)

    def test_another_restaurant_cannot_see_or_move_this_order(self):
        oid = self.paid_order(self.customer())
        other = self.owner(IMIZI)
        self.assertNotIn(oid[:8], other.text('/app/restaurant/orders'))
        self.assertEqual(other.post(f'/app/restaurant/orders/{oid}/accept').status_code, 404)
        self.assertEqual(other.get(f'/app/restaurant/orders/{oid}/courier').status_code, 404)
        self.assertEqual(other.get(f'/app/restaurant/orders/{oid}/courier-position').status_code, 404)

    def test_an_order_from_one_restaurant_does_not_reach_another(self):
        b = self.person('customer')
        b.post('/app/location', data={'area': '1'})  # Remera, next to Imizi Kitchen
        oid = self.paid_order(b, items=((IMIZI_ISOMBE, 1),), restaurant=IMIZI)
        self.assertIn(oid[:8], self.owner(IMIZI).text('/app/restaurant/orders'))
        self.assertNotIn(oid[:8], self.owner(KIMIRONKO).text('/app/restaurant/orders'))

    def test_the_kitchen_never_sees_the_customers_phone_or_exact_door(self):
        b = self.customer()
        oid = self.paid_order(b, landmark='Green gate by the school')
        self.make_ready(oid)
        self.courier_claims(oid)
        for path in ('/app/restaurant/orders', f'/app/restaurant/orders/{oid}/courier'):
            words = self.owner().get(path).text
            self.assertNotIn(b.phone[1:], words)
            self.assertNotIn('Green gate by the school', words)
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')


class MenuTests(E2ETestCase):
    def test_a_new_dish_appears_on_the_menu_and_to_customers(self):
        owner = self.owner()
        name = 'Menu ' + secrets.token_hex(3)
        item = self.create_dish(owner, KIMIRONKO, name, price='4500', category='Snacks')
        self.assertIn(name, owner.text('/app/restaurant/menu'))
        page = self.customer().text(f'/app/restaurants/{KIMIRONKO}')
        self.assertIn(name, page)
        self.assertIn('4,500 RWF', page)
        self.assertEqual(self.customer().get(f'/app/restaurants/{KIMIRONKO}/dishes/{item}').status_code, 200)

    def test_bad_dish_prices_are_refused_and_nothing_is_added(self):
        owner = self.owner()
        for price in ('', 'abc', '-5', '450', '499', '4550', '1000100', '1e3', '12.5', '99999999999999', '\u0664\u0665\u0660\u0660', ' '):
            with self.subTest(price=price):
                name = 'Bad ' + secrets.token_hex(3)
                r = owner.post('/app/restaurant/menu/new', data={'restaurant_id': KIMIRONKO, 'name': name, 'price': price,
                                                                  'category': 'Chicken', 'description': 'x', 'ingredients': 'x'})
                self.assertEqual(r.status_code, 400, price)
                self.assertTrue(alert_text(r.text) or 'role="alert"' in r.text)
                self.assertNotIn(name, self.customer().text(f'/app/restaurants/{KIMIRONKO}'))

    def test_the_price_limits_are_inclusive(self):
        owner = self.owner()
        for price in ('500', '1000000'):
            with self.subTest(price=price):
                self.create_dish(owner, KIMIRONKO, price=price)

    def test_bad_dish_names_and_categories_are_refused(self):
        owner = self.owner()
        for name, category in (('', 'Chicken'), (' ', 'Chicken'), ('x' * 400, 'Chicken'), ('Good dish', ''), ('Good dish', 'c' * 200)):
            with self.subTest(name=name[:10], category=category[:10]):
                r = owner.post('/app/restaurant/menu/new', data={'restaurant_id': KIMIRONKO, 'name': name, 'price': '2000',
                                                                  'category': category, 'description': '', 'ingredients': ''})
                self.assertEqual(r.status_code, 400)

    def test_markup_in_a_dish_name_is_shown_as_text_everywhere(self):
        owner = self.owner()
        name = '<b>Bold</b> ' + secrets.token_hex(2)
        self.create_dish(owner, KIMIRONKO, name)
        for page in (owner.get('/app/restaurant/menu').text, self.customer().get(f'/app/restaurants/{KIMIRONKO}').text):
            self.assertNotIn('<b>Bold</b>', page)
            self.assertIn('&lt;b&gt;Bold&lt;/b&gt;', page)

    def test_a_dish_cannot_be_added_to_somebody_elses_restaurant(self):
        owner = self.owner(IMIZI)
        r = owner.post('/app/restaurant/menu/new', data={'restaurant_id': KIMIRONKO, 'name': 'Steal', 'price': '2000',
                                                          'category': 'Chicken', 'description': '', 'ingredients': ''})
        self.assertEqual(r.status_code, 404)
        r = owner.post('/app/restaurant/menu/new', data={'restaurant_id': 'nope', 'name': 'Steal', 'price': '2000',
                                                          'category': 'Chicken', 'description': '', 'ingredients': ''})
        self.assertEqual(r.status_code, 404)

    def test_the_price_can_be_changed_and_customers_pay_the_new_price(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO, price='3000')
        self.assertRedirect(owner.post(f'/app/restaurant/menu/{item}', data={'price': '3500'}))
        c = self.customer()
        self.add_to_cart(c, item, 2)
        self.assertIn('Food subtotal 7,000 RWF', c.text('/app/cart'))

    def test_bad_price_changes_are_refused_and_the_old_price_stays(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO, price='3000')
        for price in ('abc', '-1', '450', '1000100', '1.5', '99999999999999'):
            with self.subTest(price=price):
                self.assertEqual(owner.post(f'/app/restaurant/menu/{item}', data={'price': price}).status_code, 400)
        c = self.customer()
        self.add_to_cart(c, item, 1)
        self.assertIn('Food subtotal 3,000 RWF', c.text('/app/cart'))

    def test_a_price_change_does_not_change_an_order_already_placed(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO, price='3000')
        c = self.customer()
        oid = self.paid_order(c, items=((item, 1),))
        owner.post(f'/app/restaurant/menu/{item}', data={'price': '9000'})
        words = c.text(f'/app/orders/{oid}')
        self.assertIn('1 × ', words)
        self.assertIn('3,000 RWF', words)
        self.assertNotIn('9,000 RWF', words)

    def test_the_sold_out_switch_hides_a_dish_from_ordering_and_back_again(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        c = self.customer()
        self.assertEqual(owner.post(f'/app/restaurant/menu/{item}', data={'available': 'false'}).status_code, 303)
        self.assertEqual(c.post('/app/cart/add', data={'restaurant_id': KIMIRONKO, 'item_id': item, 'quantity': '1'}).status_code, 409)
        self.assertEqual(owner.post(f'/app/restaurant/menu/{item}', data={'available': 'true'}).status_code, 303)
        self.assertEqual(c.post('/app/cart/add', data={'restaurant_id': KIMIRONKO, 'item_id': item, 'quantity': '1'}).status_code, 303)

    def test_an_availability_value_that_is_not_true_or_false_is_refused(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        for value in ('maybe', 'TRUE', '1', 'on', 'yes', 'false '):
            with self.subTest(value=value):
                self.assertEqual(owner.post(f'/app/restaurant/menu/{item}', data={'available': value}).status_code, 400)

    def test_another_restaurant_cannot_change_a_dish(self):
        item = self.create_dish(self.owner(), KIMIRONKO)
        other = self.owner(IMIZI)
        for path, data in ((f'/app/restaurant/menu/{item}', {'price': '700'}), (f'/app/restaurant/menu/{item}/details', {'description': 'x'}),
                           (f'/app/restaurant/menu/{item}/photo/remove', None)):
            with self.subTest(path=path):
                self.assertEqual(other.post(path, data=data).status_code, 404)
        self.assertEqual(other.post(f'/app/restaurant/menu/{item}/photo', files={'photo': ('p.png', PNG, 'image/png')}).status_code, 404)

    def test_unknown_dish_ids_are_a_clean_404(self):
        owner = self.owner()
        for item in ('nope', '0' * 36, 'x' * 300, '%00'):
            with self.subTest(item=item[:10]):
                self.assertEqual(owner.post(f'/app/restaurant/menu/{item}', data={'price': '1000'}).status_code, 404)

    def test_a_dish_can_get_a_new_description_ingredients_and_category(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        r = owner.post(f'/app/restaurant/menu/{item}/details', data={'description': 'Fresh and hot', 'ingredients': 'Chicken, Salt', 'category': 'Grill'})
        self.assertRedirect(r, '/app/restaurant/menu')
        page = self.customer().text(f'/app/restaurants/{KIMIRONKO}/dishes/{item}')
        self.assertIn('Fresh and hot', page)

    def test_oversized_dish_details_are_refused(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        self.assertEqual(owner.post(f'/app/restaurant/menu/{item}/details', data={'description': 'd' * 20000, 'ingredients': ''}).status_code, 400)

    def test_a_dish_photo_can_be_uploaded_shown_and_removed(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        r = owner.post(f'/app/restaurant/menu/{item}/photo', files={'photo': ('dish.png', PNG, 'image/png')})
        self.assertRedirect(r)
        shown = re.search(r'/app/dish-photos/([\w-]+)', self.customer().get(f'/app/restaurants/{KIMIRONKO}').text)
        self.assertIsNotNone(shown, 'the photo is not on the restaurant page')
        photo = self.customer().get(f'/app/dish-photos/{shown.group(1)}')
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.headers['content-type'], 'image/jpeg')  # shrunk and re-saved as a JPEG on upload
        self.assertEqual(photo.headers.get('x-content-type-options'), 'nosniff')
        self.assertRedirect(owner.post(f'/app/restaurant/menu/{item}/photo/remove'))

    def test_files_that_are_not_photos_are_refused(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        for filename, content, kind in (('x.html', HTML, 'text/html'), ('x.svg', SVG, 'image/svg+xml'),
                                        ('x.png', b'not an image at all', 'image/png'), ('x.exe', b'MZ' + b'\x00' * 100, 'application/octet-stream'),
                                        ('x.png', b'', 'image/png')):
            with self.subTest(filename=filename, size=len(content)):
                r = owner.post(f'/app/restaurant/menu/{item}/photo', files={'photo': (filename, content, kind)})
                self.assertIn(r.status_code, (400, 415))

    def test_a_photo_over_the_size_limit_is_refused(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        big = PNG + b'\x00' * 8_100_000  # over the 8 MB upload cap (config/menu.json photo_max_bytes)
        self.assertEqual(owner.post(f'/app/restaurant/menu/{item}/photo', files={'photo': ('big.png', big, 'image/png')}).status_code, 413)

    def test_no_file_at_all_is_a_clean_refusal(self):
        owner = self.owner()
        item = self.create_dish(owner, KIMIRONKO)
        self.assertIn(owner.post(f'/app/restaurant/menu/{item}/photo', data={}).status_code, (400, 422))

    def test_an_unknown_photo_id_is_a_404(self):
        for pid in ('nope', '0' * 36, '%00'):
            with self.subTest(pid=pid):
                self.assertEqual(self.customer().get(f'/app/dish-photos/{pid}').status_code, 404)

    def test_the_prep_time_can_be_set_within_limits(self):
        owner = self.owner()
        for minutes in ('5', '180', '25'):
            with self.subTest(minutes=minutes):
                self.assertRedirect(owner.post(f'/app/restaurant/{KIMIRONKO}/prep-time', data={'minutes': minutes}))
        shopper = self.customer()
        self.add_to_cart(shopper)
        self.assertIn('25 min', shopper.text('/app/cart'))

    def test_prep_times_outside_the_limits_are_refused(self):
        owner = self.owner()
        for minutes in ('0', '4', '181', '-5', 'abc', '', '1.5', '99999', '\u0662\u0665'):
            with self.subTest(minutes=minutes):
                self.assertEqual(owner.post(f'/app/restaurant/{KIMIRONKO}/prep-time', data={'minutes': minutes}).status_code, 400)
        self.assertEqual(self.owner(IMIZI).post(f'/app/restaurant/{KIMIRONKO}/prep-time', data={'minutes': '30'}).status_code, 404)
        self.owner().post(f'/app/restaurant/{KIMIRONKO}/prep-time', data={'minutes': '25'})

    def test_the_restaurant_location_can_be_changed_and_bad_ones_are_refused(self):
        owner = self.owner()
        for data in ({'area': '0'}, {'lat': '-1.9490', 'lng': '30.1260'}):
            with self.subTest(data=data):
                self.assertRedirect(owner.post('/app/restaurant/location', data={'restaurant_id': KIMIRONKO, **data}))
        for data in ({'area': '99'}, {'lat': 'x', 'lng': 'y'}, {'lat': '95', 'lng': '30'}, {}):
            with self.subTest(bad=data):
                self.assertEqual(owner.post('/app/restaurant/location', data={'restaurant_id': KIMIRONKO, **data}).status_code, 400)
        self.assertEqual(self.owner(IMIZI).post('/app/restaurant/location', data={'restaurant_id': KIMIRONKO, 'area': '0'}).status_code, 404)


class RestaurantSignUpTests(E2ETestCase):
    def test_a_new_customer_can_apply_and_sees_that_the_application_is_waiting(self):
        b, r, name = self.apply_as_restaurant()
        self.assertRedirect(r, '/app/restaurant/apply')
        self.assertTrue(re.search(r'(pending|review|checking|waiting)', b.text('/app/restaurant/apply'), re.I))

    def test_the_admin_approves_with_a_commission_and_the_owner_gets_a_working_kitchen(self):
        b, rid, name = self.approved_restaurant(commission='10')
        self.assertEqual(b.get('/app/restaurant/orders').status_code, 200)
        self.assertIn(name, b.text('/app/restaurant/dashboard'))
        self.assertTrue(rid)

    def test_a_new_restaurant_can_add_a_dish_and_receive_and_serve_an_order(self):
        owner, rid, name = self.approved_restaurant(commission='10')
        item = self.create_dish(owner, rid, price='5000')
        c = self.customer()
        oid = self.paid_order(c, items=((item, 2),), restaurant=rid)
        self.assertIn(oid[:8], owner.text('/app/restaurant/orders'))
        self.assertNotIn(oid[:8], self.owner().text('/app/restaurant/orders'))
        self.assertRedirect(owner.post(f'/app/restaurant/orders/{oid}/accept'))

    def test_the_commission_rate_set_at_approval_is_what_the_order_card_shows(self):
        owner, rid, name = self.approved_restaurant(commission='20')
        item = self.create_dish(owner, rid, price='10000')
        oid = self.paid_order(self.customer(), items=((item, 1),), restaurant=rid)
        board = owner.text('/app/restaurant/orders')
        self.assertIn('2,000 RWF', board)  # 20% of 10,000
        self.assertIn('8,000 RWF', board)

    def test_a_pending_applicant_cannot_use_the_kitchen(self):
        b, r, name = self.apply_as_restaurant()
        self.assertIn(b.get('/app/restaurant/orders').status_code, (302, 303, 307, 403, 404))

    def test_applying_twice_is_refused(self):
        b, r, name = self.apply_as_restaurant()
        again = b.post('/app/restaurant/apply', data={'restaurant_name': 'Second Cafe', 'owner_name': 'Second Owner', 'payout_phone': b.phone,
                                                       'area': '0', 'lat': '', 'lng': ''})
        self.assertEqual(again.status_code, 409)

    def test_bad_applications_are_refused(self):
        for form in ({'restaurant_name': ''}, {'restaurant_name': 'x' * 300}, {'owner_name': ''}, {'payout_phone': ''},
                     {'payout_phone': 'abc'}, {'payout_phone': '0711111111'}, {'area': ''}, {'area': '99'}, {'area': 'abc'},
                     {'area': 'here'}, {'area': '', 'lat': 'x', 'lng': 'y'}):
            with self.subTest(form=form):
                b, r, name = self.apply_as_restaurant(**form)
                self.assertEqual(r.status_code, 400, form)
                self.assertTrue(alert_text(r.text))

    def test_the_admin_can_reject_with_a_reason_and_the_applicant_sees_it(self):
        b, r, name = self.apply_as_restaurant()
        uid = self.restaurant_user_id_of(name)
        self.assertRedirect(self.admin().post(f'/app/admin/restaurants/{uid}/reject', data={'reason': 'Photos are unclear'}))
        self.assertIn('Photos are unclear', b.text('/app/restaurant/apply'))
        self.assertIn(b.get('/app/restaurant/orders').status_code, (302, 303, 307, 403, 404))

    def test_a_rejection_needs_a_reason(self):
        b, r, name = self.apply_as_restaurant()
        uid = self.restaurant_user_id_of(name)
        for reason in ('', ' ', 'x' * 2000):
            with self.subTest(reason=reason[:5]):
                self.assertEqual(self.admin().post(f'/app/admin/restaurants/{uid}/reject', data={'reason': reason}).status_code, 400)

    def test_the_commission_must_be_a_sensible_percentage(self):
        b, r, name = self.apply_as_restaurant()
        uid = self.restaurant_user_id_of(name)
        for commission in ('', '-1', '51', '100', 'abc', '12.5.5', '1e1', '9' * 30):
            with self.subTest(commission=commission):
                self.assertEqual(self.admin().post(f'/app/admin/restaurants/{uid}/approve', data={'commission': commission}).status_code, 400)

    def test_commission_boundaries_zero_and_fifty_are_accepted(self):
        for commission in ('0', '50'):
            with self.subTest(commission=commission):
                self.approved_restaurant(commission=commission)

    def test_an_approved_or_unknown_application_cannot_be_decided_again(self):
        b, r, name = self.apply_as_restaurant()
        uid = self.restaurant_user_id_of(name)  # taken before approval: approved rows have no decision links
        self.assertRedirect(self.admin().post(f'/app/admin/restaurants/{uid}/approve', data={'commission': '10'}))
        self.assertIn(self.admin().post(f'/app/admin/restaurants/{uid}/approve', data={'commission': '10'}).status_code, (404, 409))
        self.assertIn(self.admin().post(f'/app/admin/restaurants/{uid}/reject', data={'reason': 'too late'}).status_code, (404, 409))
        for bad in ('nope', '0' * 36, '%00'):
            self.assertEqual(self.admin().post(f'/app/admin/restaurants/{bad}/approve', data={'commission': '10'}).status_code, 404)

    def test_markup_in_the_restaurant_name_is_shown_as_text_to_the_admin(self):
        name = '<i>Tag</i> ' + secrets.token_hex(2)
        b, r, name = self.apply_as_restaurant(name=name)
        self.assertEqual(r.status_code, 303)
        page = self.admin().get('/app/admin/restaurants').text
        self.assertNotIn('<i>Tag</i>', page)
        self.assertIn('&lt;i&gt;Tag&lt;/i&gt;', page)
        self.admin().post(f'/app/admin/restaurants/{self.restaurant_user_id_of(name)}/reject', data={'reason': 'test'})

    def test_only_the_admin_can_decide(self):
        b, r, name = self.apply_as_restaurant()
        uid = self.restaurant_user_id_of(name)
        for site, browser in (('customer', self.customer()), ('restaurant', self.owner()), ('courier', self.courier())):
            with self.subTest(site=site):
                self.assertEqual(browser.post(f'/app/admin/restaurants/{uid}/approve', data={'commission': '10'}).status_code, 404)
        self.admin().post(f'/app/admin/restaurants/{uid}/reject', data={'reason': 'test'})


# --------------------------------------------------------------------------------------------------
# courier
# --------------------------------------------------------------------------------------------------
class CourierAccessTests(E2ETestCase):
    def test_a_stranger_is_sent_to_sign_in_from_every_courier_page(self):
        anon = self.anonymous('courier')
        for path in ('/app/courier/offers', '/app/courier/earnings', '/app/courier/profile', '/app/courier/notifications',
                     '/app/courier/apply'):
            with self.subTest(path=path):
                self.assertRedirect(anon.get(path), '/app/sign-in')

    def test_an_approved_courier_opens_every_courier_page(self):
        c = self.courier()
        for path in ('/app/courier/offers', '/app/courier/earnings', '/app/courier/profile', '/app/courier/notifications'):
            with self.subTest(path=path):
                self.assertEqual(c.get(path).status_code, 200)

    def test_a_plain_customer_on_the_courier_site_is_sent_to_apply(self):
        b = self.person('courier')
        for path in ('/app/courier/offers', '/app/courier/earnings'):
            with self.subTest(path=path):
                r = b.get(path)
                self.assertIn(r.status_code, (302, 303, 307, 403, 404))
        self.assertEqual(b.get('/app/courier/apply').status_code, 200)

    def test_a_plain_customer_cannot_go_online_claim_or_send_a_position(self):
        b = self.person('courier')
        oid = self.paid_order(self.customer())
        self.make_ready(oid)
        for path, data in (('/app/courier/online', {'online': 'on'}), (f'/app/courier/offers/{oid}/accept', None),
                           ('/app/courier/position', {'lat': '-1.95', 'lng': '30.12'}), (f'/app/courier/orders/{oid}/picked-up', None)):
            with self.subTest(path=path):
                self.assertIn(b.post(path, data=data).status_code, (302, 303, 307, 403, 404))
        self.courier_claims(oid)
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')

    def test_the_customer_site_has_no_courier_pages_and_the_courier_site_no_customer_pages(self):
        self.assertEqual(self.customer().get('/app/courier/offers').status_code, 404)
        for path in ('/app/cart', '/app/orders', '/app/checkout', '/app/restaurant/orders'):
            with self.subTest(path=path):
                self.assertEqual(self.courier().get(path).status_code, 404)

    def test_courier_forms_need_the_sites_own_origin(self):
        self.assertRefused(self.courier().post('/app/courier/online', data={'online': 'on'}, origin='http://evil.example'))


class CourierSignUpTests(E2ETestCase):
    def test_a_motorbike_courier_applies_with_three_photos_and_waits_for_review(self):
        b, r, name = self.apply_as_courier('motorbike')
        self.assertRedirect(r, '/app/courier/apply')
        self.assertIn('being reviewed', b.text('/app/courier/apply'))
        self.assertIn(name, self.admin().text('/app/admin/couriers'))

    def test_a_bicycle_or_walking_courier_needs_only_two_photos(self):
        for vehicle in ('bicycle', 'on_foot'):
            with self.subTest(vehicle=vehicle):
                png = PNG
                b, r, name = self.apply_as_courier(vehicle, files={'doc_id': ('i.png', png, 'image/png'), 'doc_selfie': ('s.png', png, 'image/png')})
                self.assertRedirect(r)

    def test_a_motorbike_courier_without_a_licence_is_refused(self):
        b, r, name = self.apply_as_courier('motorbike', files={'doc_id': ('i.png', PNG, 'image/png'), 'doc_selfie': ('s.png', PNG, 'image/png')})
        self.assertEqual(r.status_code, 400)
        self.assertIn('licence', alert_text(r.text).lower())

    def test_missing_photos_a_bad_vehicle_and_bad_names_or_numbers_are_refused(self):
        cases = (
            ('no id', {'files': {'doc_selfie': ('s.png', PNG, 'image/png'), 'doc_licence': ('l.png', PNG, 'image/png')}}),
            ('no selfie', {'files': {'doc_id': ('i.png', PNG, 'image/png'), 'doc_licence': ('l.png', PNG, 'image/png')}}),
            ('no files', {'files': {'x': ('x.txt', b'x', 'text/plain')}}),
            ('bad vehicle', {'vehicle': 'helicopter'}), ('empty vehicle', {'vehicle': ''}),
            ('no name', {'full_name': ''}), ('long name', {'full_name': 'x' * 400}),
            ('no payout', {'payout_phone': ''}), ('bad payout', {'payout_phone': 'abc'}), ('foreign payout', {'payout_phone': '0711111111'}),
        )
        for label, kw in cases:
            with self.subTest(case=label):
                vehicle = kw.pop('vehicle', 'motorbike')
                b, r, name = self.apply_as_courier(vehicle, **kw)
                self.assertEqual(r.status_code, 400, label)
                self.assertTrue(alert_text(r.text))

    def test_files_that_are_not_photos_are_refused_with_the_right_codes(self):
        for label, content, kind, expected in (('html', HTML, 'text/html', 415), ('svg', SVG, 'image/svg+xml', 415),
                                               ('text', b'hello', 'text/plain', 415), ('empty', b'', 'image/png', 415),
                                               ('huge', PNG + b'\x00' * 9_000_000, 'image/png', 413)):
            with self.subTest(file=label):
                files = {'doc_id': ('i.png', content, kind), 'doc_selfie': ('s.png', PNG, 'image/png'), 'doc_licence': ('l.png', PNG, 'image/png')}
                b, r, name = self.apply_as_courier('motorbike', files=files)
                self.assertIn(r.status_code, (expected, 400), label)

    def test_a_refused_application_keeps_nothing_and_the_courier_can_apply_again(self):
        b, r, name = self.apply_as_courier('motorbike', files={'doc_id': ('i.png', PNG, 'image/png')})
        self.assertEqual(r.status_code, 400)
        self.assertNotIn(name, self.admin().text('/app/admin/couriers'))
        r = b.post('/app/courier/apply', data={'full_name': name, 'vehicle': 'motorbike', 'payout_phone': b.phone},
                   files={'doc_id': ('i.png', PNG, 'image/png'), 'doc_selfie': ('s.png', PNG, 'image/png'), 'doc_licence': ('l.png', PNG, 'image/png')})
        self.assertRedirect(r)

    def test_applying_twice_is_refused(self):
        b, r, name = self.apply_as_courier()
        files = {'doc_id': ('i.png', PNG, 'image/png'), 'doc_selfie': ('s.png', PNG, 'image/png'), 'doc_licence': ('l.png', PNG, 'image/png')}
        again = b.post('/app/courier/apply', data={'full_name': 'Again', 'vehicle': 'motorbike', 'payout_phone': b.phone}, files=files)
        self.assertEqual(again.status_code, 409)

    def test_a_pending_courier_cannot_work(self):
        b, r, name = self.apply_as_courier()
        for path, data in (('/app/courier/offers', None),):
            self.assertIn(b.get(path).status_code, (302, 303, 307, 403, 404))
        self.assertIn(b.post('/app/courier/online', data={'online': 'on'}).status_code, (302, 303, 307, 403, 404))

    def test_the_admin_approves_and_the_courier_can_go_online(self):
        b, cid = self.approved_courier()
        self.assertEqual(b.get('/app/courier/offers').status_code, 200)
        self.assertRedirect(b.post('/app/courier/online', data={'online': 'on'}), '/app/courier/offers')
        self.assertIn('You are online', b.text('/app/courier/offers'))

    def test_the_admin_can_open_the_courier_documents_and_nobody_else_can(self):
        b, r, name = self.apply_as_courier()
        cid = self.courier_id_of(name)
        admin = self.admin()
        for kind in ('id', 'selfie', 'licence'):
            with self.subTest(kind=kind):
                doc = admin.get(f'/app/admin/couriers/{cid}/documents/{kind}')
                self.assertEqual(doc.status_code, 200)
                self.assertTrue(doc.headers['content-type'].startswith('image/'))
                self.assertEqual(doc.headers.get('x-content-type-options'), 'nosniff')
                self.assertEqual(b.get(f'/app/admin/couriers/{cid}/documents/{kind}').status_code, 404)
                self.assertEqual(self.anonymous('admin').get(f'/app/admin/couriers/{cid}/documents/{kind}').status_code, 303)
        self.assertEqual(admin.get(f'/app/admin/couriers/{cid}/documents/passport').status_code, 404)
        admin.post(f'/app/admin/couriers/{cid}/reject', data={'reason': 'test'})

    def test_a_rejection_needs_a_reason_and_the_courier_sees_it(self):
        b, r, name = self.apply_as_courier()
        cid = self.courier_id_of(name)
        for reason in ('', ' '):
            with self.subTest(reason=reason):
                self.assertEqual(self.admin().post(f'/app/admin/couriers/{cid}/reject', data={'reason': reason}).status_code, 400)
        self.assertRedirect(self.admin().post(f'/app/admin/couriers/{cid}/reject', data={'reason': 'Selfie is blurry'}))
        self.assertIn('Selfie is blurry', b.text('/app/courier/apply'))
        self.assertIn(b.post('/app/courier/online', data={'online': 'on'}).status_code, (302, 303, 307, 403, 404))

    def test_a_suspended_courier_cannot_go_online_and_a_reinstated_one_can(self):
        b, cid = self.approved_courier()
        self.assertRedirect(self.admin().post(f'/app/admin/couriers/{cid}/suspend', data={'reason': 'Unsafe riding'}))
        self.assertEqual(b.post('/app/courier/online', data={'online': 'on'}).status_code, 403)
        self.assertEqual(b.get('/app/courier/offers').status_code, 403)
        self.assertRedirect(self.admin().post(f'/app/admin/couriers/{cid}/reinstate'))
        self.assertRedirect(b.post('/app/courier/online', data={'online': 'on'}))

    def test_suspending_needs_a_reason_and_unknown_actions_and_couriers_are_refused(self):
        b, cid = self.approved_courier()
        self.assertEqual(self.admin().post(f'/app/admin/couriers/{cid}/suspend', data={'reason': ''}).status_code, 400)
        self.assertIn(self.admin().post(f'/app/admin/couriers/{cid}/zzz').status_code, (400, 404, 405))
        for bad in ('nope', '0' * 36, '%00'):
            with self.subTest(courier=bad):
                self.assertEqual(self.admin().post(f'/app/admin/couriers/{bad}/approve').status_code, 404)
                self.assertEqual(self.admin().get(f'/app/admin/couriers/{bad}').status_code, 404)

    def test_an_already_approved_courier_cannot_be_approved_or_rejected_again(self):
        b, cid = self.approved_courier()
        self.assertEqual(self.admin().post(f'/app/admin/couriers/{cid}/approve').status_code, 409)
        self.assertEqual(self.admin().post(f'/app/admin/couriers/{cid}/reject', data={'reason': 'late'}).status_code, 409)

    def test_only_the_admin_can_decide_on_couriers(self):
        b, r, name = self.apply_as_courier()
        cid = self.courier_id_of(name)
        for browser in (self.customer(), self.owner(), self.courier()):
            self.assertEqual(browser.post(f'/app/admin/couriers/{cid}/approve').status_code, 404)
        self.admin().post(f'/app/admin/couriers/{cid}/reject', data={'reason': 'test'})

    def test_markup_in_a_courier_name_is_shown_as_text_to_the_admin(self):
        name = '<u>Rider</u> ' + secrets.token_hex(2)
        b, r, name = self.apply_as_courier(name=name)
        self.assertEqual(r.status_code, 303)
        page = self.admin().get('/app/admin/couriers').text
        self.assertNotIn('<u>Rider</u>', page)
        self.assertIn('&lt;u&gt;Rider&lt;/u&gt;', page)
        self.admin().post(f'/app/admin/couriers/{self.courier_id_of(name)}/reject', data={'reason': 'test'})


class CourierWorkTests(E2ETestCase):
    def setUp(self):
        super().setUp()
        self.courier_goes('on')

    def test_going_online_and_offline_changes_the_page(self):
        c = self.courier()
        self.assertRedirect(c.post('/app/courier/online', data={'online': 'off'}), '/app/courier/offers')
        self.assertIn('You are offline', c.text('/app/courier/offers'))
        self.courier_goes('on')
        self.assertIn('You are online', c.text('/app/courier/offers'))

    def test_an_online_setting_that_is_not_on_or_off_is_refused(self):
        for value in ('', 'ON', 'true', '1', 'yes', 'maybe'):
            with self.subTest(value=value):
                self.assertEqual(self.courier().post('/app/courier/online', data={'online': value}).status_code, 400)
        self.assertIn('You are online', self.courier().text('/app/courier/offers'))

    def test_an_order_appears_in_the_offers_only_once_it_is_ready(self):
        oid = self.paid_order(self.customer())
        self.assertNotIn(oid[:8], self.courier().text('/app/courier/offers'))
        self.owner_does(oid, 'accept')
        self.owner_does(oid, 'preparing')
        self.assertNotIn(oid[:8], self.courier().text('/app/courier/offers'))
        self.owner_does(oid, 'ready')
        offers = self.courier().text('/app/courier/offers')
        self.assertIn(oid[:8], offers)
        self.assertIn('Kimironko Grill', offers)
        self.courier_claims(oid)
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')

    def test_the_offer_shows_the_pay_and_hides_the_customers_address_and_phone(self):
        c = self.customer()
        oid = self.paid_order(c, landmark='Yellow door behind the church')
        self.make_ready(oid)
        offers = self.courier().get('/app/courier/offers').text
        words = visible_text(offers)
        self.assertIn('RWF', words)
        self.assertNotIn('Yellow door behind the church', offers)
        self.assertNotIn(c.phone[1:], offers)
        self.courier_claims(oid)
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')

    def test_claiming_shows_the_delivery_address_and_the_whole_trip_works(self):
        c = self.customer()
        oid = self.paid_order(c, landmark='Yellow door behind the church')
        self.make_ready(oid)
        r = self.courier_claims(oid)
        self.assertEqual(r.status_code, 303)
        self.assertIn(r.headers['location'], (f'/app/courier/orders/{oid}', '/app/courier/offers'))
        page = self.courier().text(f'/app/courier/orders/{oid}')
        self.assertIn('Kimironko Grill', page)
        for action in ('picked-up', 'delivered'):
            self.assertRedirect(self.courier().post(f'/app/courier/orders/{oid}/{action}'))
        self.assertIn('Delivered', c.text(f'/app/orders/{oid}'))

    def test_only_one_courier_wins_an_order(self):
        oid = self.paid_order(self.customer())
        self.make_ready(oid)
        second, cid = self.approved_courier()
        second.post('/app/courier/online', data={'online': 'on'})
        self.share_spot(second)
        first = self.courier_claims(oid)
        late = second.post(f'/app/courier/offers/{oid}/accept')
        self.assertEqual(first.status_code, 303)
        self.assertEqual(late.status_code, 409)
        second.post('/app/courier/online', data={'online': 'off'})  # leave no position on the shared map
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')

    def test_two_couriers_claiming_at_the_same_moment_give_exactly_one_winner(self):
        import threading
        oid = self.paid_order(self.customer())
        self.make_ready(oid)
        rivals = [self.approved_courier()[0] for _ in range(3)]
        for r in rivals:
            r.post('/app/courier/online', data={'online': 'on'})
            self.share_spot(r)
        results = []
        gate = threading.Barrier(len(rivals))

        def go(b):
            gate.wait()
            results.append(b.post(f'/app/courier/offers/{oid}/accept').status_code)
        threads = [threading.Thread(target=go, args=(b,)) for b in rivals]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        for r in rivals:  # the winner finishes the job (only they can); all go offline: no position stays on the map
            r.post(f'/app/courier/orders/{oid}/picked-up')
            r.post(f'/app/courier/orders/{oid}/delivered')
            r.post('/app/courier/online', data={'online': 'off'})
        self.assertEqual(sorted(results), [303, 409, 409], results)

    def test_a_courier_busy_with_a_job_cannot_claim_another(self):
        first = self.paid_order(self.customer())
        second = self.paid_order(self.customer())
        self.make_ready(first)
        self.make_ready(second)
        self.assertEqual(self.courier_claims(first).status_code, 303)
        self.assertEqual(self.courier().post(f'/app/courier/offers/{second}/accept').status_code, 409)
        self.courier().post(f'/app/courier/orders/{first}/picked-up')
        self.courier().post(f'/app/courier/orders/{first}/delivered')
        self.assertEqual(self.courier().post(f'/app/courier/offers/{second}/accept').status_code, 303)
        self.courier().post(f'/app/courier/orders/{second}/picked-up')
        self.courier().post(f'/app/courier/orders/{second}/delivered')

    def test_an_order_that_is_not_ready_cannot_be_claimed(self):
        oid = self.paid_order(self.customer())
        self.assertIn(self.courier().post(f'/app/courier/offers/{oid}/accept').status_code, (404, 409))
        self.owner_does(oid, 'accept')
        self.assertIn(self.courier().post(f'/app/courier/offers/{oid}/accept').status_code, (404, 409))
        self.owner_does(oid, 'reject')

    def test_unknown_orders_cannot_be_claimed_and_odd_ids_are_a_clean_404(self):
        for oid in ('nope', '0' * 36, 'x' * 300, '%00'):
            with self.subTest(order=oid[:10]):
                self.assertIn(self.courier().post(f'/app/courier/offers/{oid}/accept').status_code, (404, 409))  # gone, or never there
                self.assertEqual(self.courier().get(f'/app/courier/orders/{oid}').status_code, 404)

    def test_a_courier_cannot_skip_steps(self):
        oid = self.paid_order(self.customer())
        self.make_ready(oid)
        self.assertEqual(self.courier().post(f'/app/courier/orders/{oid}/picked-up').status_code, 404)  # not theirs yet
        self.courier_claims(oid)
        self.assertEqual(self.courier().post(f'/app/courier/orders/{oid}/delivered').status_code, 409)
        self.assertRedirect(self.courier().post(f'/app/courier/orders/{oid}/picked-up'))
        self.assertEqual(self.courier().post(f'/app/courier/orders/{oid}/picked-up').status_code, 409)
        self.assertRedirect(self.courier().post(f'/app/courier/orders/{oid}/delivered'))
        self.assertEqual(self.courier().post(f'/app/courier/orders/{oid}/delivered').status_code, 409)

    def test_another_courier_cannot_touch_my_job(self):
        oid = self.paid_order(self.customer())
        self.make_ready(oid)
        self.courier_claims(oid)
        other, cid = self.approved_courier()
        other.post('/app/courier/online', data={'online': 'on'})
        for action in ('picked-up', 'delivered'):
            with self.subTest(action=action):
                self.assertEqual(other.post(f'/app/courier/orders/{oid}/{action}').status_code, 404)
        self.assertEqual(other.get(f'/app/courier/orders/{oid}').status_code, 404)
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')

    def test_unknown_courier_actions_are_refused(self):
        oid = self.paid_order(self.customer())
        self.make_ready(oid)
        self.courier_claims(oid)
        for action in ('accept', 'cancel', 'zzz', 'ready', '%00'):
            with self.subTest(action=action):
                self.assertIn(self.courier().post(f'/app/courier/orders/{oid}/{action}').status_code, (404, 405))
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')

    def test_a_customer_cancelling_before_the_claim_removes_it_from_the_offers(self):
        c = self.customer()
        oid = self.paid_order(c)
        c.post(f'/app/orders/{oid}/cancel')
        self.assertNotIn(oid[:8], self.courier().text('/app/courier/offers'))

    def test_earnings_grow_by_the_courier_pay_plus_the_tip_after_a_delivery(self):
        def earned():
            page = visible_text(self.courier().get('/app/courier/earnings').text)
            m = re.search(r'All time\s*([\d,]+)\s*RWF', page) or re.search(r'([\d,]+)\s*RWF\s*All time', page)
            return int(m.group(1).replace(',', '')) if m else None
        before = earned()
        c = self.customer()
        oid = self.delivered_order(c, tip='1000')
        after = earned()
        if before is not None and after is not None:
            self.assertGreaterEqual(after - before, 400 + 1000)  # at least the base pay and the whole tip
        self.assertIn(oid[:8], visible_text(self.courier().get('/app/courier/earnings').text))


class PositionAndTrackingTests(E2ETestCase):
    def setUp(self):
        super().setUp()
        self.courier_goes('on')

    def test_an_online_courier_can_share_a_position_and_the_admin_map_shows_it(self):
        r = self.courier_shares(-1.9500, 30.1270)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {'ok': True})
        self.assertIn('no-store', r.headers.get('cache-control', ''))
        feed = self.admin().get('/app/admin/map/positions')
        self.assertEqual(feed.status_code, 200)
        self.assertIn('-1.95', feed.text)

    def test_bad_positions_are_refused_as_json(self):
        for lat, lng, accuracy in (('x', 'y', ''), ('91', '30', ''), ('-91', '30', ''), ('-1.9', '181', ''), ('', '', ''),
                                   ('-1.9', '30', 'abc'), ('nan', 'nan', ''), ('1e400', '30', ''), ('-1.9;', '30', '')):
            with self.subTest(lat=lat, lng=lng, accuracy=accuracy):
                r = self.courier().post('/app/courier/position', data={'lat': lat, 'lng': lng, 'accuracy': accuracy})
                self.assertEqual(r.status_code, 400)
                self.assertIn('error', r.json())

    def test_an_offline_courier_shares_nothing_and_leaves_the_map(self):
        self.courier_shares(-1.9500, 30.1270)
        self.courier_goes('off')
        r = self.courier_shares()
        self.assertEqual(r.status_code, 409)
        self.assertNotIn('-1.95', self.admin().get('/app/admin/map/positions').text)
        self.courier_goes('on')

    def test_the_customer_sees_the_courier_only_after_pickup_and_not_after_delivery(self):
        c = self.customer()
        oid = self.paid_order(c)
        self.make_ready(oid)
        self.courier_claims(oid)
        self.courier_shares(-1.9500, 30.1270)
        feed = f'/app/orders/{oid}/courier-position'
        self.assertNotIn('Your courier', c.get(feed).text)
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier_shares(-1.9500, 30.1270)
        self.assertIn('Your courier', c.get(feed).text)
        self.courier().post(f'/app/courier/orders/{oid}/delivered')
        self.assertNotIn('Your courier', c.get(feed).text)

    def test_the_restaurant_follows_its_courier_but_never_sees_the_customers_door(self):
        c = self.customer()
        oid = self.paid_order(c, landmark='Hidden gate')
        self.make_ready(oid)
        self.courier_claims(oid)
        self.courier_shares(-1.9500, 30.1270)
        feed = self.owner().get(f'/app/restaurant/orders/{oid}/courier-position')
        self.assertEqual(feed.status_code, 200)
        self.assertNotIn('Hidden gate', feed.text)
        self.assertNotIn('-1.949512', feed.text)  # the customer's pin
        self.assertIn('no-store', feed.headers.get('cache-control', ''))
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')

    def test_once_delivered_the_restaurant_can_no_longer_see_the_courier(self):
        oid = self.delivered_order(self.customer())
        feed = self.owner().get(f'/app/restaurant/orders/{oid}/courier-position')
        self.assertEqual(feed.status_code, 200)
        self.assertNotIn('Claudine', feed.text)
        self.assertNotIn('"courier"', feed.text.lower().replace('"couriers"', ''))

    def test_the_location_feeds_need_the_right_person(self):
        c = self.customer()
        oid = self.paid_order(c)
        self.assertRedirect(self.anonymous('customer').get(f'/app/orders/{oid}/courier-position'), '/app/sign-in')
        self.assertEqual(self.customer().get(f'/app/orders/{oid}/courier-position').status_code, 404)
        self.assertEqual(self.owner(IMIZI).get(f'/app/restaurant/orders/{oid}/courier-position').status_code, 404)
        self.assertEqual(self.anonymous('admin').get('/app/admin/map/positions').status_code, 303)
        self.assertEqual(self.courier().get('/app/admin/map/positions').status_code, 404)


class NotificationTests(E2ETestCase):
    def test_a_new_paid_order_lands_in_the_restaurants_inbox_and_each_step_in_the_customers(self):
        c = self.customer()
        oid = self.paid_order(c)
        self.assertIn(oid[:8], self.owner().text('/app/restaurant/notifications'))
        self.owner_does(oid, 'accept')
        self.assertTrue(re.search(r'accepted', c.text('/app/notifications'), re.I))
        self.owner_does(oid, 'preparing')
        self.owner_does(oid, 'ready')
        self.courier_claims(oid)
        self.courier().post(f'/app/courier/orders/{oid}/picked-up')
        self.courier().post(f'/app/courier/orders/{oid}/delivered')
        self.assertTrue(re.search(r'deliver', c.text('/app/notifications'), re.I))

    def test_one_customers_inbox_never_holds_another_customers_news(self):
        a, other = self.customer(), self.customer()
        oid = self.paid_order(a)
        self.assertNotIn(oid[:8], other.text('/app/notifications'))

    def test_the_inboxes_need_the_right_role_and_sign_in(self):
        self.assertRedirect(self.anonymous('restaurant').get('/app/restaurant/notifications'), '/app/sign-in')
        self.assertRedirect(self.anonymous('courier').get('/app/courier/notifications'), '/app/sign-in')
        self.assertEqual(self.customer().get('/app/restaurant/notifications').status_code, 404)


if __name__ == '__main__':
    unittest.main()
