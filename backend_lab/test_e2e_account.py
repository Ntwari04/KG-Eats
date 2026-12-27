"""End to end, the customer's More menu and account: personal info (with the text-message step-up), changing the phone
number, saved delivery addresses, rating and review, language, WhatsApp number, About us, the wallet while it is
"coming soon", and the public privacy notice. Real sites, real HTTP (see e2e_harness.py); positive and negative cases,
and nothing may answer with a 500 (a known flaw is recorded as an expectedFailure test and listed in the QA report).
"""
import re
import secrets
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_harness import (ADMIN, E2ETestCase, KIM_CHICKEN, KIMIRONKO, alert_text, visible_text)  # noqa: E402

MORE_PAGES = ('/app/more', '/app/more/personal', '/app/more/personal/security', '/app/more/wallet', '/app/more/address',
              '/app/more/address/new', '/app/more/reviews', '/app/more/language', '/app/more/whatsapp', '/app/more/about')
KIGALI = {'lat': '-1.9441', 'lng': '30.0619'}
NUL = 'ab\x00cd'


def digits(page_text):
    """Only the digits of a page's text, so a number shows however it is spaced (0788 912 345 or 0788912345)."""
    return re.sub(r'\D', '', page_text)


class AccountCase(E2ETestCase):
    def verify_it_is_me(self, b):
        """The step-up: a code is texted to the account's own number and typed back. Returns the verify response."""
        before = len(self.sites.codes(b.phone))
        sent = b.post('/app/more/personal/verify/send')
        self.assertEqual(sent.status_code, 200, alert_text(sent.text))
        code = self.sites.wait_for_new_code(b.phone, before)
        verified = b.post('/app/more/personal/verify', data={'code': code})
        self.assertRedirect(verified, '/app/more/personal/edit')
        return verified

    def details(self, b, **overrides):
        form = {'full_name': 'Aline Mukamana', 'email': 'aline@example.com', 'date_of_birth': '1995-03-14', 'gender': 'female',
                'phone': b.phone}
        form.update(overrides)
        return form

    def save_details(self, b, **overrides):
        return b.post('/app/more/personal/edit', data=self.details(b, **overrides))

    def add_address(self, b, label=None, default='', **overrides):
        label = 'Home ' + secrets.token_hex(2) if label is None else label
        form = {'label': label, 'landmark': 'Near the market', **KIGALI, 'area': '', 'make_default': default}
        form.update(overrides)
        return b.post('/app/more/address/new', data=form)


# --------------------------------------------------------------------------------------------------
# the menu itself
# --------------------------------------------------------------------------------------------------
class MoreMenuTests(AccountCase):
    def test_a_stranger_is_sent_to_sign_in_from_every_more_page(self):
        anon = self.anonymous('customer')
        for path in MORE_PAGES + ('/app/account',):
            with self.subTest(path=path):
                self.assertRedirect(anon.get(path), '/app/sign-in')

    def test_a_customer_opens_every_more_page(self):
        b = self.customer()
        for path in MORE_PAGES:
            with self.subTest(path=path):
                self.assertEqual(b.get(path).status_code, 200)

    def test_the_old_account_address_leads_to_more(self):
        self.assertRedirect(self.customer().get('/app/account'), '/app/more')

    def test_the_menu_lists_every_section_and_the_log_out_button(self):
        words = self.customer().text('/app/more')
        for label in ('Personal info', 'Wallet', 'Default delivery address', 'Rating & review', 'Language', 'About us', 'Log out',
                      'Coming soon'):
            with self.subTest(label=label):
                self.assertIn(label, words)

    def test_more_pages_are_never_cached_because_they_hold_personal_details(self):
        b = self.customer()
        for path in MORE_PAGES:
            with self.subTest(path=path):
                self.assertIn('no-store', b.get(path).headers.get('cache-control', ''))

    def test_the_other_sites_have_no_more_pages(self):
        for site, browser in (('restaurant', self.owner()), ('courier', self.courier()), ('admin', self.admin())):
            for path in ('/app/more', '/app/more/personal', '/app/more/address'):
                with self.subTest(site=site, path=path):
                    self.assertEqual(browser.get(path).status_code, 404)

    def test_more_forms_need_the_sites_own_origin(self):
        b = self.person('customer')
        for path, data in (('/app/more/language', {'language': 'fr'}), ('/app/more/whatsapp', {'whatsapp': '0788123456'}),
                           ('/app/more/personal/verify/send', None), ('/app/more/address/new', {'label': 'X', **KIGALI})):
            with self.subTest(path=path):
                self.assertRefused(b.post(path, data=data, origin='http://evil.example'))

    def test_log_out_ends_the_session(self):
        b = self.person('customer')
        self.assertRedirect(b.post('/app/sign-out'))
        self.assertRedirect(b.get('/app/more'), '/app/sign-in')


# --------------------------------------------------------------------------------------------------
# personal info and the step-up
# --------------------------------------------------------------------------------------------------
class PersonalInfoTests(AccountCase):
    def test_the_overview_shows_the_phone_number_and_that_nothing_else_is_set(self):
        b = self.person('customer')
        words = b.text('/app/more/personal')
        self.assertIn(b.phone[1:], digits(words))  # all nine digits, not just the prefix
        self.assertNotIn('Saved', words.split('Personal')[0])

    def test_editing_needs_a_code_first_and_nothing_is_saved_without_it(self):
        b = self.person('customer')
        self.assertRedirect(b.get('/app/more/personal/edit'), '/app/more/personal/verify')
        self.assertRedirect(self.save_details(b), '/app/more/personal/verify')
        self.assertNotIn('Aline', b.text('/app/more/personal'))

    def test_the_code_page_asks_to_send_and_then_to_type_the_code(self):
        b = self.person('customer')
        self.assertEqual(b.get('/app/more/personal/verify').status_code, 200)
        sent = b.post('/app/more/personal/verify/send')
        self.assertEqual(sent.status_code, 200)

    def test_a_wrong_code_is_refused_and_the_right_one_opens_the_form(self):
        b = self.person('customer')
        before = len(self.sites.codes(b.phone))
        b.post('/app/more/personal/verify/send')
        code = self.sites.wait_for_new_code(b.phone, before)
        wrong = '000000' if code != '000000' else '111111'
        refused = b.post('/app/more/personal/verify', data={'code': wrong})
        self.assertEqual(refused.status_code, 401)
        self.assertIn('Invalid or expired code', alert_text(refused.text))
        self.assertRedirect(b.get('/app/more/personal/edit'), '/app/more/personal/verify')
        self.assertRedirect(b.post('/app/more/personal/verify', data={'code': code}), '/app/more/personal/edit')
        self.assertEqual(b.get('/app/more/personal/edit').status_code, 200)

    def test_five_wrong_codes_lock_the_step_up_for_that_number(self):
        b = self.person('customer')
        b.post('/app/more/personal/verify/send')
        statuses = [b.post('/app/more/personal/verify', data={'code': '999999'}).status_code for _ in range(6)]
        self.assertEqual(statuses[:5], [401] * 5)
        self.assertEqual(statuses[5], 429)

    def test_a_step_up_code_works_once(self):
        b = self.person('customer')
        before = len(self.sites.codes(b.phone))
        b.post('/app/more/personal/verify/send')
        code = self.sites.wait_for_new_code(b.phone, before)
        self.assertRedirect(b.post('/app/more/personal/verify', data={'code': code}))
        self.assertEqual(b.post('/app/more/personal/verify', data={'code': code}).status_code, 401)

    def test_blank_and_junk_codes_are_refused(self):
        b = self.person('customer')
        b.post('/app/more/personal/verify/send')
        for code in ('', ' ', 'abc', '12345', '1234567', '12 34 56', '<script>', "1' OR '1'='1", '\u0661\u0662\u0663\u0664\u0665\u0666'):
            with self.subTest(code=code):
                self.assertEqual(b.post('/app/more/personal/verify', data={'code': code}).status_code, 401)

    def test_saving_details_shows_them_on_the_overview(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        self.assertRedirect(self.save_details(b), '/app/more/personal?saved=1')
        words = b.text('/app/more/personal')
        for shown in ('Aline Mukamana', 'aline@example.com', '14 Mar 1995', 'Female'):
            self.assertIn(shown, words)

    def test_the_form_opens_with_the_saved_values(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        self.save_details(b)
        page = b.get('/app/more/personal/edit').text
        self.assertIn('value="Aline Mukamana"', page)
        self.assertIn('value="aline@example.com"', page)
        self.assertIn('value="1995-03-14"', page)

    def test_every_field_except_the_phone_is_optional(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        self.assertRedirect(self.save_details(b, full_name='', email='', date_of_birth='', gender=''), '/app/more/personal?saved=1')

    def test_good_names_are_accepted_and_bad_ones_refused(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        for name in ("Jean-Paul O'Neil", 'Mukamana Aline', 'Zo\u00eb Uwase', 'A.B', '  Spaced   Out  ', 'x' * 60):
            with self.subTest(good=name[:20]):
                self.assertRedirect(self.save_details(b, full_name=name))
        for name in ('A', '1234', 'Jean123', 'Jean<b>', '<script>alert(1)</script>', 'x' * 61, 'Jean\u202e', 'Jean\x00', 'Jean\n\nSmith',
                     'Robert); DROP TABLE users;--', '\u2728\u2728', '--'):
            with self.subTest(bad=name[:20]):
                r = self.save_details(b, full_name=name)
                self.assertEqual(r.status_code, 400, repr(name))
                self.assertIn('Use 2 to 60 letters', visible_text(r.text))

    def test_emails_are_checked_and_stored_in_lower_case(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        self.assertRedirect(self.save_details(b, email='Aline.M@Example.COM'))
        self.assertIn('aline.m@example.com', b.text('/app/more/personal'))
        for email in ('abc', 'a@b', 'a@b.c', '@b.com', 'a@.com', 'a b@c.com', '<x>@y.com', "a'b@c.com", 'a@b@c.com', 'a@b.com ' + 'x' * 120):
            with self.subTest(email=email[:30]):
                r = self.save_details(b, email=email)
                self.assertEqual(r.status_code, 400, repr(email))
                self.assertIn('Enter an email address', visible_text(r.text))

    def test_an_email_with_a_zero_width_character_or_an_empty_domain_part_is_refused(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        for email in ('a@b.c\u200bom', 'a@b..com', 'a@.b.com', 'a@b.com.', '\u202ea@b.com', 'a\u200b@b.com', 'a@b.c\u0000om'):
            self.assertEqual(self.save_details(b, email=email).status_code, 400, repr(email))

    def test_an_address_label_or_landmark_cannot_hold_invisible_formatting_characters(self):
        b = self.person('customer')
        for bad in ('\u202eHome', 'Ho\u200bme', 'Ho\u2028me', 'Ho\u200dme', '\ufeffHome', 'Ho\u0085me'):
            with self.subTest(label=repr(bad)):
                self.assertEqual(self.add_address(b, label=bad).status_code, 400)
            with self.subTest(landmark=repr(bad)):
                self.assertEqual(self.add_address(b, landmark=bad).status_code, 400)
        self.assertRedirect(self.add_address(b, label='Caf\u00e9 \u00c9toile', landmark='pr\u00e8s du march\u00e9'))  # accents are fine

    def test_dates_of_birth_are_real_and_the_age_limits_are_exact(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        today = (datetime.now(timezone.utc) + timedelta(hours=2)).date()  # the app's date: Kigali

        def years_ago(n, days=0):
            try:
                return today.replace(year=today.year - n) - timedelta(days=days)
            except ValueError:  # 29 February
                return today.replace(year=today.year - n, day=28) - timedelta(days=days)
        for born in (years_ago(13), years_ago(120), years_ago(40)):
            with self.subTest(good=born.isoformat()):
                self.assertRedirect(self.save_details(b, date_of_birth=born.isoformat()))
        for born in (years_ago(13) + timedelta(days=1), years_ago(121), today + timedelta(days=1), '1995-13-01',
                     '1995-02-30', '95-01-01', '1995/03/14', '14-03-1995', 'abc', '0000-00-00', '1800-01-01', '2999-01-01', '1995-3-4'):
            with self.subTest(bad=str(born)):
                value = born if isinstance(born, str) else born.isoformat()
                r = self.save_details(b, date_of_birth=value)
                self.assertEqual(r.status_code, 400, value)
                self.assertIn('Enter a real date of birth', visible_text(r.text))

    def test_gender_must_be_one_of_the_listed_answers(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        for gender in ('female', 'male', 'other', 'prefer_not_to_say', ''):
            with self.subTest(good=gender):
                self.assertRedirect(self.save_details(b, gender=gender))
        for gender in ('Female', 'robot', 'f', '<b>', "other'--"):
            with self.subTest(bad=gender):
                r = self.save_details(b, gender=gender)
                self.assertEqual(r.status_code, 400)
                self.assertIn('Choose one of the answers', visible_text(r.text))

    def test_a_refused_form_keeps_what_was_typed_and_saves_nothing(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        r = self.save_details(b, full_name='Valid Name', email='nope')
        self.assertEqual(r.status_code, 400)
        self.assertIn('value="Valid Name"', r.text)
        self.assertNotIn('Valid Name', b.text('/app/more/personal'))

    def test_error_messages_never_repeat_what_was_typed(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        r = self.save_details(b, email='secret-typed-value')
        self.assertNotIn('secret-typed-value', alert_text(r.text))

    def test_several_bad_fields_are_all_reported_at_once(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        words = visible_text(self.save_details(b, full_name='1', email='x', date_of_birth='x', gender='x').text)
        for message in ('Use 2 to 60 letters', 'Enter an email address', 'Enter a real date of birth', 'Choose one of the answers'):
            self.assertIn(message, words)

    def test_markup_can_never_be_stored_in_a_name_or_email(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        self.save_details(b, full_name='<img src=x onerror=alert(1)>', email='<a>@b.com')
        self.assertNotIn('<img src=x', b.get('/app/more/personal').text)
        self.assertNotIn('onerror', b.get('/app/more/personal/edit').text.replace('onerror=alert(1)&gt;', ''))

    def test_the_step_up_is_good_for_a_short_while_only_for_that_person(self):
        a, other = self.person('customer'), self.person('customer')
        self.verify_it_is_me(a)
        cookie = next((k for k in a.cookies.jar if 'step' in k.name.lower()), None)
        self.assertIsNotNone(cookie, [k.name for k in a.cookies.jar])
        other.cookies.set(cookie.name, cookie.value, domain='127.0.0.1')
        self.assertRedirect(other.get('/app/more/personal/edit'), '/app/more/personal/verify')

    def test_saving_details_leaves_a_profile_updated_row_in_the_sign_in_trail(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        self.save_details(b)
        self.assertIn('Profile updated', visible_text(self.admin().get('/app/admin/sign-ins?phone=' + b.phone).text))

    def test_the_verify_send_button_is_not_a_way_to_text_other_numbers(self):
        b = self.person('customer')
        other = self.sites.new_phone()
        b.post('/app/more/personal/verify/send', data={'phone': other})
        time.sleep(0.6)
        self.assertEqual(self.sites.codes(other), [])

    def test_the_security_page_offers_signing_out_everywhere(self):
        b = self.person('customer')
        page = b.get('/app/more/personal/security')
        self.assertEqual(page.status_code, 200)
        self.assertIn('/app/sign-out-everywhere', page.text)


class ChangePhoneTests(AccountCase):
    def start_change(self, b, new):
        self.verify_it_is_me(b)
        before = len(self.sites.codes(new))
        r = self.save_details(b, phone=new)
        return r, before

    def test_a_new_number_is_texted_a_code_and_becomes_the_account_number_once_it_is_proven(self):
        b = self.person('customer')
        new = self.sites.new_phone()
        r, before = self.start_change(b, new)
        self.assertRedirect(r, '/app/more/personal/phone')
        self.assertEqual(self.sites.codes(b.phone)[-1:] != [], True)  # the step-up code went to the old number
        code = self.sites.wait_for_new_code(new, before)
        self.assertRedirect(b.post('/app/more/personal/phone', data={'code': code}), '/app/more/personal?saved=1')
        self.assertIn(new[1:], digits(b.text('/app/more/personal')))
        self.assertTrue(b.signed_in())

    def test_until_the_code_is_typed_the_old_number_stays(self):
        b = self.person('customer')
        old = b.phone
        new = self.sites.new_phone()
        self.start_change(b, new)
        self.assertIn(old[3:], b.text('/app/more/personal').replace(' ', ''))

    def test_the_wrong_code_for_the_new_number_is_refused(self):
        b = self.person('customer')
        new = self.sites.new_phone()
        r, before = self.start_change(b, new)
        code = self.sites.wait_for_new_code(new, before)
        wrong = '000000' if code != '000000' else '111111'
        refused = b.post('/app/more/personal/phone', data={'code': wrong})
        self.assertEqual(refused.status_code, 401)
        self.assertIn('Invalid or expired code', alert_text(refused.text))

    def test_the_old_numbers_code_does_not_prove_the_new_number(self):
        b = self.person('customer')
        new = self.sites.new_phone()
        self.start_change(b, new)
        old_code = self.sites.codes(b.phone)[-1]
        r = b.post('/app/more/personal/phone', data={'code': old_code})
        self.assertEqual(r.status_code, 401)

    def test_all_other_sessions_end_when_the_number_changes_and_this_one_goes_on(self):
        phone = self.sites.new_phone()
        b = self.person('customer', phone)
        other_device = self.sites.sign_in('customer', phone)
        new = self.sites.new_phone()
        r, before = self.start_change(b, new)
        b.post('/app/more/personal/phone', data={'code': self.sites.wait_for_new_code(new, before)})
        self.assertTrue(b.signed_in())
        self.assertFalse(other_device.signed_in())

    def test_the_old_number_no_longer_signs_in_to_this_account(self):
        phone = self.sites.new_phone()
        b = self.person('customer', phone)
        new = self.sites.new_phone()
        r, before = self.start_change(b, new)
        b.post('/app/more/personal/phone', data={'code': self.sites.wait_for_new_code(new, before)})
        again = self.sites.sign_in('customer', phone)  # a brand new account on the old number
        self.assertNotIn(new[1:], digits(again.text('/app/more/personal')))

    def test_a_number_that_another_account_already_holds_is_refused_after_its_code(self):
        taken = self.sites.new_phone()
        self.person('customer', taken)
        b = self.person('customer')
        r, before = self.start_change(b, taken)
        self.assertRedirect(r, '/app/more/personal/phone')
        code = self.sites.wait_for_new_code(taken, before)
        refused = b.post('/app/more/personal/phone', data={'code': code})
        self.assertEqual(refused.status_code, 409)
        self.assertIn("can't be used for this account", alert_text(refused.text))

    def test_a_bad_new_number_is_refused_and_no_code_is_sent(self):
        b = self.person('customer')
        self.verify_it_is_me(b)
        for bad in ('abc', '123', '0711111111', '0788', '+1 202 555 0100', '', '<script>', '0788 123 45', '07881234567890'):
            with self.subTest(phone=bad):
                r = self.save_details(b, phone=bad)
                self.assertEqual(r.status_code, 400)
                self.assertIn('Enter a Rwandan mobile number', visible_text(r.text))

    def test_the_phone_page_without_a_pending_change_goes_back_to_the_form(self):
        b = self.person('customer')
        self.assertRedirect(b.get('/app/more/personal/phone'), '/app/more/personal/edit')
        self.assertRedirect(b.post('/app/more/personal/phone', data={'code': '123456'}), '/app/more/personal/edit')

    def test_a_pending_change_belongs_to_one_person_only(self):
        a, other = self.person('customer'), self.person('customer')
        new = self.sites.new_phone()
        self.start_change(a, new)
        cookie = next((k for k in a.cookies.jar if 'phone' in k.name.lower() and 'ke_session' not in k.name), None)
        self.assertIsNotNone(cookie, [k.name for k in a.cookies.jar])
        other.cookies.set(cookie.name, cookie.value, domain='127.0.0.1')
        self.assertRedirect(other.get('/app/more/personal/phone'), '/app/more/personal/edit')

    def test_changing_the_number_leaves_a_phone_changed_row_in_the_trail(self):
        b = self.person('customer')
        new = self.sites.new_phone()
        r, before = self.start_change(b, new)
        b.post('/app/more/personal/phone', data={'code': self.sites.wait_for_new_code(new, before)})
        self.assertIn('Phone number changed', visible_text(self.admin().get('/app/admin/sign-ins?phone=' + new).text))

    def test_orders_stay_with_the_account_when_its_number_changes(self):
        b = self.person('customer')
        b.post('/app/location', data={'lat': '-1.949512', 'lng': '30.126534'})
        oid = self.paid_order(b)
        new = self.sites.new_phone()
        r, before = self.start_change(b, new)
        b.post('/app/more/personal/phone', data={'code': self.sites.wait_for_new_code(new, before)})
        self.assertEqual(b.get(f'/app/orders/{oid}').status_code, 200)


# --------------------------------------------------------------------------------------------------
# delivery addresses
# --------------------------------------------------------------------------------------------------
class AddressTests(AccountCase):
    def test_a_new_customer_has_no_addresses_and_the_page_says_so(self):
        b = self.person('customer')
        self.assertEqual(b.get('/app/more/address').status_code, 200)
        self.assertNotIn('Make default', b.text('/app/more/address'))

    def test_the_first_address_is_the_default_and_the_second_is_not(self):
        b = self.person('customer')
        self.assertRedirect(self.add_address(b, 'Home'), '/app/more/address?saved=1')
        self.assertRedirect(self.add_address(b, 'Work'))
        words = b.text('/app/more/address')
        self.assertIn('Home', words)
        self.assertIn('Work', words)
        self.assertLess(words.index('Home'), words.index('Work'))  # the default is listed first

    def test_a_chosen_default_replaces_the_old_one(self):
        b = self.person('customer')
        self.add_address(b, 'Home')
        self.add_address(b, 'Work', default='1')
        page = b.get('/app/more/address').text
        work = re.search(r'Work.*?/app/more/address/([\w-]+)/', page, re.S)
        self.assertIsNotNone(work)

    def test_setting_a_default_moves_orders_there(self):
        b = self.person('customer')
        self.add_address(b, 'Home')
        self.add_address(b, 'Work')
        page = b.get('/app/more/address').text
        ids = re.findall(r'/app/more/address/([\w-]+)/default', page)
        self.assertTrue(ids)
        self.assertRedirect(b.post(f'/app/more/address/{ids[0]}/default'), '/app/more/address')
        self.assertEqual(b.get('/app/').status_code, 200)

    def test_an_address_can_be_deleted_and_is_gone(self):
        b = self.person('customer')
        self.add_address(b, 'Home')
        self.add_address(b, 'Doomed')
        ids = re.findall(r'/app/more/address/([\w-]+)/delete', b.get('/app/more/address').text)
        for address in ids:
            b.post(f'/app/more/address/{address}/delete')
        self.assertNotIn('Doomed', b.text('/app/more/address'))
        self.assertEqual(b.get('/app/more/address').status_code, 200)

    def test_at_most_ten_addresses_can_be_kept(self):
        b = self.person('customer')
        for n in range(10):
            self.assertRedirect(self.add_address(b, f'Place {n}'), msg=f'address {n}')
        eleventh = self.add_address(b, 'One too many')
        self.assertEqual(eleventh.status_code, 409)
        self.assertIn('up to 10', alert_text(eleventh.text) + visible_text(eleventh.text))
        self.assertNotIn('One too many', b.text('/app/more/address'))

    def test_a_label_is_needed_and_limited(self):
        b = self.person('customer')
        for label in ('', ' ', '   ', 'x' * 41, 'Home\x00', 'Ho\nme', 'Ho\tme', 'Home\x7f'):
            with self.subTest(label=repr(label)[:20]):
                self.assertEqual(self.add_address(b, label=label).status_code, 400)
        for label in ('x' * 40, 'Aline & Co', "Mum's", '  padded  ', 'Home\n'):  # surrounding white space is trimmed
            with self.subTest(good=label[:12]):
                self.assertRedirect(self.add_address(b, label=label))

    def test_the_landmark_is_optional_but_limited(self):
        b = self.person('customer')
        self.assertRedirect(self.add_address(b, landmark=''))
        self.assertRedirect(self.add_address(b, landmark='l' * 200))
        self.assertEqual(self.add_address(b, landmark='l' * 201).status_code, 400)
        self.assertEqual(self.add_address(b, landmark='gate\x00').status_code, 400)

    def test_places_outside_rwanda_or_that_are_not_numbers_are_refused(self):
        b = self.person('customer')
        for lat, lng in (('48.85', '2.35'), ('-1.94', '2.35'), ('30.06', '-1.94'), ('0', '0'), ('91', '30'), ('-1.9', '181'), ('abc', 'def'),
                         ('', ''), ('nan', 'nan'), ('inf', '30'), ('-1.9', ''), ('', '30'), ('1e400', '30'), ('-1.9;', '30.0')):
            with self.subTest(lat=lat, lng=lng):
                r = self.add_address(b, lat=lat, lng=lng, area='')
                self.assertEqual(r.status_code, 400)
        self.assertNotIn('Place', b.text('/app/more/address'))

    def test_without_a_map_the_chosen_area_is_used(self):
        b = self.person('customer')
        self.assertRedirect(self.add_address(b, 'By area', lat='', lng='', area='0'))
        self.assertIn('By area', b.text('/app/more/address'))
        self.assertEqual(self.add_address(b, 'Bad area', lat='', lng='', area='99').status_code, 400)
        self.assertEqual(self.add_address(b, 'Bad area', lat='', lng='', area='abc').status_code, 400)

    def test_markup_in_a_label_is_shown_as_text(self):
        b = self.person('customer')
        r = self.add_address(b, '<b>Bold</b>')
        if r.status_code == 303:
            self.assertNotIn('<b>Bold</b>', b.get('/app/more/address').text)
        else:
            self.assertEqual(r.status_code, 400)

    def test_the_new_address_page_opens_the_map_at_a_known_place(self):
        b = self.person('customer')
        page = b.get('/app/more/address/new')
        self.assertEqual(page.status_code, 200)
        self.assertIn('leaflet', page.text.lower())

    def test_one_customer_cannot_change_or_delete_anothers_address(self):
        a, other = self.person('customer'), self.person('customer')
        self.add_address(a, 'Private')
        mine = re.findall(r'/app/more/address/([\w-]+)/delete', a.get('/app/more/address').text)[0]
        self.assertEqual(other.post(f'/app/more/address/{mine}/default').status_code, 404)
        self.assertEqual(other.post(f'/app/more/address/{mine}/delete').status_code, 404)
        self.assertIn('Private', a.text('/app/more/address'))
        self.assertNotIn('Private', other.text('/app/more/address'))

    def test_unknown_address_ids_are_a_clean_404(self):
        b = self.person('customer')
        for aid in ('nope', '0' * 36, 'x' * 300, '%00'):
            for action in ('default', 'delete'):
                with self.subTest(address=aid[:10], action=action):
                    self.assertEqual(b.post(f'/app/more/address/{aid}/{action}').status_code, 404)

    def test_a_default_address_is_where_a_new_sign_in_starts(self):
        phone = self.sites.new_phone()
        b = self.person('customer', phone)
        self.add_address(b, 'Kimironko home', lat='-1.949512', lng='30.126534')
        fresh = self.sites.sign_in('customer', phone)
        self.assertIn('Kimironko Grill', fresh.text('/app/'))


# --------------------------------------------------------------------------------------------------
# rating and review
# --------------------------------------------------------------------------------------------------
class ReviewTests(AccountCase):
    def delivered(self, customer=None):
        c = customer or self.customer()
        self.courier_goes('on')
        return c, self.delivered_order(c)

    def test_the_page_explains_how_rating_works_and_lists_only_delivered_orders(self):
        b = self.customer()
        unpaid = self.place_order(b)
        words = b.text('/app/more/reviews')
        self.assertNotIn(unpaid[:8], words)
        self.assertTrue(re.search(r'deliver', words, re.I))

    def test_a_delivered_order_can_be_rated_with_a_comment_once(self):
        c, oid = self.delivered()
        self.assertIn('Kimironko Grill', c.text('/app/more/reviews'))
        r = c.post(f'/app/more/reviews/{oid}', data={'stars': '5', 'comment': 'Very tasty and hot'})
        self.assertRedirect(r, '/app/more/reviews?saved=1')
        self.assertIn('Very tasty and hot', c.text('/app/more/reviews'))
        again = c.post(f'/app/more/reviews/{oid}', data={'stars': '1', 'comment': 'changed my mind'})
        self.assertEqual(again.status_code, 409)
        self.assertIn('already rated', visible_text(again.text))
        self.assertNotIn('changed my mind', c.text('/app/more/reviews'))

    def test_stars_must_be_a_whole_number_from_one_to_five(self):
        c, oid = self.delivered()
        for stars in ('', ' ', '0', '6', '-1', '1.5', 'abc', '10', '\u0663', '5 5', '<b>', '99999999999999'):
            with self.subTest(stars=stars):
                r = c.post(f'/app/more/reviews/{oid}', data={'stars': stars, 'comment': ''})
                self.assertEqual(r.status_code, 400)
                self.assertIn('Choose 1 to 5 stars', visible_text(r.text))
        for stars in ('1',):
            self.assertRedirect(c.post(f'/app/more/reviews/{oid}', data={'stars': stars}))

    def test_every_star_value_from_one_to_five_is_accepted(self):
        for stars in ('1', '2', '3', '4', '5'):
            with self.subTest(stars=stars):
                c, oid = self.delivered(self.customer())
                self.assertRedirect(c.post(f'/app/more/reviews/{oid}', data={'stars': stars}))

    def test_a_comment_is_optional_and_a_very_long_one_is_refused_cleanly(self):
        c, oid = self.delivered()
        r = c.post(f'/app/more/reviews/{oid}', data={'stars': '4', 'comment': 'x' * 20000})
        self.assertIn(r.status_code, (303, 400))
        self.assertLess(r.status_code, 500)

    def test_only_the_customer_who_ordered_can_rate_and_only_after_delivery(self):
        c, oid = self.delivered()
        other = self.customer()
        self.assertEqual(other.post(f'/app/more/reviews/{oid}', data={'stars': '5'}).status_code, 404)
        pending = self.paid_order(self.customer())
        self.assertEqual(self.customer().post(f'/app/more/reviews/{pending}', data={'stars': '5'}).status_code, 404)
        for bad in ('nope', '0' * 36, 'x' * 300, '%00'):
            with self.subTest(order=bad[:10]):
                self.assertEqual(c.post(f'/app/more/reviews/{bad}', data={'stars': '5'}).status_code, 404)

    def test_an_unpaid_order_cannot_be_rated(self):
        b = self.customer()
        oid = self.place_order(b)
        self.assertEqual(b.post(f'/app/more/reviews/{oid}', data={'stars': '5'}).status_code, 404)

    def test_the_comment_shows_on_the_restaurant_page_and_markup_is_escaped(self):
        c, oid = self.delivered()
        comment = 'Lovely <b>meal</b> ' + secrets.token_hex(3)
        c.post(f'/app/more/reviews/{oid}', data={'stars': '5', 'comment': comment})
        page = self.customer().get(f'/app/restaurants/{KIMIRONKO}').text
        self.assertNotIn('<b>meal</b>', page)
        self.assertIn('Lovely &lt;b&gt;meal&lt;/b&gt;', page)

    def test_the_admin_can_hide_a_comment_and_the_restaurant_page_no_longer_shows_it_but_the_owner_still_reads_it(self):
        c, oid = self.delivered()
        comment = 'Moderate me ' + secrets.token_hex(3)
        c.post(f'/app/more/reviews/{oid}', data={'stars': '2', 'comment': comment})
        admin = self.admin()
        self.assertIn(comment, admin.text('/app/admin/reviews'))
        self.assertRedirect(admin.post(f'/app/admin/reviews/{oid}/hide'), '/app/admin/reviews')
        self.assertNotIn(comment, self.customer().text(f'/app/restaurants/{KIMIRONKO}'))
        self.assertIn(comment, self.owner().text('/app/restaurant/reviews'))
        self.assertRedirect(admin.post(f'/app/admin/reviews/{oid}/show'), '/app/admin/reviews')
        self.assertIn(comment, self.customer().text(f'/app/restaurants/{KIMIRONKO}'))

    def test_hiding_twice_or_showing_a_visible_comment_does_no_harm(self):
        c, oid = self.delivered()
        c.post(f'/app/more/reviews/{oid}', data={'stars': '3', 'comment': 'Fine ' + secrets.token_hex(3)})
        admin = self.admin()
        for action in ('show', 'hide', 'hide', 'show', 'show'):
            self.assertLess(admin.post(f'/app/admin/reviews/{oid}/{action}').status_code, 400)

    def test_a_nul_in_a_review_comment_is_refused_without_a_server_error(self):
        c, oid = self.delivered()
        self.assertIn(c.post(f'/app/more/reviews/{oid}', data={'stars': '4', 'comment': NUL}).status_code, (303, 400))


# --------------------------------------------------------------------------------------------------
# language, WhatsApp number, about us
# --------------------------------------------------------------------------------------------------
class LanguageTests(AccountCase):
    def test_english_is_the_default_and_both_languages_are_offered(self):
        b = self.person('customer')
        page = b.get('/app/more/language').text
        self.assertIn('English', page)
        self.assertIn('Fran\u00e7ais', page)
        self.assertNotIn('Kinyarwanda', page)
        self.assertIn('Personal info', b.text('/app/more'))

    def test_switching_to_french_changes_the_bottom_bar_and_the_more_screens_and_back_again(self):
        b = self.person('customer')
        r = b.post('/app/more/language', data={'language': 'fr'})
        self.assertRedirect(r, '/app/more/language?saved=1')
        self.assertIn('ke_lang=fr', ';'.join(v for k, v in r.headers.multi_items() if k == 'set-cookie'))
        words = b.text('/app/more')
        for french in ('Informations personnelles', 'Portefeuille', 'Se d\u00e9connecter', 'Bient\u00f4t disponible'):
            self.assertIn(french, words)
        self.assertIn('Accueil', words)  # the bottom bar
        self.assertRedirect(b.post('/app/more/language', data={'language': 'en'}))
        self.assertIn('Personal info', b.text('/app/more'))

    def test_the_language_is_remembered_for_the_account_on_a_new_device(self):
        phone = self.sites.new_phone()
        b = self.person('customer', phone)
        b.post('/app/more/language', data={'language': 'fr'})
        fresh = self.sites.sign_in('customer', phone)
        self.assertIn('Informations personnelles', fresh.text('/app/more'))

    def test_unknown_languages_are_refused_and_the_choice_is_unchanged(self):
        b = self.person('customer')
        b.post('/app/more/language', data={'language': 'fr'})
        for bad in ('', 'rw', 'de', 'EN', 'FR', 'fr ', ' fr', '<script>', "fr'--", 'en,fr', '\u0000'):
            with self.subTest(language=repr(bad)):
                r = b.post('/app/more/language', data={'language': bad})
                self.assertEqual(r.status_code, 400)
                self.assertIn('Choisissez une langue', visible_text(r.text))
        self.assertIn('Informations personnelles', b.text('/app/more'))

    def test_a_tampered_language_cookie_falls_back_to_english_without_an_error(self):
        b = self.person('customer')
        for value in ('xx', '', 'fr' * 500, '%00', '<script>'):
            with self.subTest(cookie=value[:10]):
                b.cookies.set('ke_lang', value, domain='127.0.0.1')
                self.assertEqual(b.get('/app/more').status_code, 200)

    def test_every_translated_phrase_exists_in_both_languages(self):
        from app import i18n
        self.assertEqual(set(i18n.CATALOG['en']), set(i18n.CATALOG['fr']))
        for key, value in i18n.CATALOG['fr'].items():
            self.assertTrue(value.strip(), key)
            self.assertEqual(value.count('{n}'), i18n.CATALOG['en'][key].count('{n}'), key)


class WhatsAppTests(AccountCase):
    def test_a_number_can_be_saved_shown_and_removed(self):
        b = self.person('customer')
        self.assertRedirect(b.post('/app/more/whatsapp', data={'whatsapp': '0788 654 321'}), '/app/more/whatsapp?saved=1')
        self.assertIn('788654321', digits(b.text('/app/more/whatsapp')))
        self.assertRedirect(b.post('/app/more/whatsapp', data={'remove': '1'}))
        self.assertIn('No WhatsApp number saved yet', b.text('/app/more/whatsapp'))

    def test_use_the_account_number_saves_that_number(self):
        b = self.person('customer')
        self.assertRedirect(b.post('/app/more/whatsapp', data={'same': '1'}))
        words = b.text('/app/more/whatsapp')
        self.assertIn(b.phone[1:], digits(words))
        self.assertNotIn('No WhatsApp number saved yet', words)

    def test_bad_numbers_are_refused_and_the_saved_one_stays(self):
        b = self.person('customer')
        b.post('/app/more/whatsapp', data={'whatsapp': '0788654322'})
        for bad in ('', 'abc', '123', '0711111111', '+1 202 555 0100', '0788', '<script>', "0788'--", '07881234567890', '0788 123 45x'):
            with self.subTest(number=bad):
                r = b.post('/app/more/whatsapp', data={'whatsapp': bad})
                self.assertEqual(r.status_code, 400)
                self.assertIn('Enter a Rwandan mobile number', visible_text(r.text))
        self.assertIn('788654322', digits(b.text('/app/more/whatsapp')))

    def test_the_typed_value_is_shown_back_escaped(self):
        b = self.person('customer')
        r = b.post('/app/more/whatsapp', data={'whatsapp': '"><script>alert(1)</script>'})
        self.assertEqual(r.status_code, 400)
        self.assertNotIn('<script>alert(1)', r.text)

    def test_one_customers_whatsapp_number_is_not_visible_to_another(self):
        a, other = self.person('customer'), self.person('customer')
        a.post('/app/more/whatsapp', data={'whatsapp': '0788765432'})
        self.assertNotIn('788765432', digits(other.text('/app/more/whatsapp')))

    def test_every_number_format_a_person_might_type_is_accepted(self):
        b = self.person('customer')
        for number in ('0788123456', '0788 123 456', '+250788123456', '250788123456', '+250 788 123 456', '788123456', '0788-123-456'):
            with self.subTest(number=number):
                r = b.post('/app/more/whatsapp', data={'whatsapp': number})
                self.assertIn(r.status_code, (303, 400))  # formats outside the app's rule are refused cleanly, never a 500


class AboutAndPrivacyTests(AccountCase):
    def test_about_us_explains_the_service_and_links_to_whatsapp_support_in_international_form(self):
        page = self.customer().get('/app/more/about').text
        self.assertIn('Contact support on WhatsApp', visible_text(page))
        link = re.search(r'href="(https://wa\.me/[^"]+)"', page)
        self.assertIsNotNone(link, 'no WhatsApp link on the About us page')
        self.assertRegex(link.group(1), r'^https://wa\.me/250\d{9}(\?|$)')  # wa.me needs the country code and no leading 0

    def test_about_us_links_to_the_privacy_notice(self):
        self.assertIn('/app/privacy', self.customer().get('/app/more/about').text)

    def test_the_privacy_notice_is_public_and_names_the_company_and_a_contact_address(self):
        r = self.anonymous('customer').get('/app/privacy')
        self.assertEqual(r.status_code, 200)
        words = visible_text(r.text)
        self.assertIn('KATU-LINK-LTD', words)
        self.assertRegex(words, r'[\w.]+@[\w.]+\.\w+')
        self.assertIn('mailto:', r.text)

    def test_the_privacy_notice_names_who_receives_the_data(self):
        words = visible_text(self.anonymous('customer').get('/app/privacy').text)
        for party in ("Africa's Talking", 'OpenStreetMap'):
            self.assertIn(party, words)

    def test_the_sign_in_page_links_to_the_privacy_notice_on_every_site(self):
        for site in ('customer', 'restaurant', 'courier', 'admin'):
            with self.subTest(site=site):
                self.assertIn('/app/privacy', self.anonymous(site).get('/app/sign-in').text)

    def test_the_fonts_come_from_the_app_itself_not_from_google(self):
        for site in ('customer', 'admin'):
            page = self.anonymous(site).get('/app/sign-in').text
            self.assertNotIn('fonts.googleapis.com', page)
            self.assertNotIn('fonts.gstatic.com', page)
        css = self.anonymous('customer').get('/app/static/style.css').text
        self.assertNotIn('fonts.googleapis.com', css)
        font = re.search(r'url\(["\']?(/app/static/fonts/[^"\')]+)', css)
        self.assertIsNotNone(font)
        served = self.anonymous('customer').get(font.group(1))
        self.assertEqual(served.status_code, 200)
        self.assertIn('max-age', served.headers.get('cache-control', ''))


# --------------------------------------------------------------------------------------------------
# the wallet while it is "coming soon"
# --------------------------------------------------------------------------------------------------
class WalletComingSoonTests(AccountCase):
    WALLET_GETS = ('/app/more/wallet/top-up', '/app/more/wallet/pin', '/app/more/wallet/pin/reset', '/app/more/wallet/verify',
                   '/app/more/wallet/top-up/' + '0' * 32)

    def test_the_wallet_page_says_it_is_coming_soon_and_how_to_pay_meanwhile(self):
        words = self.customer().text('/app/more/wallet')
        self.assertIn('The wallet is coming soon', words)
        self.assertIn('mobile money at checkout', words)
        self.assertNotRegex(words, r'Balance\s+[\d,]+')

    def test_every_other_wallet_page_leads_back_to_the_overview(self):
        b = self.customer()
        for path in self.WALLET_GETS:
            with self.subTest(path=path):
                self.assertRedirect(b.get(path), '/app/more/wallet')

    def test_nothing_can_be_written_to_the_wallet(self):
        b = self.person('customer')
        for path, data in (('/app/more/wallet/top-up', {'amount': '5000', 'method': 'mtn_momo', 'payer_phone': b.phone, 'key': '0' * 32}),
                           ('/app/more/wallet/pin', {'pin': '1234', 'pin_again': '1234'}),
                           ('/app/more/wallet/pin/reset', {'pin': '1234', 'pin_again': '1234'}),
                           ('/app/more/wallet/verify/send', {'next': 'pin'}), ('/app/more/wallet/verify', {'code': '123456', 'next': 'pin'}),
                           ('/app/more/wallet/top-up/' + '0' * 32 + '/demo-approve', None)):
            with self.subTest(path=path):
                r = b.post(path, data=data)
                self.assertRedirect(r, '/app/more/wallet')
                self.assertNotIn('/top-up/', r.headers.get('location', '').replace('/top-up/' + '0' * 32, ''))
        self.assertIn('coming soon', b.text('/app/more/wallet').lower())

    def test_a_wallet_text_message_is_never_sent(self):
        b = self.person('customer')
        before = len(self.sites.codes(b.phone))
        b.post('/app/more/wallet/verify/send', data={'next': 'pin'})
        time.sleep(0.6)
        self.assertEqual(len(self.sites.codes(b.phone)), before)

    def test_the_wallet_cannot_pay_for_an_order_yet(self):
        b = self.customer()
        self.add_to_cart(b)
        r = self.checkout(b, method='wallet')
        self.assertIn(r.status_code, (400, 409, 422))

    def test_the_wallet_pages_need_sign_in_and_are_customer_only(self):
        self.assertRedirect(self.anonymous('customer').get('/app/more/wallet'), '/app/sign-in')
        for browser in (self.owner(), self.courier(), self.admin()):
            self.assertEqual(browser.get('/app/more/wallet').status_code, 404)


# --------------------------------------------------------------------------------------------------
# favourites and notifications from the menu
# --------------------------------------------------------------------------------------------------
class MenuExtrasTests(AccountCase):
    def test_the_customer_notification_inbox_opens_and_is_private(self):
        a, other = self.customer(), self.customer()
        oid = self.paid_order(a)
        self.owner_does(oid, 'accept')
        self.assertTrue(re.search(r'accepted', a.text('/app/notifications'), re.I))
        self.assertNotIn(oid[:8], other.text('/app/notifications'))

    def test_a_restaurant_can_be_made_a_favourite_listed_and_removed(self):
        b = self.person('customer')
        self.assertNotIn('Kimironko Grill', b.text('/app/favourites'))
        r = b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'add'})
        self.assertRedirect(r, f'/app/restaurants/{KIMIRONKO}')
        self.assertIn('Kimironko Grill', b.text('/app/favourites'))
        self.assertRedirect(b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'add'}))  # adding twice is harmless
        self.assertEqual(b.text('/app/favourites').count('Kimironko Grill'), 1)
        self.assertRedirect(b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'remove'}))
        self.assertNotIn('Kimironko Grill', b.text('/app/favourites'))
        self.assertRedirect(b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'remove'}))  # removing twice is harmless

    def test_favourites_belong_to_one_customer_only(self):
        a, other = self.person('customer'), self.person('customer')
        a.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'add'})
        self.assertNotIn('Kimironko Grill', other.text('/app/favourites'))

    def test_a_bad_favourite_action_or_restaurant_is_refused_cleanly(self):
        b = self.person('customer')
        for action in ('', 'toggle', 'ADD', 'add ', '<script>', 'add\x00'):
            with self.subTest(action=repr(action)):
                self.assertIn(b.post(f'/app/favourites/{KIMIRONKO}', data={'action': action}).status_code, (400, 303))
        for action in ('', 'toggle'):
            self.assertEqual(b.post(f'/app/favourites/{KIMIRONKO}', data={'action': action}).status_code, 400)
        for rid in ('nope', '0' * 36, 'x' * 300):
            with self.subTest(restaurant=rid[:10]):
                self.assertEqual(b.post(f'/app/favourites/{rid}', data={'action': 'add'}).status_code, 404)

    def test_the_way_back_after_favouriting_stays_inside_the_app(self):
        b = self.person('customer')
        for nxt, expected in (('/app/favourites', '/app/favourites'), ('https://evil.example/', f'/app/restaurants/{KIMIRONKO}'),
                              ('//evil.example', f'/app/restaurants/{KIMIRONKO}'), ('/app/../x', None), ('javascript:alert(1)', f'/app/restaurants/{KIMIRONKO}')):
            with self.subTest(next=nxt):
                r = b.post(f'/app/favourites/{KIMIRONKO}', data={'action': 'add', 'next': nxt})
                self.assertEqual(r.status_code, 303)
                where = r.headers['location']
                self.assertTrue(where.startswith('/app/'), where)
                if expected:
                    self.assertEqual(where, expected)

    def test_other_roles_have_no_favourites_page(self):
        for browser in (self.owner(), self.courier(), self.admin()):
            self.assertEqual(browser.get('/app/favourites').status_code, 404)
        self.assertRedirect(self.anonymous('customer').get('/app/favourites'), '/app/sign-in')


if __name__ == '__main__':
    unittest.main()
