"""Saved delivery addresses: a default one, the screens, and the map page.

The map itself runs in the browser (Leaflet, served by the app; map pictures and place search come from
OpenStreetMap and Esri, and only on the page that draws the map). These tests cover everything the server decides:
what is accepted, which address is the default, who may touch which address, and which pages load which code.
"""
import re
import sys
import unittest
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import addresses  # noqa: E402
from test_web import CITY, NEAR, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

ADDRESS = '/app/more/address'
KIMIRONKO = (-1.9490, 30.1260)


def visible(html):
    return re.sub(r'<[^>]+>', ' ', html).replace('&#39;', "'").replace('&amp;', '&')


class ValidationTests(unittest.TestCase):
    def test_a_good_address_is_cleaned(self):
        values, errors = addresses.clean({'label': '  Home ', 'landmark': ' Blue gate ', 'lat': '-1.9441', 'lng': '30.0619'})
        self.assertEqual(errors, {})
        self.assertEqual(values, {'label': 'Home', 'landmark': 'Blue gate', 'lat': -1.9441, 'lng': 30.0619})

    def test_the_limits_are_the_ones_the_screens_promise(self):
        self.assertEqual((addresses.MAX_SAVED, addresses.MAX_LABEL, addresses.MAX_LANDMARK), (10, 40, 200))

    def test_each_coordinate_is_checked_against_rwanda_on_its_own(self):
        for lat, lng in ((-10, 30.1), (5, 30.1), (-0.5, 30.1), (-3.5, 30.1), (-1.95, 40), (-1.95, 25), (-1.95, 31.5)):
            with self.subTest(lat=lat, lng=lng):
                self.assertIn('place', addresses.clean({'label': 'Home', 'lat': lat, 'lng': lng})[1])
        for lat, lng in ((-2.9, 28.8), (-1.0, 31.0), (-1.95, 30.1)):  # the edges of the box are in
            self.assertEqual(addresses.clean({'label': 'Home', 'lat': lat, 'lng': lng})[1], {}, (lat, lng))

    def test_the_landmark_is_optional(self):
        values, errors = addresses.clean({'label': 'Work', 'lat': -1.95, 'lng': 30.1})
        self.assertEqual((errors, values['landmark']), ({}, ''))

    def test_bad_labels_are_refused(self):
        for label in ('', '   ', 'x' * 41, 'Ho\x00me', 'Ho\nme', None, 5):
            with self.subTest(label=label):
                self.assertIn('label', addresses.clean({'label': label, 'lat': -1.95, 'lng': 30.1})[1])

    def test_invisible_formatting_and_separator_characters_are_refused_but_accents_are_not(self):
        for bad in ('\u202eHome', 'Ho\u200bme', 'Ho\u200dme', '\ufeffHome', 'Ho\u2028me', 'Ho\u2029me', 'Ho\u0085me', 'Ho\x7fme', 'Ho\u00adme'):
            with self.subTest(bad=repr(bad)):
                self.assertIn('label', addresses.clean({'label': bad, 'lat': -1.95, 'lng': 30.1})[1])
                self.assertIn('landmark', addresses.clean({'label': 'Home', 'landmark': bad, 'lat': -1.95, 'lng': 30.1})[1])
        values, errors = addresses.clean({'label': 'Caf\u00e9 \u00c9toile', 'landmark': 'pr\u00e8s du march\u00e9, \u201cgate\u201d', 'lat': -1.95, 'lng': 30.1})
        self.assertEqual(errors, {})

    def test_a_long_landmark_is_refused(self):
        self.assertIn('landmark', addresses.clean({'label': 'Home', 'landmark': 'x' * 201, 'lat': -1.95, 'lng': 30.1})[1])

    def test_places_outside_rwanda_and_nonsense_coordinates_are_refused(self):
        for lat, lng in ((0, 0), (-1.95, 10), (48.85, 2.35), (95, 30), ('abc', 30), (float('nan'), 30), (None, None),
                         ('', ''), (-1.95, float('inf')), (True, False)):
            with self.subTest(lat=lat, lng=lng):
                errors = addresses.clean({'label': 'Home', 'lat': lat, 'lng': lng})[1]
                self.assertIn('place', errors)

    def test_messages_never_repeat_what_was_typed(self):
        errors = addresses.clean({'label': '<script>' * 20, 'landmark': 'y' * 300, 'lat': 'zzz', 'lng': 'qqq'})[1]
        for message in errors.values():
            self.assertNotIn('script', message)
            self.assertNotIn('zzz', message)

    def test_missing_fields_count_as_empty(self):
        self.assertEqual(set(addresses.clean({})[1]), {'label', 'place'})


@unittest.skipUnless(READY, SKIP)
class ServiceTests(PageHarness, unittest.TestCase):
    def user(self):
        phone = self.phone()
        uid = 'a-' + phone[-6:]
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i,'customer',:p)"), {'i': uid, 'p': phone})
        return uid

    def add(self, uid, label='Home', make_default=False, point=CITY):
        with self.engine.begin() as c:
            return addresses.add(c, uid, {'label': label, 'landmark': '', 'lat': point[0], 'lng': point[1]}, make_default)

    def listing(self, uid):
        with self.engine.begin() as c:
            return addresses.list_for(c, uid)

    def test_the_first_address_becomes_the_default_and_later_ones_do_not(self):
        uid = self.user()
        first, second = self.add(uid, 'Home'), self.add(uid, 'Work')
        rows = {r['label']: r for r in self.listing(uid)}
        self.assertTrue(rows['Home']['is_default'])
        self.assertFalse(rows['Work']['is_default'])
        self.assertEqual((first['label'], second['label']), ('Home', 'Work'))

    def test_adding_as_default_moves_the_default_and_there_is_only_ever_one(self):
        uid = self.user()
        self.add(uid, 'Home')
        self.add(uid, 'Work', make_default=True)
        rows = self.listing(uid)
        self.assertEqual([r['label'] for r in rows if r['is_default']], ['Work'])

    def test_list_puts_the_default_first_then_newest_first(self):
        uid = self.user()
        self.add(uid, 'A')
        self.add(uid, 'B')
        self.add(uid, 'C')
        self.assertEqual([r['label'] for r in self.listing(uid)], ['A', 'C', 'B'])

    def test_choosing_another_default_moves_it_and_only_that_persons_addresses_are_touched(self):
        a, b = self.user(), self.user()
        self.add(a, 'Home')
        work = self.add(a, 'Work')
        self.add(b, 'Mine')
        with self.engine.begin() as c:
            addresses.set_default(c, a, work['id'])
        self.assertEqual([r['label'] for r in self.listing(a) if r['is_default']], ['Work'])
        self.assertEqual([r['label'] for r in self.listing(b) if r['is_default']], ['Mine'])

    def test_nobody_can_change_or_remove_another_persons_address(self):
        a, b = self.user(), self.user()
        mine = self.add(a, 'Home')
        with self.engine.begin() as c:
            with self.assertRaises(addresses.AddressNotFound):
                addresses.set_default(c, b, mine['id'])
            with self.assertRaises(addresses.AddressNotFound):
                addresses.remove(c, b, mine['id'])
            with self.assertRaises(addresses.AddressNotFound):
                addresses.set_default(c, a, 'no-such-id')
        self.assertEqual(len(self.listing(a)), 1)

    def test_removing_the_default_promotes_the_newest_remaining_address(self):
        uid = self.user()
        home = self.add(uid, 'Home')
        self.add(uid, 'Work')
        self.add(uid, 'Gym')
        with self.engine.begin() as c:
            addresses.remove(c, uid, home['id'])
        self.assertEqual([r['label'] for r in self.listing(uid) if r['is_default']], ['Gym'])
        self.assertEqual(len(self.listing(uid)), 2)

    def test_removing_the_last_address_leaves_no_default(self):
        uid = self.user()
        only = self.add(uid, 'Home')
        with self.engine.begin() as c:
            addresses.remove(c, uid, only['id'])
            self.assertIsNone(addresses.default_for(c, uid))
        self.assertEqual(self.listing(uid), [])

    def test_removing_a_non_default_address_keeps_the_default(self):
        uid = self.user()
        self.add(uid, 'Home')
        work = self.add(uid, 'Work')
        with self.engine.begin() as c:
            addresses.remove(c, uid, work['id'])
        self.assertEqual([r['label'] for r in self.listing(uid)], ['Home'])
        self.assertTrue(self.listing(uid)[0]['is_default'])

    def test_a_person_may_save_only_so_many(self):
        uid = self.user()
        for n in range(addresses.MAX_SAVED):
            self.add(uid, f'Place {n}')
        with self.assertRaises(addresses.TooManyAddresses):
            self.add(uid, 'One too many')
        self.assertEqual(len(self.listing(uid)), addresses.MAX_SAVED)

    def test_bad_input_raises_and_writes_nothing(self):
        uid = self.user()
        with self.engine.begin() as c:
            with self.assertRaises(ValueError):
                addresses.add(c, uid, {'label': '', 'landmark': '', 'lat': 0, 'lng': 0}, False)
        self.assertEqual(self.listing(uid), [])

    def test_default_for_returns_the_default_or_none(self):
        uid = self.user()
        with self.engine.begin() as c:
            self.assertIsNone(addresses.default_for(c, uid))
        self.add(uid, 'Home', point=KIMIRONKO)
        with self.engine.begin() as c:
            found = addresses.default_for(c, uid)
        self.assertEqual((found['label'], found['lat'], found['lng']), ('Home', KIMIRONKO[0], KIMIRONKO[1]))


@unittest.skipUnless(READY, SKIP)
class AddressPageTests(PageHarness, unittest.TestCase):
    def user_id(self, b):
        return self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]

    def save(self, b, label='Home', landmark='Blue gate', point=KIMIRONKO, **extra):
        data = {'label': label, 'landmark': landmark, 'lat': str(point[0]), 'lng': str(point[1]), **extra}
        return b.post(ADDRESS + '/new', data=data)

    def rows(self, b):
        with self.engine.begin() as c:
            return addresses.list_for(c, self.user_id(b))

    # --- the list ---------------------------------------------------------------------------------------------
    def test_an_empty_list_invites_the_first_address(self):
        b = self.browser()
        html = b.get(ADDRESS).text
        text = visible(html)
        self.assertIn('Default delivery address', text)
        self.assertIn('No saved addresses yet', text)
        self.assertRegex(html, rf'<a class="btn btn-pill" href="{ADDRESS}/new">Add new address</a>')
        self.assertRegex(html, r'<a class="link" href="/app/more">Back to More</a>')

    def test_the_default_is_shown_first_with_its_landmark_and_the_others_can_be_made_default_or_deleted(self):
        b = self.browser()
        self.save(b, 'Home', 'Blue gate')
        self.save(b, 'Work', 'Second floor')
        html = b.get(ADDRESS).text
        text = visible(html)
        self.assertLess(text.index('Home'), text.index('Work'))
        self.assertIn('Blue gate', text)
        self.assertRegex(text, r'Default')
        work = [r for r in self.rows(b) if r['label'] == 'Work'][0]
        home = [r for r in self.rows(b) if r['label'] == 'Home'][0]
        self.assertIn(f'action="{ADDRESS}/{work["id"]}/default"', html)
        self.assertNotIn(f'action="{ADDRESS}/{home["id"]}/default"', html)  # it already is the default
        for row in (home, work):
            self.assertIn(f'action="{ADDRESS}/{row["id"]}/delete"', html)

    def test_markup_in_a_label_is_escaped(self):
        b = self.browser()
        self.save(b, '<b>x</b>', '<script>alert(1)</script>')
        html = b.get(ADDRESS).text
        self.assertNotIn('<b>x</b>', html)
        self.assertNotIn('<script>alert(1)', html)

    def test_one_persons_addresses_never_show_to_another(self):
        a, b = self.browser(), self.browser()
        self.save(a, 'Secret flat')
        self.assertNotIn('Secret flat', b.get(ADDRESS).text)

    # --- adding -----------------------------------------------------------------------------------------------
    def test_the_add_page_has_the_map_the_three_layers_the_search_and_a_form(self):
        html = self.browser().get(ADDRESS + '/new').text
        self.assertRegex(html, r'<div id="map"[^>]*role="application"[^>]*aria-label="Map')
        for label in ('Normal', 'Satellite', 'Hybrid'):
            self.assertRegex(html, rf'<button[^>]*data-layer="{label.lower()}"[^>]*aria-pressed="(?:true|false)"[^>]*>{label}</button>')
        self.assertRegex(html, r'<input[^>]*type="search"[^>]*id="place-search"[^>]*autocomplete="off"')
        self.assertRegex(html, r'<button[^>]*id="place-go"[^>]*type="button"[^>]*>Search</button>')
        self.assertRegex(html, r'<button[^>]*id="use-my-location"[^>]*type="button"')
        self.assertRegex(html, r'<input type="hidden" name="lat"')
        self.assertRegex(html, r'<input type="hidden" name="lng"')
        self.assertRegex(html, r'<input[^>]*name="label"')
        self.assertRegex(html, r'<input[^>]*name="landmark"')
        self.assertRegex(html, r'<select[^>]*name="area"')  # the way to choose a place when scripts are off

    def test_the_map_code_comes_from_the_app_and_only_the_pictures_and_search_come_from_outside(self):
        html = self.browser().get(ADDRESS + '/new').text
        self.assertIn('/app/static/vendor/leaflet/leaflet.js', html)
        self.assertIn('/app/static/vendor/leaflet/leaflet.css', html)
        self.assertIn('/app/static/address-map.js', html)
        self.assertNotRegex(html, r'<script[^>]+src="https?://')
        self.assertNotRegex(html, r'<link[^>]+href="https?://')
        self.assertNotRegex(html, r'(?i)google')
        code = self.browser().get('/app/static/address-map.js')
        self.assertEqual(code.status_code, 200)
        for host in ('tile.openstreetmap.org', 'server.arcgisonline.com', 'nominatim.openstreetmap.org'):
            self.assertIn(host, code.text, host)  # the only places the map ever talks to
        self.assertEqual(sorted(set(re.findall(r'https://([a-z.]+)/', code.text))),
                         ['nominatim.openstreetmap.org', 'server.arcgisonline.com', 'tile.openstreetmap.org'])
        self.assertIn('countrycodes=rw', code.text)  # the search stays in Rwanda
        self.assertNotRegex(code.text, r'innerHTML')  # nothing from the search service is ever written in as markup
        self.assertNotRegex(code.text, r'(?i)google')

    def test_the_vendored_map_files_are_served_and_are_leaflet(self):
        b = self.browser()
        js = b.get('/app/static/vendor/leaflet/leaflet.js')
        css = b.get('/app/static/vendor/leaflet/leaflet.css')
        self.assertEqual((js.status_code, css.status_code), (200, 200))
        self.assertIn('Leaflet 1.9.4', js.text[:300])
        self.assertIn('.leaflet-pane', css.text)

    def test_no_other_page_loads_the_map_or_talks_to_the_map_hosts(self):
        b = self.browser()
        for path in ('/app/', '/app/more', '/app/more/wallet', ADDRESS, '/app/cart', '/app/orders', '/app/privacy'):
            html = b.get(path).text
            for needle in ('leaflet', 'openstreetmap', 'arcgisonline'):
                if path == '/app/privacy' and needle != 'leaflet':
                    continue  # the notice names them; it does not load them
                self.assertNotIn(needle, html.lower(), f'{path} {needle}')

    def test_the_map_starts_at_the_default_address_then_the_chosen_location_then_the_city_centre(self):
        fresh = self.browser(located=False)
        self.assertRegex(fresh.get(ADDRESS + '/new').text, r'data-lat="-1\.9441"[^>]*data-lng="30\.0619"|data-lng="30\.0619"[^>]*data-lat="-1\.9441"')
        located = self.browser()  # a pin near the city
        self.assertRegex(located.get(ADDRESS + '/new').text, r'data-lat="-1\.9351"')
        saved = self.browser()
        self.save(saved, 'Home', point=KIMIRONKO)
        self.assertRegex(saved.get(ADDRESS + '/new').text, r'data-lat="-1\.949"')

    def test_saving_an_address_returns_to_the_list_and_the_first_one_becomes_the_default_and_the_delivery_spot(self):
        b = self.browser(located=False)
        r = self.save(b, 'Home', 'Blue gate')
        self.assertEqual((r.status_code, r.headers['location']), (303, ADDRESS + '?saved=1'))
        row = self.rows(b)[0]
        self.assertEqual((row['label'], row['landmark'], row['is_default']), ('Home', 'Blue gate', True))
        self.assertAlmostEqual(row['lat'], KIMIRONKO[0])
        cookie = unquote(r.headers['set-cookie'])
        self.assertIn('ke_loc=', r.headers['set-cookie'])
        self.assertIn('Home', cookie)
        self.assertIn('Address saved', visible(b.get(ADDRESS + '?saved=1').text))
        self.assertNotIn('Address saved', visible(b.get(ADDRESS).text))

    def test_a_second_address_does_not_move_the_delivery_spot_unless_it_is_made_default(self):
        b = self.browser(located=False)
        self.save(b, 'Home')
        r = self.save(b, 'Work')
        self.assertNotIn('ke_loc=', r.headers.get('set-cookie', ''))
        r = self.save(b, 'Gym', make_default='1')
        self.assertIn('ke_loc=', r.headers['set-cookie'])
        self.assertEqual([x['label'] for x in self.rows(b) if x['is_default']], ['Gym'])

    def test_choosing_an_area_works_without_the_map(self):
        b = self.browser(located=False)
        r = b.post(ADDRESS + '/new', data={'label': 'Office', 'landmark': '', 'lat': '', 'lng': '', 'area': '0'})
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(self.rows(b)[0]['label'], 'Office')

    def test_an_area_that_is_not_in_the_list_is_refused_not_a_crash(self):
        b = self.browser(located=False)
        for area in ('99', '-1', '1.5', 'abc', '\u0660', '  '):
            with self.subTest(area):
                r = b.post(ADDRESS + '/new', data={'label': 'Office', 'landmark': '', 'lat': '', 'lng': '', 'area': area})
                self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self.rows(b), [])

    def test_the_default_address_wins_over_the_location_cookie_when_the_map_opens(self):
        b = self.browser(located=False)
        self.save(b, 'Home', point=KIMIRONKO)
        b.post('/app/location', data={'lat': str(NEAR[0]), 'lng': str(NEAR[1])})  # the cookie now points elsewhere
        html = b.get(ADDRESS + '/new').text
        self.assertRegex(html, r'data-lat="-1\.949"')
        self.assertNotIn('data-lat="-1.9351"', html)

    def test_bad_addresses_are_refused_with_messages_beside_the_form_and_what_was_typed_is_kept(self):
        b = self.browser()
        cases = {'no label': {'label': ''}, 'long label': {'label': 'x' * 41}, 'long landmark': {'landmark': 'y' * 201},
                 'not a number': {'lat': 'abc'}, 'out of range': {'lat': '95'}, 'outside Rwanda': {'lat': '48.85', 'lng': '2.35'},
                 'no place': {'lat': '', 'lng': ''}, 'nan': {'lat': 'nan'}}
        before = len(self.rows(b))
        for label, over in cases.items():
            with self.subTest(label):
                r = self.save(b, **{'label': 'Home', **over})
                self.assertEqual(r.status_code, 400, r.text)
                self.assertRegex(r.text, r'class="(?:field-)?error"')
                self.assertRegex(r.text, r'id="map"')  # the form is shown again, with its map
        self.assertEqual(len(self.rows(b)), before)
        r = self.save(b, label='', landmark='Keep me')
        self.assertIn('value="Keep me"', r.text)

    def test_the_limit_on_saved_addresses_is_explained(self):
        b = self.browser()
        for n in range(addresses.MAX_SAVED):
            self.assertEqual(self.save(b, f'Place {n}').status_code, 303)
        r = self.save(b, 'One too many')
        self.assertEqual(r.status_code, 409)
        self.assertIn('up to', visible(r.text))
        self.assertIn('Delete one', visible(r.text))

    # --- default and delete -----------------------------------------------------------------------------------
    def test_making_an_address_the_default_also_sets_where_orders_go(self):
        b = self.browser(located=False)
        self.save(b, 'Home')
        self.save(b, 'Work', point=(-1.9560, 30.1130))
        work = [r for r in self.rows(b) if r['label'] == 'Work'][0]
        r = b.post(f'{ADDRESS}/{work["id"]}/default')
        self.assertEqual((r.status_code, r.headers['location']), (303, ADDRESS))
        self.assertIn('ke_loc=', r.headers['set-cookie'])
        self.assertIn('Work', unquote(r.headers['set-cookie']))
        self.assertEqual([x['label'] for x in self.rows(b) if x['is_default']], ['Work'])

    def test_deleting_an_address_and_the_new_default_takes_its_place(self):
        b = self.browser(located=False)
        self.save(b, 'Home')
        self.save(b, 'Work')
        home = [r for r in self.rows(b) if r['label'] == 'Home'][0]
        r = b.post(f'{ADDRESS}/{home["id"]}/delete')
        self.assertEqual((r.status_code, r.headers['location']), (303, ADDRESS))
        self.assertEqual([(x['label'], x['is_default']) for x in self.rows(b)], [('Work', True)])

    def test_another_persons_address_is_not_found_for_both_actions(self):
        a, b = self.browser(), self.browser()
        self.save(a, 'Home')
        mine = self.rows(a)[0]
        self.assertEqual(b.post(f'{ADDRESS}/{mine["id"]}/default').status_code, 404)
        self.assertEqual(b.post(f'{ADDRESS}/{mine["id"]}/delete').status_code, 404)
        self.assertEqual(b.post(f'{ADDRESS}/no-such-id/delete').status_code, 404)
        self.assertEqual(len(self.rows(a)), 1)

    # --- guards -----------------------------------------------------------------------------------------------
    def test_every_address_page_needs_a_signed_in_customer_and_posts_check_where_they_came_from(self):
        anon = client(self.app)
        for path in (ADDRESS, ADDRESS + '/new'):
            r = anon.get(path)
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'), path)
        for path in (ADDRESS + '/new', f'{ADDRESS}/x/default', f'{ADDRESS}/x/delete'):
            r = anon.post(path, data={})
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'), path)
        b = self.browser()
        self.save(b, 'Home')
        mine = self.rows(b)[0]
        for path, data in ((ADDRESS + '/new', {'label': 'X', 'lat': '-1.95', 'lng': '30.1'}),
                           (f'{ADDRESS}/{mine["id"]}/default', {}), (f'{ADDRESS}/{mine["id"]}/delete', {})):
            r = b.post(path, data=data, headers={'Origin': 'https://evil.example'})
            self.assertEqual(r.status_code, 403, path)
        self.assertEqual(len(self.rows(b)), 1)

    # --- signing in on a new device ---------------------------------------------------------------------------
    def test_signing_in_again_brings_the_default_address_back_as_the_delivery_spot(self):
        b = self.browser(located=False)
        self.save(b, 'Home', point=KIMIRONKO)
        fresh = client(self.app)  # a new device: no location cookie
        fresh.post('/app/sign-in', data={'phone': b.phone})
        r = fresh.post('/app/verify', data={'phone': b.phone, 'code': self.sender.last(b.phone)})
        self.assertEqual(r.status_code, 303)
        self.assertIn('ke_loc=', r.headers['set-cookie'])
        self.assertIn('Home', unquote(r.headers['set-cookie']))
        self.assertEqual(fresh.get('/app/').status_code, 200)  # no detour through "choose your location"

    def test_signing_in_with_no_default_address_sets_no_location(self):
        b = self.browser(located=False)
        fresh = client(self.app)
        fresh.post('/app/sign-in', data={'phone': b.phone})
        r = fresh.post('/app/verify', data={'phone': b.phone, 'code': self.sender.last(b.phone)})
        self.assertNotIn('ke_loc=', r.headers['set-cookie'])


if __name__ == '__main__':
    unittest.main()
