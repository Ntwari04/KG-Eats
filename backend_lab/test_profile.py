"""More > Personal info: the overview, editing details behind an SMS code, changing the phone number, and Security.

There is no password in this app (people sign in with a code texted to their phone), so "confirm it's you" is a fresh
code to the number on the account, good for ten minutes (a "step-up"). Changing the phone number also needs a code sent
to the NEW number. The pure checks (validation) always run; the page tests need Postgres.
"""
import html
import re
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import profile  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:  # the pure checks still run
    sa = None

TODAY = date(2026, 12, 3)


class ValidationTests(unittest.TestCase):
    def check(self, **fields):
        base = {'full_name': '', 'email': '', 'date_of_birth': '', 'gender': '', 'phone': '0788123456'}
        base.update(fields)
        return profile.clean_details(base, TODAY)

    def test_everything_optional_may_be_left_empty(self):
        values, errors = self.check()
        self.assertEqual(errors, {})
        self.assertEqual(values, {'full_name': None, 'email': None, 'date_of_birth': None, 'gender': None,
                                  'phone': '+250788123456'})

    def test_a_name_is_trimmed_and_its_spaces_collapsed(self):
        self.assertEqual(self.check(full_name='  Aline   Uwase ')[0]['full_name'], 'Aline Uwase')

    def test_names_with_accents_hyphens_apostrophes_and_dots_are_fine(self):
        for name in ('Zoë Niyonsenga-Mukamana', "O'Neil Habimana", 'Jean D. Kamanzi', 'Ai'):
            self.assertEqual(self.check(full_name=name)[1], {}, name)

    def test_bad_names_are_refused(self):
        for name in ('A', 'x' * 61, 'Aline 2', '<script>', 'Aline;DROP', 'Aline\nUwase', '12345', '--', '...'):
            self.assertIn('full_name', self.check(full_name=name)[1], repr(name))

    def test_an_email_is_lower_cased_and_must_look_like_one(self):
        self.assertEqual(self.check(email=' ALINE@Example.COM ')[0]['email'], 'aline@example.com')
        for bad in ('a@b', 'aline', '@x.com', 'a b@x.com', 'a@x.c', '<a@x.com>', 'a@@x.com', 'a' * 120 + '@x.com'):
            self.assertIn('email', self.check(email=bad)[1], bad)

    def test_an_email_with_invisible_characters_or_an_empty_domain_part_is_refused(self):
        for bad in ('a@b.c\u200bom', 'a\u200b@b.com', '\u202ea@b.com', 'a@b.com\u2028x', 'a@b.\u00a0com', 'a@b..com', 'a@.b.com',
                    'a@b.com.', 'a@b.c\x00om', 'a@b.c\u0085om'):
            self.assertIn('email', self.check(email=bad)[1], repr(bad))
        for good in ('a@b.co', 'first.last+tag@sub.example.com', 'caf\u00e9@example.rw', 'a@b-c.example.org'):
            self.assertEqual(self.check(email=good)[1], {}, good)

    def test_a_birth_date_must_be_a_real_past_date_for_someone_13_to_120(self):
        self.assertEqual(self.check(date_of_birth='2000-02-29')[0]['date_of_birth'], date(2000, 2, 29))
        self.assertEqual(self.check(date_of_birth='2013-12-03')[1], {})   # exactly 13 today
        self.assertEqual(self.check(date_of_birth='1905-12-04')[1], {})   # 120
        for bad in ('2013-12-04', '1905-12-03', '2027-01-01', '2001-02-29', '2000-13-01', '2000-2-9', '20000229',
                    'yesterday', '2000-01-01T00:00', '0000-01-01'):
            self.assertIn('date_of_birth', self.check(date_of_birth=bad)[1], bad)

    def test_gender_is_one_of_the_four_answers(self):
        for good in profile.GENDERS:
            self.assertEqual(self.check(gender=good)[0]['gender'], good)
        self.assertEqual(set(profile.GENDERS), {'female', 'male', 'other', 'prefer_not_to_say'})
        self.assertIn('gender', self.check(gender='robot')[1])

    def test_the_phone_is_required_and_normalised(self):
        self.assertEqual(self.check(phone='+250 788 123 456')[0]['phone'], '+250788123456')
        for bad in ('', '123', '0588123456', 'abc'):
            self.assertIn('phone', self.check(phone=bad)[1], bad)

    def test_every_problem_is_reported_at_once_and_none_repeats_what_was_typed(self):
        values, errors = self.check(full_name='<b>', email='nope', date_of_birth='x', gender='z', phone='1')
        self.assertEqual(set(errors), {'full_name', 'email', 'date_of_birth', 'gender', 'phone'})
        for message in errors.values():
            self.assertNotIn('<b>', message)

    def test_input_that_is_not_text_is_refused_and_a_missing_field_counts_as_empty(self):
        for value in (5, ['a'], b'x'):
            _, errors = profile.clean_details({k: value for k in ('full_name', 'email', 'date_of_birth', 'gender', 'phone')}, TODAY)
            self.assertEqual(set(errors), {'full_name', 'email', 'date_of_birth', 'gender', 'phone'}, repr(value))
        values, errors = profile.clean_details({}, TODAY)
        self.assertEqual(set(errors), {'phone'})
        self.assertEqual((values['full_name'], values['email'], values['date_of_birth'], values['gender']), (None,) * 4)


def visible(fragment):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', fragment))).strip()


@unittest.skipUnless(READY, SKIP)
class PersonalInfoTests(PageHarness, unittest.TestCase):
    URL = '/app/more/personal'

    def uid(self, b):
        return self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]

    def user_row(self, b):
        return self.one('SELECT full_name, email, date_of_birth, gender, phone FROM users WHERE id = :i', i=self.uid(b))

    def events(self, phone):
        with self.engine.connect() as c:
            return [r[0] for r in c.execute(sa.text('SELECT event FROM auth_events WHERE phone = :p ORDER BY id'), {'p': phone})]

    def step_up(self, b):
        r = b.post(f'{self.URL}/verify/send')
        self.assertEqual(r.status_code, 200, r.text)
        r = b.post(f'{self.URL}/verify', data={'code': self.sender.last(b.phone)})
        self.assertEqual((r.status_code, r.headers.get('location')), (303, f'{self.URL}/edit'), r.text)

    def good(self, **over):
        data = {'full_name': 'Aline Uwase', 'email': 'aline@example.com', 'date_of_birth': '1995-03-14',
                'gender': 'female'}
        data.update(over)
        return data

    def edit(self, b, **over):
        data = self.good(**over)
        data.setdefault('phone', b.phone)
        return b.post(f'{self.URL}/edit', data=data)

    # --- overview and the sub-navigation --------------------------------------------------------------------------
    def test_the_overview_says_not_set_for_what_is_missing(self):
        b = self.browser()
        page = b.get(self.URL).text
        self.assertEqual(page.count('Not set'), 4)  # name, email, birth date, gender
        self.assertIn(b.phone[:4] + ' 788', visible(page))

    def test_the_overview_shows_what_is_known(self):
        b = self.browser()
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE users SET full_name='Aline Uwase', email='aline@example.com', "
                              "date_of_birth='1995-03-14', gender='prefer_not_to_say' WHERE id = :i"), {'i': self.uid(b)})
        page = visible(b.get(self.URL).text)
        for needle in ('Aline Uwase', 'aline@example.com', '14 Mar 1995', 'Prefer not to say'):
            self.assertIn(needle, page)
        self.assertNotIn('Not set', page)

    def test_what_a_person_typed_is_escaped_on_the_overview(self):
        b = self.browser()
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE users SET email='<img src=x onerror=1>@x.com' WHERE id = :i"), {'i': self.uid(b)})
        self.assertNotIn('<img src=x', b.get(self.URL).text)

    def test_the_three_pages_share_a_sub_navigation_and_mark_the_current_one(self):
        b = self.browser()
        for path, current in ((self.URL, 'Overview'), (f'{self.URL}/security', 'Security')):
            page = b.get(path).text
            nav = re.search(r'(?s)<nav class="tabs tabs-wrap" aria-label="Personal info">(.*?)</nav>', page).group(1)
            links = re.findall(r'<a href="([^"]+)"([^>]*)>(.*?)</a>', nav, re.S)
            self.assertEqual([(h, visible(t)) for h, _, t in links],
                             [(self.URL, 'Overview'), (f'{self.URL}/edit', 'Edit details'), (f'{self.URL}/security', 'Security')])
            self.assertEqual([visible(t) for _, a, t in links if 'aria-current="page"' in a], [current])
            self.assertIn('href="/app/more"', page)  # a way back

    def test_a_saved_notice_shows_only_when_asked_for(self):
        b = self.browser()
        self.assertNotIn('Details saved', b.get(self.URL).text)
        self.assertIn('Details saved', b.get(f'{self.URL}?saved=1').text)

    def test_signed_out_visitors_are_sent_to_sign_in(self):
        for method, path in (('get', self.URL), ('get', f'{self.URL}/edit'), ('post', f'{self.URL}/edit'),
                             ('get', f'{self.URL}/verify'), ('post', f'{self.URL}/verify/send'),
                             ('post', f'{self.URL}/verify'), ('get', f'{self.URL}/phone'), ('post', f'{self.URL}/phone'),
                             ('get', f'{self.URL}/security')):
            r = getattr(client(self.app), method)(path, **({'data': {}} if method == 'post' else {}))
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'), (method, path))

    # --- confirming it's really them ----------------------------------------------------------------------------
    def test_editing_without_a_confirmation_sends_you_to_confirm_and_saves_nothing(self):
        b = self.browser()
        r = b.get(f'{self.URL}/edit')
        self.assertEqual((r.status_code, r.headers['location']), (303, f'{self.URL}/verify'))
        r = self.edit(b, full_name='Intruder')
        self.assertEqual((r.status_code, r.headers['location']), (303, f'{self.URL}/verify'))
        self.assertIsNone(self.user_row(b)[0])

    def test_the_confirm_page_offers_a_code_and_does_not_ask_for_one_yet(self):
        b = self.browser()
        page = b.get(f'{self.URL}/verify').text
        self.assertIn(b.phone[:4] + ' 788', visible(page))
        self.assertIn(f'action="{self.URL}/verify/send"', page)
        self.assertNotIn('name="code"', page)

    def test_sending_the_code_texts_the_number_on_the_account_and_asks_for_it(self):
        b = self.browser()
        before = len([1 for p, _ in self.sender.sent if p == b.phone])
        r = b.post(f'{self.URL}/verify/send')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len([1 for p, _ in self.sender.sent if p == b.phone]), before + 1)
        self.assertRegex(r.text, rf'<form[^>]*action="{self.URL}/verify"')
        self.assertRegex(r.text, r'<input[^>]*name="code"[^>]*inputmode="numeric"')
        self.assertNotIn(self.sender.last(b.phone), r.text)  # the code itself is never on the page

    def test_a_right_code_unlocks_editing_for_ten_minutes_in_a_safe_cookie(self):
        b = self.browser()
        b.post(f'{self.URL}/verify/send')
        r = b.post(f'{self.URL}/verify', data={'code': self.sender.last(b.phone)})
        self.assertEqual((r.status_code, r.headers['location']), (303, f'{self.URL}/edit'))
        cookie = r.headers['set-cookie'].lower()
        for flag in ('ke_stepup=', 'httponly', 'samesite=lax', 'max-age=600'):
            self.assertIn(flag, cookie)
        self.assertEqual(b.get(f'{self.URL}/edit').status_code, 200)
        self.assertIn('code_confirmed', self.events(b.phone))

    def test_a_wrong_code_is_refused_and_unlocks_nothing(self):
        b = self.browser()
        b.post(f'{self.URL}/verify/send')
        r = b.post(f'{self.URL}/verify', data={'code': '000000'})
        self.assertEqual(r.status_code, 401)
        self.assertIn('Invalid or expired code', r.text)
        self.assertRegex(r.text, r'name="code"')  # try again
        self.assertEqual(b.get(f'{self.URL}/edit').status_code, 303)

    def test_five_wrong_codes_lock_the_number(self):
        b = self.browser()
        b.post(f'{self.URL}/verify/send')
        for _ in range(5):
            b.post(f'{self.URL}/verify', data={'code': '000000'})
        r = b.post(f'{self.URL}/verify', data={'code': '000000'})
        self.assertEqual(r.status_code, 429)
        self.assertIn('Too many wrong codes', r.text)

    def test_a_code_nobody_asked_for_confirms_nothing(self):
        b = self.browser()
        r = b.post(f'{self.URL}/verify', data={'code': '123456'})
        self.assertIn(r.status_code, (401, 429))
        self.assertEqual(b.get(f'{self.URL}/edit').status_code, 303)

    def test_asking_for_too_many_codes_is_refused_with_a_message(self):
        b = self.browser()
        statuses = [b.post(f'{self.URL}/verify/send').status_code for _ in range(6)]
        self.assertEqual(statuses[-1], 429)
        self.assertIn('Too many codes requested', b.post(f'{self.URL}/verify/send').text)

    def test_a_confirmation_belongs_to_one_person_and_expires(self):
        b, other = self.browser(), self.browser()
        self.step_up(b)
        other.cookies.set('ke_stepup', b.cookies.get('ke_stepup'))  # a copy of someone else's confirmation
        self.assertEqual(other.get(f'{self.URL}/edit').status_code, 303)
        old = self.auth.sign_claims('stepup', self.uid(other), NOW - timedelta(minutes=11))
        other.cookies.set('ke_stepup', old)
        self.assertEqual(other.get(f'{self.URL}/edit').status_code, 303)
        other.cookies.set('ke_stepup', 'junk')
        self.assertEqual(other.get(f'{self.URL}/edit').status_code, 303)

    # --- editing -------------------------------------------------------------------------------------------------
    def test_the_form_has_the_five_fields_filled_with_what_is_known(self):
        b = self.browser()
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE users SET full_name='Aline Uwase', email='a@x.com', date_of_birth='1995-03-14', "
                              "gender='female' WHERE id = :i"), {'i': self.uid(b)})
        self.step_up(b)
        page = b.get(f'{self.URL}/edit').text
        self.assertRegex(page, r'<input[^>]*name="full_name"[^>]*value="Aline Uwase"')
        self.assertRegex(page, r'<input[^>]*name="email"[^>]*type="email"[^>]*value="a@x.com"|<input[^>]*type="email"[^>]*name="email"[^>]*value="a@x.com"')
        self.assertRegex(page, r'<input[^>]*type="date"[^>]*name="date_of_birth"[^>]*value="1995-03-14"|<input[^>]*name="date_of_birth"[^>]*type="date"[^>]*value="1995-03-14"')
        self.assertRegex(page, r'<option value="female" selected>')
        self.assertRegex(page, rf'<input[^>]*name="phone"[^>]*value="{re.escape(b.phone)}"')
        for label in ('Full name', 'Email', 'Date of birth', 'Gender', 'Phone number'):
            self.assertIn(label, visible(page))
        self.assertIn('Save changes', page)

    def test_a_valid_save_updates_the_account_and_leaves_a_trail(self):
        b = self.browser()
        self.step_up(b)
        r = self.edit(b)
        self.assertEqual((r.status_code, r.headers['location']), (303, f'{self.URL}?saved=1'), r.text)
        name, email, dob, gender, phone = self.user_row(b)
        self.assertEqual((name, email, str(dob), gender, phone), ('Aline Uwase', 'aline@example.com', '1995-03-14', 'female', b.phone))
        self.assertIn('profile_updated', self.events(b.phone))

    def test_an_empty_field_clears_the_value(self):
        b = self.browser()
        self.step_up(b)
        self.edit(b)
        self.edit(b, full_name='', email='', date_of_birth='', gender='')
        name, email, dob, gender, _ = self.user_row(b)
        self.assertEqual((name, email, dob, gender), (None, None, None, None))

    def test_a_bad_save_shows_each_problem_beside_its_field_keeps_the_input_and_saves_nothing(self):
        b = self.browser()
        self.step_up(b)
        r = self.edit(b, full_name='<b>x</b>', email='nope', date_of_birth='2999-01-01', gender='robot')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(re.findall(r'class="field-error"', r.text)), 4)
        self.assertNotIn('<b>x</b>', r.text)           # echoed escaped, never raw
        self.assertIn('&lt;b&gt;x&lt;/b&gt;', r.text)
        self.assertIn('value="nope"', r.text)
        self.assertIsNone(self.user_row(b)[0])
        self.assertNotIn('profile_updated', self.events(b.phone))

    def test_saving_the_same_phone_is_not_a_phone_change(self):
        b = self.browser()
        self.step_up(b)
        before = len(self.sender.sent)
        r = self.edit(b, phone=b.phone.replace('+250', '0', 1))  # the same number, written the local way
        self.assertEqual(r.status_code, 303)
        self.assertEqual(len(self.sender.sent), before)
        self.assertNotIn('phone_changed', self.events(b.phone))

    # --- changing the phone number --------------------------------------------------------------------------------
    def new_number(self):
        return self.phone()

    def start_phone_change(self, b, new):
        self.step_up(b)
        r = self.edit(b, phone=new)
        self.assertEqual((r.status_code, r.headers['location']), (303, f'{self.URL}/phone'), r.text)
        return r

    def test_a_new_number_gets_a_code_first_and_nothing_changes_yet(self):
        b, new = self.browser(), self.new_number()
        self.start_phone_change(b, new)
        self.assertEqual(self.user_row(b)[4], b.phone)           # still the old number
        self.assertEqual(self.user_row(b)[0], 'Aline Uwase')     # the other details were saved
        self.assertTrue(any(p == new for p, _ in self.sender.sent))
        page = b.get(f'{self.URL}/phone').text
        self.assertIn(new[:4] + ' ' + new[4:7], visible(page))
        self.assertRegex(page, r'name="code"')

    def test_the_right_code_moves_the_account_to_the_new_number_and_ends_other_sessions(self):
        b, new = self.browser(), self.new_number()
        old_phone = b.phone
        stolen = b.cookies.get('ke_session')
        self.start_phone_change(b, new)
        r = b.post(f'{self.URL}/phone', data={'code': self.sender.last(new)})
        self.assertEqual((r.status_code, r.headers['location']), (303, f'{self.URL}?saved=1'), r.text)
        self.assertEqual(self.one('SELECT phone FROM users WHERE id = :i', i=self.uid_of(new))[0], new)
        self.assertIn('phone_changed', self.events(new))
        self.assertEqual(b.get(self.URL).status_code, 200)                          # this browser stays signed in
        old_browser = client(self.app)
        old_browser.cookies.set('ke_session', stolen)
        self.assertEqual(old_browser.get(self.URL).headers['location'], '/app/sign-in')  # every other session ends
        self.assertIsNone(self.one_or_none('SELECT 1 FROM users WHERE phone = :p', p=old_phone))

    def uid_of(self, phone):
        return self.one('SELECT id FROM users WHERE phone = :p', p=phone)[0]

    def one_or_none(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).first()

    def test_a_wrong_code_for_the_new_number_changes_nothing(self):
        b, new = self.browser(), self.new_number()
        self.start_phone_change(b, new)
        r = b.post(f'{self.URL}/phone', data={'code': '000000'})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.user_row(b)[4], b.phone)

    def test_a_number_that_already_has_an_account_cannot_be_taken(self):
        b, other = self.browser(), self.browser()
        self.start_phone_change(b, other.phone)
        r = b.post(f'{self.URL}/phone', data={'code': self.sender.last(other.phone)})
        self.assertEqual(r.status_code, 409)
        self.assertIn("can't be used for this account", visible(r.text))
        self.assertEqual(self.user_row(b)[4], b.phone)
        self.assertEqual(self.user_row(other)[4], other.phone)

    def test_the_new_number_must_be_a_valid_number(self):
        b = self.browser()
        self.step_up(b)
        r = self.edit(b, phone='12345')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(re.findall(r'class="field-error"', r.text)), 1)

    def test_the_pending_number_belongs_to_one_person_and_expires(self):
        b, other, new = self.browser(), self.browser(), self.new_number()
        self.start_phone_change(b, new)
        other.cookies.set('ke_newphone', b.cookies.get('ke_newphone'))
        r = other.post(f'{self.URL}/phone', data={'code': self.sender.last(new)})
        self.assertEqual((r.status_code, r.headers['location']), (303, f'{self.URL}/edit'))
        old = self.auth.sign_claims('newphone', self.uid(b), NOW - timedelta(minutes=11), data={'phone': new})
        b.cookies.delete('ke_newphone')  # drop the live one the server set, or the jar holds both and may send it
        b.cookies.set('ke_newphone', old)
        self.assertEqual(b.get(f'{self.URL}/phone').status_code, 303)
        b.cookies.delete('ke_newphone')
        self.assertEqual(b.post(f'{self.URL}/phone', data={'code': '123456'}).headers['location'], f'{self.URL}/edit')

    # --- security ------------------------------------------------------------------------------------------------
    def test_security_explains_there_is_no_password_and_offers_sign_out_everywhere(self):
        page = self.browser().get(f'{self.URL}/security').text
        text = visible(page)
        self.assertIn('no password', text)
        self.assertRegex(page, r'(?s)<form[^>]*action="/app/sign-out-everywhere"[^>]*>.*Sign out everywhere')
        self.assertIn('Lost a phone', text)

    def test_more_no_longer_carries_sign_out_everywhere(self):
        self.assertNotIn('/app/sign-out-everywhere', self.browser().get('/app/more').text)


if __name__ == '__main__':
    unittest.main()
