"""Admin settings: the Settings page changes money, operations, areas and contact, reviews and retention settings
without editing a file or restarting, and one restaurant's commission. A change applies to new quotes and orders
only; placed orders keep their numbers. Every change is logged with who, when, old and new value and the reason.
Each value has a fixed range, and a refused value saves nothing.

The store tests need no database; the page tests need Postgres like the other page tests.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app import settings
    from app.pricing import load_pricing_config
except ImportError:
    sa = None


@unittest.skipUnless(sa is not None, 'needs SQLAlchemy')
class ParseTests(unittest.TestCase):
    def setting(self, key):
        return settings.BY_KEY[key]

    def test_money_is_whole_rwf_within_its_range(self):
        fee = self.setting('pricing.delivery_base_rwf')
        self.assertEqual(settings.parse(fee, ' 1,500 '), 1500)
        for bad in ('15.5', '-1', 'abc', '', '10001'):
            with self.subTest(bad), self.assertRaises(ValueError):
                settings.parse(fee, bad)

    def test_percentages_become_basis_points_without_floats(self):
        cut = self.setting('onboarding.default_commission_bps')
        self.assertEqual(settings.parse(cut, '12.5'), 1250)
        self.assertEqual(settings.parse(cut, '15%'), 1500)
        self.assertEqual(settings.parse(cut, '0'), 0)
        for bad in ('12.555', '51', 'NaN', 'Infinity', '-2', 'ten', '1e1', '0x10', '12.5.5', '+5', ''):
            with self.subTest(bad), self.assertRaises(ValueError):
                settings.parse(cut, bad)

    def test_tip_buttons_are_up_to_five_different_amounts(self):
        tips = self.setting('web.tip_presets_rwf')
        self.assertEqual(settings.parse(tips, '0, 500, 2000'), [0, 500, 2000])
        for bad in ('', '0,500,500', '1,2,3,4,5,6', '0, -5', '0, 60000', '500,,1000', '0, 500,'):
            with self.subTest(bad), self.assertRaises(ValueError):
                settings.parse(tips, bad)

    def test_areas_are_lines_of_name_latitude_longitude_inside_rwanda(self):
        areas = self.setting('web.areas')
        self.assertEqual(settings.parse(areas, 'Gisozi, -1.92, 30.06\n\nKicukiro,-1.97,30.10\n'),
                         [{'name': 'Gisozi', 'lat': -1.92, 'lng': 30.06},
                          {'name': 'Kicukiro', 'lat': -1.97, 'lng': 30.10}])
        cases = {'no lines': '', 'two parts': 'Gisozi, -1.92', 'in London': 'London, 51.5, -0.12',
                 'not a number': 'Gisozi, north, 30.06', 'twice': 'A, -1.9, 30.1\na, -1.9, 30.1',
                 'markup': '<b>, -1.9, 30.1', 'too many': '\n'.join(f'A{n}, -1.9, 30.1' for n in range(31))}
        for label, raw in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                settings.parse(areas, raw)

    def test_contact_details_are_checked(self):
        self.assertEqual(settings.parse(self.setting('web.support_whatsapp'), '0788 123 456'), '+250788123456')
        self.assertEqual(settings.parse(self.setting('web.support_whatsapp'), ' '), '')
        self.assertEqual(settings.parse(self.setting('web.contact_email'), ' Help@Acme.RW '), 'help@acme.rw')
        for key, bad in (('web.support_whatsapp', '12345'), ('web.contact_email', 'help.acme'),
                         ('web.company_name', ''), ('web.company_name', 'A<b>')):
            with self.subTest(key), self.assertRaises(ValueError):
                settings.parse(self.setting(key), bad)

    def test_minutes_and_days_are_typed_and_kept_in_seconds(self):
        lock = self.setting('auth.lockout_seconds')
        self.assertEqual(settings.parse(lock, '15'), 900)
        self.assertEqual(settings.form_value(lock, 900), '15')
        self.assertEqual(settings.shown(lock, 900), '15 min')
        self.assertEqual(settings.parse(self.setting('auth.session_ttl_seconds'), '7'), 604_800)
        self.assertEqual(settings.shown(self.setting('auth.session_ttl_seconds'), 86_400), '1 day')
        self.assertEqual(settings.parse(self.setting('menu.photo_max_bytes'), '5'), 5_000_000)
        for bad in ('0', '1441', '1.5', ''):
            with self.subTest(bad), self.assertRaises(ValueError):
                settings.parse(lock, bad)

    def test_switches_and_clock_times(self):
        pause = self.setting('service.ordering_paused')
        self.assertIs(settings.parse(pause, 'on'), True)
        self.assertIs(settings.parse(pause, 'OFF'), False)
        self.assertEqual(settings.form_value(pause, True), 'on')
        opens = self.setting('service.opens_at')
        self.assertEqual(settings.parse(opens, '7:05'), '07:05')
        self.assertEqual(settings.parse(opens, '23:59'), '23:59')
        for bad in ('24:00', '12:60', '7', 'noon', ''):
            with self.subTest(bad), self.assertRaises(ValueError):
                settings.parse(opens, bad)
        with self.assertRaises(ValueError):
            settings.parse(pause, 'maybe')

    def test_a_stored_minute_value_must_be_whole_minutes(self):
        lock = self.setting('auth.lockout_seconds')
        self.assertEqual(settings._check_value(lock, 900), 15)
        for bad in (901, 0, 15.0, True):
            with self.subTest(bad), self.assertRaises((ValueError, TypeError)):
                settings._check_value(lock, bad)

    def test_every_setting_names_a_field_of_its_config(self):
        from app import auth, delivery, documents, menu, onboarding, promos, reviews, retention, service_hours, stats, \
            wallet
        from app.payments import service
        from app.web.config import load_web_config
        files = {'pricing': load_pricing_config(), 'delivery': delivery.load_delivery_config(),
                 'onboarding': onboarding.load_onboarding_config(), 'promos': promos.load_promos_config(),
                 'operations': stats.load_operations_config(), 'payments': service.load_payments_config(),
                 'web': load_web_config(), 'reviews': reviews.load_reviews_config(),
                 'retention': retention.load_retention_config(), 'service': service_hours.load_service_config(),
                 'auth': auth.load_auth_config(), 'menu': menu.load_menu_config(),
                 'wallet': wallet.load_wallet_config(), 'documents': documents.load_documents_config()}
        for s in settings.SETTINGS:
            with self.subTest(s.key):
                value = getattr(files[s.config], s.field)
                # the shipped file value is itself allowed, so the page can show and save it unchanged
                self.assertEqual(settings.parse(s, settings.form_value(s, value)), settings.stored(s, value))


@unittest.skipUnless(READY, SKIP)
class AdminSettingsTests(PageHarness, unittest.TestCase):
    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM setting_changes'))
            c.execute(sa.text('DELETE FROM settings'))
            c.execute(sa.text("UPDATE restaurants SET commission_bps = 1500 WHERE id = 'r1'"))
            c.execute(sa.text('DELETE FROM notifications'))
        self.app.state.settings.invalidate()

    tearDown = setUp

    def admin_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        return b

    def owner_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300002'))
        return b

    def save(self, group, reason='', **values):
        form = {k.replace('__', '.'): v for k, v in values.items()}
        form['reason'] = reason
        return self.admin_browser().post(f'/app/admin/settings/{group}', data=form)

    def card(self, html):
        return re.search(r'(?s)<a class="kit-card" href="/app/restaurants/r1">.*?</a>', html).group(0)

    # --- who may ----------------------------------------------------------------------------------------------
    def test_only_admins_reach_the_settings_page(self):
        self.assertNotEqual(self.browser().get('/app/admin/settings').status_code, 200)
        self.assertNotEqual(self.owner_browser().get('/app/admin/settings').status_code, 200)
        self.assertNotEqual(self.browser().post('/app/admin/settings/money',
                                                data={'pricing.delivery_base_rwf': '0'}).status_code, 303)
        page = self.admin_browser().get('/app/admin/settings')
        self.assertEqual(page.status_code, 200)
        for title in ('Money', 'Operations', 'Areas and contact', 'Reviews and retention', 'Restaurant commissions',
                      'Recent changes'):
            self.assertIn(f'>{title}<', page.text)
        self.assertRegex(page.text, r'<a class="side-link[^"]*" href="/app/admin/settings"[^>]*aria-current="page"')
        self.assertRegex(page.text, r'<input[^>]*id="pricing\.delivery_base_rwf"[^>]*name="pricing\.delivery_base_rwf"'
                                    r'[^>]*value="500"')
        self.assertIn('0 RWF to 10,000 RWF', page.text)

    # --- money ------------------------------------------------------------------------------------------------
    def test_a_new_delivery_fee_prices_new_orders_and_leaves_placed_ones_alone(self):
        b = self.browser()
        self.assertIn('Delivery 890 RWF', self.card(b.get('/app/').text))
        self.add(b, 'm1')
        r, _ = self.place(b)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        r = self.save('money', 'Fuel costs went up', pricing__delivery_base_rwf='1500')
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(r.headers['location'], '/app/admin/settings?saved=money#money')
        saved = self.admin_browser().get('/app/admin/settings?saved=money').text
        self.assertRegex(saved, r'(?s)id="money".*?<p class="notice" role="status">Saved\.')
        self.assertIn('Delivery 1,890 RWF', self.card(b.get('/app/').text))
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text('SELECT delivery_rwf FROM orders WHERE id = :o'), {'o': oid}).scalar(),
                             890)

    def test_a_refused_value_saves_nothing_and_says_why(self):
        r = self.save('money', pricing__delivery_base_rwf='99999', pricing__delivery_per_km_rwf='200',
                      delivery__min_order_rwf='lots')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Delivery fee: base: choose from 0 RWF to 10,000 RWF.', r.text)
        self.assertIn('Minimum order (food): enter a whole number.', r.text)
        self.assertRegex(r.text, r'name="pricing\.delivery_base_rwf"[^>]*value="99999"')  # what they typed stays
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text('SELECT count(*) FROM settings')).scalar(), 0)
            self.assertEqual(c.execute(sa.text('SELECT count(*) FROM setting_changes')).scalar(), 0)

    # --- courier pay never above what the customer pays for delivery ----------------------------------------------
    def stored(self, key):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT value FROM settings WHERE key = :k'), {'k': key}).scalar()

    def test_courier_base_pay_cannot_be_above_the_delivery_fee_base(self):
        r = self.save('money', pricing__courier_base_rwf='600')  # the fee base is 500
        self.assertEqual(r.status_code, 400)
        self.assertIn('Courier pay: base (600 RWF) cannot be above Delivery fee: base (500 RWF)', r.text)
        self.assertIsNone(self.stored('pricing.courier_base_rwf'))

    def test_courier_pay_per_km_cannot_be_above_the_delivery_fee_per_km(self):
        r = self.save('money', pricing__courier_per_km_rwf='350')  # the fee is 300 per km
        self.assertEqual(r.status_code, 400)
        self.assertIn('Courier pay: per km (350 RWF) cannot be above Delivery fee: per km (300 RWF)', r.text)
        self.assertIsNone(self.stored('pricing.courier_per_km_rwf'))

    def test_lowering_the_fee_below_courier_pay_is_refused_too(self):
        r = self.save('money', pricing__delivery_base_rwf='300')  # courier base is 400
        self.assertEqual(r.status_code, 400)
        self.assertIn('cannot be above', r.text)
        self.assertIsNone(self.stored('pricing.delivery_base_rwf'))

    def test_the_typed_values_together_decide_not_the_stored_ones(self):
        r = self.save('money', pricing__delivery_base_rwf='900', pricing__courier_base_rwf='800')
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual((self.stored('pricing.delivery_base_rwf'), self.stored('pricing.courier_base_rwf')), (900, 800))
        r = self.save('money', pricing__delivery_base_rwf='700', pricing__courier_base_rwf='800')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.stored('pricing.delivery_base_rwf'), 900)

    def test_pay_equal_to_the_fee_is_allowed_and_zero_is_allowed(self):
        r = self.save('money', pricing__courier_base_rwf='500', pricing__courier_per_km_rwf='300')
        self.assertEqual(r.status_code, 303, r.text)
        r = self.save('money', pricing__delivery_base_rwf='0', pricing__courier_base_rwf='0')
        self.assertEqual(r.status_code, 303, r.text)

    def test_the_rule_does_not_stop_saving_other_settings_when_pay_is_already_above_the_fee(self):
        with self.engine.begin() as c:  # a state saved before the rule existed
            c.execute(sa.text("INSERT INTO settings (key, value, updated_at) VALUES "
                              "('pricing.courier_base_rwf', '900', now())"))
        self.app.state.settings.invalidate()
        r = self.save('contact', reason='phone')
        self.assertEqual(r.status_code, 303, r.text)
        r = self.save('money', delivery__min_order_rwf='1500')  # another money value, pay untouched: allowed
        self.assertEqual(r.status_code, 303, r.text)
        r = self.save('money', pricing__courier_base_rwf='950')  # touching that pay figure brings the rule back
        self.assertEqual(r.status_code, 400)

    def test_commission_settings_are_percentages_and_the_start_stays_under_the_top(self):
        r = self.save('money', onboarding__default_commission_bps='20', onboarding__max_commission_bps='40')
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual((self.app.state.onboarding.default_commission_bps,
                          self.app.state.onboarding.max_commission_bps), (2000, 4000))
        # the commission table offers at most the new top
        self.assertIn('At most 40%.', self.admin_browser().get('/app/admin/settings').text)
        r = self.save('money', onboarding__default_commission_bps='45')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Commission for new restaurants cannot be above the highest commission.', r.text)
        self.assertEqual(self.app.state.onboarding.default_commission_bps, 2000)

    def test_every_change_is_logged_with_who_when_what_and_why(self):
        self.save('money', 'Fuel costs went up', pricing__delivery_base_rwf='1500', pricing__courier_base_rwf='400')
        with self.engine.connect() as c:
            rows = c.execute(sa.text('SELECT key, old_value, new_value, reason, changed_by FROM setting_changes'
                                     )).all()
        # courier base was already 400: unchanged values are not logged
        self.assertEqual([tuple(r) for r in rows],
                         [('pricing.delivery_base_rwf', 500, 1500, 'Fuel costs went up', 'admin-1')])
        page = self.admin_browser().get('/app/admin/settings').text
        log = re.search(r'(?s)<section[^>]*id="history".*?</section>', page).group(0)
        self.assertIn('Delivery fee: base', log)
        self.assertIn('500 RWF', log)
        self.assertIn('1,500 RWF', log)
        self.assertIn('Fuel costs went up', log)
        self.assertIn('+250 788 300 001', log)
        self.assertRegex(page, r'(?s)id="pricing\.delivery_base_rwf".*?Changed from the file value \(500 RWF\)')

    def test_a_long_reason_is_refused(self):
        r = self.save('money', 'x' * 301, pricing__delivery_base_rwf='600')
        self.assertEqual(r.status_code, 400)
        self.assertIn('The reason can be at most 300 characters.', r.text)

    def test_control_characters_are_refused_not_a_server_error(self):
        r = self.save('operations', 'ab\x00cd', operations__live_orders_limit='21')
        self.assertEqual(r.status_code, 400)
        self.assertIn('The reason cannot contain control characters.', r.text)
        r = self.save('contact', web__company_name='Kigali\x00Eats')
        self.assertEqual(r.status_code, 400)
        r = self.admin_browser().post('/app/admin/settings/restaurants/r1/commission',
                                      data={'commission': '10', 'reason': 'ab\x00cd'})
        self.assertEqual(r.status_code, 400)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text('SELECT count(*) FROM setting_changes')).scalar(), 0)

    def test_an_unknown_group_is_not_found(self):
        self.assertEqual(self.save('everything', pricing__delivery_base_rwf='600').status_code, 404)

    # --- operations, areas and contact, reviews and retention -------------------------------------------------
    def test_tip_buttons_follow_the_setting_and_stay_under_the_highest_tip(self):
        b = self.browser()
        self.add(b, 'm1')
        self.assertEqual(self.save('operations', web__tip_presets_rwf='0, 700, 1500').status_code, 303)
        page = b.get('/app/checkout').text
        self.assertIn('tip=700', page)
        self.assertIn('tip=1500', page)
        r = self.save('money', delivery__max_tip_rwf='1000')  # 1,500 is a tip button now
        self.assertEqual(r.status_code, 400)
        self.assertIn('Tip buttons cannot be above the highest tip (1,000 RWF).', r.text)

    def test_areas_change_the_list_customers_pick_from(self):
        r = self.save('contact', web__areas='Gisozi, -1.9200, 30.0600\nKicukiro, -1.9700, 30.1000')
        self.assertEqual(r.status_code, 303, r.text)
        page = self.browser(located=False).get('/app/location').text
        self.assertIn('Gisozi', page)
        self.assertNotIn('Nyamirambo', page)
        r = self.save('contact', web__areas='Gisozi, -1.92, 30.06\nLondon, 51.5, -0.12')
        self.assertEqual(r.status_code, 400)
        self.assertIn('line 2: that point is not in Rwanda', r.text)

    # --- two admins, and values that came from the file ------------------------------------------------------
    def settings_page_fields(self, html, group):
        form = re.search(rf'(?s)<form class="settings-form" method="post" action="/app/admin/settings/{group}">(.*?)</form>', html).group(1)
        fields = {}
        for tag in re.findall(r'<input[^>]*>', form):
            name = re.search(r'name="([^"]+)"', tag)
            value = re.search(r'value="([^"]*)"', tag)
            if name:
                fields[name.group(1)] = value.group(1) if value else ''
        return fields

    def test_the_form_carries_what_it_was_loaded_with(self):
        fields = self.settings_page_fields(self.admin_browser().get('/app/admin/settings').text, 'money')
        self.assertIn('pricing.delivery_base_rwf', fields)
        self.assertEqual(fields['was:pricing.delivery_base_rwf'], fields['pricing.delivery_base_rwf'])

    def test_a_stale_form_does_not_undo_another_admins_change(self):
        a, b = self.admin_browser(), self.admin_browser()
        loaded_b = self.settings_page_fields(b.get('/app/admin/settings').text, 'money')  # B opens the page first
        mine = {k: v for k, v in self.settings_page_fields(a.get('/app/admin/settings').text, 'money').items()}
        mine['pricing.delivery_base_rwf'] = '800'
        self.assertEqual(a.post('/app/admin/settings/money', data={**mine, 'reason': ''}).status_code, 303)
        stale = dict(loaded_b)  # B only meant to change the minimum order
        stale['delivery.min_order_rwf'] = '1500'
        r = b.post('/app/admin/settings/money', data={**stale, 'reason': ''})
        self.assertEqual(r.status_code, 303, r.text)
        with self.engine.connect() as c:
            base = c.execute(sa.text("SELECT value FROM settings WHERE key = 'pricing.delivery_base_rwf'")).scalar()
            mins = c.execute(sa.text("SELECT value FROM settings WHERE key = 'delivery.min_order_rwf'")).scalar()
            logged = c.execute(sa.text("SELECT count(*) FROM setting_changes WHERE key = 'pricing.delivery_base_rwf'")).scalar()
        self.assertEqual((base, mins, logged), (800, 1500, 1))  # A's fee stands; B's change is the only new one

    def test_two_admins_changing_the_same_value_is_refused_not_overwritten(self):
        a, b = self.admin_browser(), self.admin_browser()
        loaded_b = self.settings_page_fields(b.get('/app/admin/settings').text, 'money')
        mine = self.settings_page_fields(a.get('/app/admin/settings').text, 'money')
        mine['pricing.delivery_base_rwf'] = '800'
        a.post('/app/admin/settings/money', data={**mine, 'reason': ''})
        theirs = {**loaded_b, 'pricing.delivery_base_rwf': '900'}
        r = b.post('/app/admin/settings/money', data={**theirs, 'reason': ''})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn('changed by someone else', r.text)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text("SELECT value FROM settings WHERE key = 'pricing.delivery_base_rwf'")).scalar(), 800)

    def test_a_form_without_loaded_values_still_works_as_before(self):
        r = self.save('money', pricing__delivery_base_rwf='700')
        self.assertEqual(r.status_code, 303, r.text)

    def test_saving_a_group_does_not_rewrite_values_nobody_changed(self):
        # the contact areas come from the file with more decimals than the form shows; saving the group must leave them
        fields = self.settings_page_fields(self.admin_browser().get('/app/admin/settings').text, 'contact')
        r = self.admin_browser().post('/app/admin/settings/contact',
                                      data={**fields, 'reason': 'only the phone'})
        self.assertEqual(r.status_code, 303, r.text)
        with self.engine.connect() as c:
            changed = [row[0] for row in c.execute(sa.text('SELECT key FROM setting_changes'))]
        self.assertEqual(changed, [])

    def test_a_value_out_of_range_in_the_file_does_not_block_saving_something_else(self):
        from dataclasses import replace
        store = self.app.state.settings
        original = store.bases['delivery']
        try:
            store.bases['delivery'] = replace(original, min_order_rwf=250_000)  # outside the page's range, from "the file"
            store.invalidate()
            fields = self.settings_page_fields(self.admin_browser().get('/app/admin/settings').text, 'money')
            fields['pricing.delivery_base_rwf'] = '650'
            r = self.admin_browser().post('/app/admin/settings/money', data={**fields, 'reason': ''})
            self.assertEqual(r.status_code, 303, r.text)
            # the same without the page's loaded values (an older form): a value showing what is stored is not parsed
            plain = {k: v for k, v in fields.items() if not k.startswith('was:')}
            plain['pricing.delivery_base_rwf'] = '660'
            r = self.admin_browser().post('/app/admin/settings/money', data={**plain, 'reason': ''})
            self.assertEqual(r.status_code, 303, r.text)
            plain['delivery.min_order_rwf'] = '260000'  # but typing a new out-of-range value is still refused
            self.assertEqual(self.admin_browser().post('/app/admin/settings/money', data={**plain, 'reason': ''}).status_code, 400)
        finally:
            store.bases['delivery'] = original
            store.invalidate()

    def test_reviews_and_retention_windows_have_ranges(self):
        self.assertEqual(self.save('reviews', reviews__min_ratings_shown='1').status_code, 303)
        self.assertEqual(self.app.state.reviews.min_ratings_shown, 1)
        r = self.save('reviews', retention__notifications_days='5')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Keep notifications for: choose from 7 days to 365 days.', r.text)
        self.assertIn('1 day to 365 days', r.text)  # one day, not "1 days"

    def test_contact_details_saved_show_in_the_privacy_notice(self):
        r = self.save('contact', web__company_name='Kigali Eats Ltd', web__contact_email='Help@KigaliEats.rw')
        self.assertEqual(r.status_code, 303, r.text)
        page = self.browser(located=False).get('/app/privacy').text
        self.assertIn('Kigali Eats Ltd', page)
        self.assertIn('help@kigalieats.rw', page)

    # --- one restaurant's commission ----------------------------------------------------------------------------
    def test_one_restaurants_commission_changes_for_new_orders_and_its_owner_is_told(self):
        b = self.browser()
        self.add(b, 'm1')
        r, _ = self.place(b)
        before = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        r = self.admin_browser().post('/app/admin/settings/restaurants/r1/commission',
                                      data={'commission': '12.5', 'reason': 'Launch deal'})
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(r.headers['location'], '/app/admin/settings?saved=commission#commissions')
        self.add(b, 'm1')
        r, _ = self.place(b, landmark='Second order gate')
        after = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        with self.engine.connect() as c:
            cut = dict(c.execute(sa.text('SELECT id, commission_rwf FROM orders WHERE id IN (:a, :b)'),
                                 {'a': before, 'b': after}).all())
            self.assertEqual(cut, {before: 675, after: 563})  # 15% then 12.5% of 4,500, half up
            log = c.execute(sa.text('SELECT key, restaurant_id, old_value, new_value, reason FROM setting_changes'
                                    )).one()
            self.assertEqual(tuple(log), ('restaurant.commission_bps', 'r1', 1500, 1250, 'Launch deal'))
            note = c.execute(sa.text("SELECT title, body FROM notifications WHERE user_id = 'owner-1'")).one()
        self.assertEqual(note[0], 'Commission changed')
        self.assertIn('12.5%', note[1])
        self.assertIn('Commission: Imizi Kitchen', self.admin_browser().get('/app/admin/settings').text)

    def test_a_commission_above_the_highest_or_for_no_restaurant_is_refused(self):
        a = self.admin_browser()
        r = a.post('/app/admin/settings/restaurants/r1/commission', data={'commission': '60'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Commission: choose from 0% to 50%.', r.text)
        self.assertEqual(a.post('/app/admin/settings/restaurants/nope/commission',
                                data={'commission': '10'}).status_code, 404)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text("SELECT commission_bps FROM restaurants WHERE id = 'r1'")).scalar(),
                             1500)

    # --- the store ------------------------------------------------------------------------------------------
    def test_other_sites_pick_up_a_change_within_seconds(self):
        ticks = [0.0]
        other = settings.Store(self.engine, {'pricing': load_pricing_config()}, ttl=5, clock=lambda: ticks[0])
        self.assertEqual(other.current('pricing').delivery_base_rwf, 500)
        self.save('money', pricing__delivery_base_rwf='700')
        ticks[0] = 4.9
        self.assertEqual(other.current('pricing').delivery_base_rwf, 500)  # still the copy it read
        ticks[0] = 5.0
        self.assertEqual(other.current('pricing').delivery_base_rwf, 700)

    # --- sign-in, menu, wallet and upload limits ---------------------------------------------------------------
    def test_the_page_has_the_limit_groups(self):
        page = self.admin_browser().get('/app/admin/settings').text
        for title in ('Ordering', 'Sign-in and menu limits', 'Wallet and uploads'):
            self.assertIn(f'>{title}<', page)
        self.assertRegex(page, r'<input id="auth\.lockout_seconds" name="auth\.lockout_seconds" value="15"')
        self.assertIn('1 min to 1,440 min', page)
        self.assertRegex(page, r'<input id="documents\.max_bytes" name="documents\.max_bytes" value="8"')

    def test_a_lower_highest_dish_price_applies_to_the_next_edit(self):
        r = self.save('limits', 'Keep prices sane', menu__max_price_rwf='20000')
        self.assertEqual(r.status_code, 303, r.text)
        owner = self.owner_browser()
        r = owner.post('/app/restaurant/menu/m3', data={'price': '25000'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('at most 20,000 RWF', r.text)
        self.assertEqual(self.one("SELECT price_rwf FROM menu_items WHERE id = 'm3'")[0], 6500)

    def test_fewer_wrong_codes_lock_sooner(self):
        self.assertEqual(self.save('limits', auth__max_attempts='3').status_code, 303)
        self.assertEqual(self.app.state.auth.cfg.max_attempts, 3)
        self.assertEqual(self.auth.cfg.max_attempts, 5)  # the service the caller built is not touched
        api, phone = client(self.app), self.phone()
        self.assertEqual(api.post('/auth/request-code', json={'phone': phone}).status_code, 202)
        wrong = '000000' if self.sender.last(phone) != '000000' else '111111'
        for _ in range(3):
            api.post('/auth/verify', json={'phone': phone, 'code': wrong})
        r = api.post('/auth/verify', json={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual(r.status_code, 429, r.text)  # locked after 3, though the file allows 5
        self.assertIn('Too many wrong codes', r.text)

    def test_a_lock_typed_in_minutes_is_kept_in_seconds(self):
        self.assertEqual(self.save('limits', auth__lockout_seconds='30').status_code, 303)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text("SELECT value FROM settings WHERE key = 'auth.lockout_seconds'")).scalar(),
                             1800)
        self.assertEqual(self.app.state.auth.cfg.lockout_seconds, 1800)
        self.assertIn('30 min', self.admin_browser().get('/app/admin/settings').text)

    def test_wallet_limits_must_fit_together(self):
        r = self.save('wallet', wallet__min_top_up_rwf='40000', wallet__max_top_up_rwf='20000')
        self.assertEqual(r.status_code, 400)
        self.assertIn('The smallest top-up cannot be above the largest.', r.text)
        r = self.save('wallet', wallet__max_top_up_rwf='2000000', wallet__max_balance_rwf='1000000')
        self.assertEqual(r.status_code, 400)
        self.assertIn('The largest top-up cannot be above the highest balance.', r.text)

    def test_upload_sizes_can_go_down_but_not_above_the_file(self):
        from app.api import create_app
        from app.documents import DocumentsConfig
        small = create_app(self.engine, self.auth, lambda: self.clock_now(), provider=self.provider,
                           documents_cfg=DocumentsConfig(3_000_000, 12, ('image/png',)))
        b = client(small)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        page = b.get('/app/admin/settings').text
        self.assertIn('1 MB to 3 MB', page)
        r = b.post('/app/admin/settings/wallet', data={'documents.max_bytes': '5', 'reason': ''})
        self.assertEqual(r.status_code, 400)
        self.assertIn('at most 3 MB, the size the server accepts', r.text)
        r = b.post('/app/admin/settings/wallet', data={'documents.max_bytes': '2', 'reason': ''})
        self.assertEqual(r.status_code, 303, r.text)
        small.state.settings.invalidate()
        with small.state.settings.engine.connect():
            self.assertEqual(small.state.settings.snapshot()['documents'].max_bytes, 2_000_000)

    def clock_now(self):
        from test_web import NOW
        return NOW

    def test_a_stored_value_that_no_longer_fits_falls_back_to_the_file(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO settings (key, value) VALUES ('pricing.delivery_base_rwf', '999999'),"
                              "('pricing.delivery_per_km_rwf', '\"abc\"'), ('pricing.courier_base_rwf', '450')"))
        self.app.state.settings.invalidate()
        b = self.browser()
        self.assertIn('Delivery 890 RWF', self.card(b.get('/app/').text))
        current = self.app.state.settings.current('pricing')
        self.assertEqual((current.delivery_base_rwf, current.delivery_per_km_rwf, current.courier_base_rwf),
                         (500, 300, 450))
        self.assertEqual(self.admin_browser().get('/app/admin/settings').status_code, 200)


if __name__ == '__main__':
    unittest.main()
