"""App settings under More: language, WhatsApp number, and About us with the support chat link.

The wording for French is a draft until a native speaker has checked it; these tests only make sure
every phrase exists in every language and that the screens use them, not that the translations are right.
"""
import re
import sys
import tempfile
import unittest
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import i18n  # noqa: E402
from app.api import create_app  # noqa: E402
from app.web.config import WebConfig, load_web_config  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, WEB, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

LANGUAGE, WHATSAPP, ABOUT = '/app/more/language', '/app/more/whatsapp', '/app/more/about'
SUPPORT = '+250788123456'


def visible(html):
    return re.sub(r'<[^>]+>', ' ', html).replace('&#39;', "'").replace('&amp;', '&')


class CatalogTests(unittest.TestCase):
    def test_the_two_languages_are_listed_by_their_own_names(self):
        self.assertEqual(i18n.LANGUAGES, {'en': 'English', 'fr': 'Français'})
        self.assertEqual(i18n.DEFAULT, 'en')

    def test_every_phrase_exists_in_every_language_and_none_is_blank(self):
        english = set(i18n.CATALOG['en'])
        self.assertGreater(len(english), 20)
        for code in i18n.LANGUAGES:
            with self.subTest(code):
                self.assertEqual(set(i18n.CATALOG[code]), english)
                for key, value in i18n.CATALOG[code].items():
                    self.assertTrue(value.strip(), key)

    def test_a_translation_keeps_the_same_placeholders_as_the_english(self):
        for key, value in i18n.CATALOG['en'].items():
            self.assertEqual(sorted(re.findall(r'\{\w+\}', i18n.CATALOG['fr'][key])),
                             sorted(re.findall(r'\{\w+\}', value)), f'fr {key}')

    def test_french_really_differs_from_english(self):
        same = [k for k, v in i18n.CATALOG['en'].items() if i18n.CATALOG['fr'][k] == v]
        self.assertLess(len(same), 5, same)  # a few names (such as WhatsApp) legitimately match

    def test_normalize_accepts_only_the_two_codes_exactly(self):
        for good in ('en', 'fr'):
            self.assertEqual(i18n.normalize(good), good)
        for bad in (None, '', 'de', 'rw', 'FR', ' fr', 'fr ', 'fr-FR', 5, ['fr'], 'en\x00'):
            self.assertEqual(i18n.normalize(bad), 'en', repr(bad))

    def test_translator_falls_back_to_english_then_to_the_key(self):
        t = i18n.translator('fr')
        self.assertEqual(t('nav.home'), i18n.CATALOG['fr']['nav.home'])
        self.assertEqual(t('no.such.phrase'), 'no.such.phrase')
        self.assertEqual(i18n.translator('zz')('nav.home'), i18n.CATALOG['en']['nav.home'])

    def test_every_phrase_a_template_asks_for_exists(self):
        used = set()
        for path in (WEB / 'templates').glob('*.html'):
            used |= {(path.name, k) for k in re.findall(r"\bt\('([\w.]+)'\)", path.read_text(encoding='utf-8'))}
        self.assertGreater(len(used), 10)
        missing = sorted(f'{name}: {key}' for name, key in used if key not in i18n.CATALOG['en'])
        self.assertEqual(missing, [])

    def test_no_phrase_is_left_unused(self):
        text = ''.join(p.read_text(encoding='utf-8') for p in (WEB / 'templates').glob('*.html'))
        unused = sorted(k for k in i18n.CATALOG['en'] if f"t('{k}')" not in text)
        self.assertEqual(unused, [])


class SupportNumberConfigTests(unittest.TestCase):
    GOOD = {'areas': [{'name': 'Kimironko', 'lat': -1.949, 'lng': 30.126}], 'tip_presets_rwf': [0, 500],
            'utc_offset_minutes': 120, 'support_whatsapp': '', 'company_name': 'Acme Foods Ltd', 'contact_email': ''}

    def load(self, **over):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'web.json'
            path.write_text(json.dumps({**self.GOOD, **over}))
            return load_web_config(path)

    def test_the_shipped_file_has_the_support_number_the_company_gave(self):
        self.assertEqual(load_web_config().support_whatsapp, '+250780865915')

    def test_a_number_is_stored_in_the_standard_form(self):
        for raw in ('0788123456', '+250788123456', '250 788 123 456', '0788-123-456'):
            self.assertEqual(self.load(support_whatsapp=raw).support_whatsapp, SUPPORT, raw)

    def test_blank_means_not_set(self):
        for raw in ('', '   '):
            self.assertEqual(self.load(support_whatsapp=raw).support_whatsapp, '')

    def test_bad_values_are_refused(self):
        for raw in ('12345', 'support', '+14155550100', '0788', 788123456, None, True, ['x']):
            with self.subTest(raw), self.assertRaises(ValueError):
                self.load(support_whatsapp=raw)

    def test_the_key_is_required(self):
        data = dict(self.GOOD)
        del data['support_whatsapp']
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'web.json'
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_web_config(path)


@unittest.skipUnless(READY, SKIP)
class SettingsPageTests(PageHarness, unittest.TestCase):
    def user_row(self, b):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT language, whatsapp_phone, phone FROM users WHERE phone = :p'),
                             {'p': b.phone}).first()

    def save_language(self, b, code='fr', **extra):
        return b.post(LANGUAGE, data={'language': code}, **extra)

    # --- language ---------------------------------------------------------------------------------------------
    def test_the_language_page_lists_english_and_french_with_the_current_one_chosen(self):
        b = self.browser()
        html = b.get(LANGUAGE).text
        self.assertRegex(html, r'<a class="link" href="/app/more">Back to More</a>')
        self.assertRegex(html, r'<h2>Language</h2>')
        for code, name in (('en', 'English'), ('fr', 'Français')):
            self.assertRegex(html, rf'<input[^>]*type="radio"[^>]*name="language"[^>]*value="{code}"')
            self.assertIn(name, html)
        self.assertEqual(len(re.findall(r'name="language"', html)), 2)
        self.assertNotIn('Kinyarwanda', html)
        self.assertRegex(html, r'<input[^>]*value="en"[^>]*checked')
        self.assertEqual(len(re.findall(r' checked', html)), 1)
        self.assertRegex(html, r'<button[^>]*type="submit"[^>]*>Save language</button>')

    def test_choosing_a_language_saves_it_sets_the_cookie_and_switches_the_screens(self):
        b = self.browser()
        r = self.save_language(b, 'fr')
        self.assertEqual((r.status_code, r.headers['location']), (303, LANGUAGE + '?saved=1'))
        self.assertEqual(self.user_row(b)[0], 'fr')
        cookie = r.headers['set-cookie']
        self.assertIn('ke_lang=fr', cookie)
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=lax', cookie)
        self.assertIn(f'Max-Age={365 * 24 * 3600}', cookie)
        more = b.get('/app/more').text
        self.assertIn('<html lang="fr">', more)
        for word in ('Accueil', 'Commandes', 'Panier', 'Plus', 'Se déconnecter', 'Portefeuille'):
            self.assertIn(word, more, word)
        self.assertNotIn('>Log out<', more)
        self.assertIn('Langue mise à jour', visible(b.get(LANGUAGE + '?saved=1').text))

    def test_kinyarwanda_is_not_offered_and_is_refused(self):
        b = self.browser()
        r = self.save_language(b, 'rw')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.user_row(b)[0], 'en')
        self.assertNotIn('ke_lang', r.headers.get('set-cookie', ''))
        b.cookies.set('ke_lang', 'rw')  # a cookie left from an older version means English, not an error
        self.assertIn('<html lang="en">', b.get('/app/more').text)

    def test_switching_back_to_english_restores_everything(self):
        b = self.browser()
        self.save_language(b, 'fr')
        self.save_language(b, 'en')
        self.assertIn('Log out', b.get('/app/more').text)
        self.assertEqual(self.user_row(b)[0], 'en')

    def test_the_other_screens_keep_working_in_another_language(self):
        b = self.browser()
        self.save_language(b, 'fr')
        for path in ('/app/', '/app/cart', '/app/orders', '/app/more/personal', '/app/more/wallet', '/app/more/address',
                     '/app/more/reviews', LANGUAGE, WHATSAPP, ABOUT):
            self.assertEqual(b.get(path).status_code, 200, path)

    def test_bad_languages_are_refused_and_change_nothing(self):
        b = self.browser()
        for bad in ('de', '', 'FR', 'fr ', 'rw-RW', "en'; DROP TABLE users;--"):
            with self.subTest(bad):
                r = self.save_language(b, bad)
                self.assertEqual(r.status_code, 400)
                self.assertIn('Choose a language', visible(r.text))
                self.assertNotIn('ke_lang', r.headers.get('set-cookie', ''))
        self.assertEqual(self.user_row(b)[0], 'en')
        self.assertEqual(b.post(LANGUAGE, data={}).status_code, 400)

    def test_a_forged_language_cookie_just_means_english(self):
        b = self.browser()
        b.cookies.set('ke_lang', 'klingon')
        r = b.get('/app/more')
        self.assertEqual(r.status_code, 200)
        self.assertIn('<html lang="en">', r.text)

    def test_one_persons_language_does_not_change_anothers(self):
        a, other = self.browser(), self.browser()
        self.save_language(a, 'fr')
        self.assertEqual(self.user_row(other)[0], 'en')
        self.assertIn('<html lang="en">', other.get('/app/more').text)

    def test_signing_in_on_a_new_device_brings_the_language_back(self):
        b = self.browser()
        self.save_language(b, 'fr')
        fresh = client(self.app)
        fresh.post('/app/sign-in', data={'phone': b.phone})
        r = fresh.post('/app/verify', data={'phone': b.phone, 'code': self.sender.last(b.phone)})
        self.assertIn('ke_lang=fr', r.headers['set-cookie'])
        self.assertIn('<html lang="fr">', fresh.get('/app/more').text)

    def test_an_english_speaker_signing_in_gets_no_language_cookie(self):
        b = self.browser()
        fresh = client(self.app)
        fresh.post('/app/sign-in', data={'phone': b.phone})
        r = fresh.post('/app/verify', data={'phone': b.phone, 'code': self.sender.last(b.phone)})
        self.assertNotIn('ke_lang', r.headers['set-cookie'])

    def test_signing_in_on_a_shared_device_replaces_the_last_persons_language(self):
        english, french = self.browser(), self.browser()
        self.save_language(french, 'fr')
        for person, expected in ((english, None), (french, 'fr')):
            shared = client(self.app)
            if expected is None:  # the previous person on this phone chose French
                shared.cookies.set('ke_lang', 'fr', domain='testserver.local')
            shared.post('/app/sign-in', data={'phone': person.phone})
            r = shared.post('/app/verify', data={'phone': person.phone, 'code': self.sender.last(person.phone)})
            lang_cookies = [c for c in r.headers.get_list('set-cookie') if c.startswith('ke_lang=')]
            self.assertEqual(len(lang_cookies), 1, lang_cookies)
            if expected:
                self.assertTrue(lang_cookies[0].startswith(f'ke_lang={expected};'), lang_cookies[0])
            else:  # an English account clears the French left behind
                self.assertIn('Max-Age=0', lang_cookies[0])
            self.assertIn(f'<html lang="{expected or "en"}">', shared.get('/app/more').text)

    def test_signed_out_pages_are_english(self):
        anon = client(self.app)
        self.assertIn('<html lang="en">', anon.get('/app/sign-in').text)

    # --- WhatsApp number --------------------------------------------------------------------------------------
    def test_the_whatsapp_page_shows_the_number_or_says_none_is_set(self):
        b = self.browser()
        html = b.get(WHATSAPP).text
        text = visible(html)
        self.assertRegex(html, r'<a class="link" href="/app/more">Back to More</a>')
        self.assertIn('No WhatsApp number saved yet', text)
        self.assertRegex(html, r'<input[^>]*type="tel"[^>]*name="whatsapp"[^>]*inputmode="tel"[^>]*autocomplete="tel"')
        self.assertRegex(html, r'<input[^>]*type="checkbox"[^>]*name="same"')
        self.assertNotRegex(html, r'<button[^>]*name="remove"')  # nothing to remove yet

    def test_saving_a_number_stores_it_in_the_standard_form_and_shows_it(self):
        b = self.browser()
        for typed in ('0788 555 111', '+250788555111', '250788555111'):
            r = b.post(WHATSAPP, data={'whatsapp': typed})
            self.assertEqual((r.status_code, r.headers['location']), (303, WHATSAPP + '?saved=1'), typed)
            self.assertEqual(self.user_row(b)[1], '+250788555111', typed)
        html = b.get(WHATSAPP + '?saved=1').text
        self.assertIn('WhatsApp number saved', visible(html))
        self.assertIn('+250 788 555 111', visible(html))
        self.assertRegex(html, r'<button[^>]*name="remove"')

    def test_use_the_same_number_as_the_account(self):
        b = self.browser()
        r = b.post(WHATSAPP, data={'whatsapp': '', 'same': '1'})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.user_row(b)[1], b.phone)

    def test_a_number_can_be_removed(self):
        b = self.browser()
        b.post(WHATSAPP, data={'whatsapp': '0788555111'})
        r = b.post(WHATSAPP, data={'remove': '1'})
        self.assertEqual((r.status_code, r.headers['location']), (303, WHATSAPP + '?saved=1'))
        self.assertIsNone(self.user_row(b)[1])
        self.assertIn('No WhatsApp number saved yet', visible(b.get(WHATSAPP).text))

    def test_bad_numbers_are_refused_beside_the_field_keeping_what_was_typed(self):
        b = self.browser()
        b.post(WHATSAPP, data={'whatsapp': '0788555111'})
        for bad in ('12345', 'abc', '+14155550100', '0788', '', '   '):
            with self.subTest(bad):
                r = b.post(WHATSAPP, data={'whatsapp': bad})
                self.assertEqual(r.status_code, 400, r.text)
                self.assertIn('Enter a Rwandan mobile number', visible(r.text))
                self.assertRegex(r.text, r'class="field-error"')
        self.assertEqual(self.user_row(b)[1], '+250788555111')  # untouched
        r = b.post(WHATSAPP, data={'whatsapp': 'oops'})
        self.assertIn('value="oops"', r.text)

    def test_changing_the_whatsapp_number_never_touches_the_sign_in_number_or_sessions(self):
        b = self.browser()
        before = self.user_row(b)[2]
        b.post(WHATSAPP, data={'whatsapp': '0788555111'})
        self.assertEqual(self.user_row(b)[2], before)
        self.assertEqual(b.get('/app/more').status_code, 200)  # still signed in

    # --- About us ---------------------------------------------------------------------------------------------
    def support_browser(self, number):
        """A signed-in browser on an app whose config names a support WhatsApp number."""
        cfg = load_web_config()
        app = create_app(self.engine, self.auth, lambda: NOW, provider=self.provider, simulated_payments=True,
                         web_cfg=WebConfig(cfg.areas, cfg.tip_presets_rwf, cfg.utc_offset_minutes, number))
        b = client(app)
        phone = self.phone()
        b.phone = phone
        b.post('/app/sign-in', data={'phone': phone})
        b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        return b

    def test_about_us_describes_the_service_and_links_to_the_notices(self):
        b = self.browser()
        html = b.get(ABOUT).text
        text = visible(html)
        self.assertRegex(html, r'<a class="link" href="/app/more">Back to More</a>')
        self.assertRegex(html, r'<h2>About us</h2>')
        self.assertIn('Kigali Eats', text)
        self.assertIn('Independent couriers', text)
        self.assertRegex(html, r'<a class="link" href="/app/privacy\?from=about">Privacy notice</a>')

    def test_the_shipped_support_number_opens_a_chat_with_it(self):
        html = self.browser().get(ABOUT).text
        self.assertIn('https://wa.me/250780865915?text=', html)
        self.assertNotIn('Support chat is not available yet', html)

    def test_without_a_support_number_there_is_no_chat_link_and_it_says_so(self):
        b = self.support_browser('')
        html = b.get(ABOUT).text
        self.assertNotIn('wa.me', html)
        self.assertIn('Support chat is not available yet', visible(html))

    def test_with_a_support_number_the_contact_button_opens_whatsapp(self):
        b = self.support_browser(SUPPORT)
        html = b.get(ABOUT).text
        self.assertRegex(html, r'<a class="btn btn-pill" href="https://wa\.me/250788123456\?text=[^"]+"[^>]*target="_blank"[^>]*rel="noopener noreferrer"[^>]*>Contact support on WhatsApp</a>')
        self.assertNotIn('Support chat is not available yet', html)

    def test_the_chat_link_carries_no_personal_details(self):
        b = self.support_browser(SUPPORT)
        link = re.search(r'href="(https://wa\.me/[^"]+)"', b.get(ABOUT).text).group(1)
        self.assertNotIn(b.phone.replace('+', ''), link)
        self.assertNotIn(b.phone, link)

    def test_about_us_is_translated(self):
        b = self.support_browser(SUPPORT)
        b.post(LANGUAGE, data={'language': 'fr'})
        html = b.get(ABOUT).text
        self.assertIn(i18n.CATALOG['fr']['more.about'], html)
        self.assertIn(i18n.CATALOG['fr']['about.contact'], html)

    # --- guards -----------------------------------------------------------------------------------------------
    def test_every_settings_page_needs_a_signed_in_customer_and_posts_check_where_they_came_from(self):
        anon = client(self.app)
        for path in (LANGUAGE, WHATSAPP, ABOUT):
            r = anon.get(path)
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'), path)
        for path in (LANGUAGE, WHATSAPP):
            r = anon.post(path, data={})
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'), path)
        b = self.browser()
        for path, data in ((LANGUAGE, {'language': 'fr'}), (WHATSAPP, {'whatsapp': '0788555111'})):
            r = b.post(path, data=data, headers={'Origin': 'https://evil.example'})
            self.assertEqual(r.status_code, 403, path)
        self.assertEqual(self.user_row(b)[:2], ('en', None))

    def test_the_more_menu_rows_all_lead_to_working_pages(self):
        b = self.browser()
        links = re.findall(r'class="menu-row" href="([^"]+)"', b.get('/app/more').text)
        self.assertEqual(len(links), 9)
        for link in links:
            self.assertEqual(b.get(link).status_code, 200, link)


if __name__ == '__main__':
    unittest.main()
