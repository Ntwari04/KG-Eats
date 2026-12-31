"""One site per audience: customer, restaurant, courier and admin.

A server started with a surface (KE_SURFACE, or create_app(surface=...)) serves only the pages and API routes for
that audience, keeps its sign-in in its own cookie so the four sites can run side by side on one computer, and
lets only that audience's accounts sign in. With no surface ("all") the app behaves exactly as before.
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import surfaces  # noqa: E402
from app.api import create_app  # noqa: E402
from test_web import NEAR, NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

SITES = ('customer', 'restaurant', 'courier', 'admin')


class PureTests(unittest.TestCase):
    def test_the_known_surfaces(self):
        self.assertEqual(surfaces.SURFACES, ('all',) + SITES)

    def test_parse_accepts_each_name_and_refuses_anything_else_without_repeating_it(self):
        for name in surfaces.SURFACES:
            self.assertEqual(surfaces.parse(name), name)
        for bad in ('', 'Customer', 'staff', 'admin ', None, 5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as caught:
                    surfaces.parse(bad)
                self.assertNotIn(repr(bad), str(caught.exception).replace('one of', ''))
                self.assertIn('all, customer, restaurant, courier, admin', str(caught.exception))

    def test_from_env_defaults_to_all_and_reads_ke_surface(self):
        self.assertEqual(surfaces.from_env({}), 'all')
        self.assertEqual(surfaces.from_env({'KE_SURFACE': ''}), 'all')
        self.assertEqual(surfaces.from_env({'KE_SURFACE': 'courier'}), 'courier')
        with self.assertRaises(ValueError):
            surfaces.from_env({'KE_SURFACE': 'nope'})

    def test_each_site_keeps_its_sign_in_in_its_own_cookie(self):
        self.assertEqual(surfaces.session_cookie('all'), 'ke_session')
        names = {s: surfaces.session_cookie(s) for s in SITES}
        self.assertEqual(names, {'customer': 'ke_session_customer', 'restaurant': 'ke_session_restaurant',
                                 'courier': 'ke_session_courier', 'admin': 'ke_session_admin'})
        self.assertEqual(len(set(names.values()) | {'ke_session'}), 5)

    def test_who_may_sign_in_where(self):
        self.assertIsNone(surfaces.sign_in_roles('all'))
        self.assertEqual(surfaces.sign_in_roles('customer'), frozenset({'customer'}))
        self.assertEqual(surfaces.sign_in_roles('admin'), frozenset({'admin'}))
        # a new courier or restaurant owner signs up as a customer and applies on that site
        self.assertEqual(surfaces.sign_in_roles('restaurant'), frozenset({'restaurant', 'customer'}))
        self.assertEqual(surfaces.sign_in_roles('courier'), frozenset({'courier', 'customer'}))

    def test_every_site_but_the_admins_makes_new_accounts(self):
        self.assertTrue(surfaces.creates_accounts('all'))
        self.assertTrue(surfaces.creates_accounts('customer'))
        self.assertTrue(surfaces.creates_accounts('courier'))
        self.assertTrue(surfaces.creates_accounts('restaurant'))  # how a new restaurant applies
        self.assertFalse(surfaces.creates_accounts('admin'))

    def test_where_each_account_lands(self):
        self.assertEqual(surfaces.landing('all', 'customer'), '/app/')
        self.assertEqual(surfaces.landing('customer', 'customer'), '/app/')
        self.assertEqual(surfaces.landing('restaurant', 'restaurant'), '/app/restaurant/dashboard')
        self.assertEqual(surfaces.landing('courier', 'courier'), '/app/courier/offers')
        self.assertEqual(surfaces.landing('courier', 'customer'), '/app/courier/apply')
        self.assertEqual(surfaces.landing('restaurant', 'customer'), '/app/restaurant/apply')
        self.assertEqual(surfaces.landing('admin', 'admin'), '/app/admin/operations')
        self.assertEqual(surfaces.landing('all', 'admin'), '/app/admin/operations')

    def test_each_sites_home_page_is_served_by_that_site(self):
        self.assertEqual(surfaces.home('all'), '/app/')
        self.assertEqual(surfaces.home('customer'), '/app/')
        self.assertEqual(surfaces.home('restaurant'), '/app/restaurant/dashboard')
        self.assertEqual(surfaces.home('courier'), '/app/courier/offers')
        self.assertEqual(surfaces.home('admin'), '/app/admin/operations')
        for site in SITES:
            self.assertTrue(surfaces.allows(site, 'GET', surfaces.home(site)))

    def test_the_all_surface_allows_every_path(self):
        for method, path in (('GET', '/app/admin/couriers'), ('POST', '/orders'), ('GET', '/anything/at/all')):
            self.assertTrue(surfaces.allows('all', method, path))

    RULES = (
        # shared by every site
        ('GET', '/health', SITES), ('GET', '/', SITES), ('GET', '/app/sign-in', SITES), ('POST', '/app/sign-in', SITES),
        ('POST', '/app/verify', SITES), ('POST', '/app/sign-out', SITES), ('POST', '/app/sign-out-everywhere', SITES),
        ('GET', '/app/privacy', SITES), ('GET', '/app/static/style.css', SITES), ('GET', '/app/static/fonts/plus-jakarta-sans-latin.woff2', SITES),
        ('POST', '/auth/request-code', SITES), ('POST', '/auth/verify', SITES), ('POST', '/auth/sign-out', SITES),
        ('GET', '/me', SITES), ('GET', '/app/sw.js', SITES),
        ('POST', '/app/push/subscribe', ('customer', 'restaurant', 'courier')),
        ('POST', '/app/push/unsubscribe', ('customer', 'restaurant', 'courier')),
        # the customer site
        ('GET', '/app', ('customer',)), ('GET', '/app/welcome', ('customer',)), ('GET', '/app/', ('customer',)), ('GET', '/app/cart', ('customer',)),
        ('POST', '/app/checkout', ('customer',)), ('GET', '/app/orders/abc', ('customer',)),
        ('GET', '/app/restaurants/r1', ('customer',)),  # plural: a customer page, not the restaurant owner's
        ('GET', '/app/more/wallet', ('customer',)), ('GET', '/app/discover', ('customer',)),
        ('GET', '/restaurants', ('customer',)), ('GET', '/restaurants/r1/menu', ('customer',)),
        ('POST', '/quotes', ('customer',)), ('POST', '/orders', ('customer',)), ('GET', '/orders', ('customer',)),
        ('GET', '/orders/abc', ('customer',)), ('POST', '/orders/abc/pay', ('customer',)),
        # the restaurant site
        ('GET', '/app/restaurant/orders', ('restaurant',)), ('POST', '/app/restaurant/orders/x/accept', ('restaurant',)),
        ('GET', '/app/restaurant/menu', ('restaurant',)),
        ('GET', '/restaurant/orders', ('restaurant',)), ('POST', '/restaurant/orders/x/accept', ('restaurant',)),
        ('GET', '/restaurant/earnings', ('restaurant',)), ('PATCH', '/restaurant/menu/m1', ('restaurant',)),
        ('PATCH', '/restaurants/r1/location', ('restaurant',)),
        # the courier site
        ('GET', '/app/courier/apply', ('courier',)), ('POST', '/app/courier/apply', ('courier',)),
        ('GET', '/app/courier/offers', ('courier',)), ('POST', '/app/courier/orders/x/picked_up', ('courier',)),
        ('GET', '/courier/offers', ('courier',)), ('POST', '/courier/kyc', ('courier',)),
        ('POST', '/courier/documents/id', ('courier',)), ('PATCH', '/courier/online', ('courier',)),
        # the admin site
        ('GET', '/app/admin/operations', ('admin',)), ('GET', '/app/admin/couriers', ('admin',)),
        ('POST', '/app/admin/couriers/c1/approve', ('admin',)), ('GET', '/app/admin/sign-ins', ('admin',)),
        ('GET', '/admin/couriers', ('admin',)), ('GET', '/admin/stats', ('admin',)),
        ('GET', '/admin/reconciliation', ('admin',)), ('GET', '/admin/auth-events', ('admin',)),
        ('POST', '/payments/simulated/p1/outcome', ('admin',)),
    )

    def test_which_site_serves_which_path(self):
        for method, path, served_on in self.RULES:
            for site in SITES:
                with self.subTest(method=method, path=path, site=site):
                    self.assertEqual(surfaces.allows(site, method, path), site in served_on)

    def test_a_path_nobody_listed_is_refused_on_every_site_but_all(self):
        for site in SITES:
            self.assertFalse(surfaces.allows(site, 'GET', '/something-new'))
            self.assertFalse(surfaces.allows(site, 'GET', '/applications'))
        self.assertTrue(surfaces.allows('all', 'GET', '/something-new'))

    def test_look_alike_paths_do_not_slip_through(self):
        # prefixes are matched on whole path segments
        self.assertFalse(surfaces.allows('admin', 'GET', '/app/administrator'))
        self.assertFalse(surfaces.allows('courier', 'GET', '/app/couriers'))
        self.assertFalse(surfaces.allows('restaurant', 'GET', '/app/restaurants/r1'))
        self.assertFalse(surfaces.allows('customer', 'GET', '/app/admin/x'))
        self.assertFalse(surfaces.allows('customer', 'GET', '/app/admin'))
        self.assertFalse(surfaces.allows('customer', 'GET', '/admin/stats'))
        self.assertFalse(surfaces.allows('customer', 'PATCH', '/restaurants/r1/location'))
        self.assertTrue(surfaces.allows('customer', 'GET', '/restaurants/r1/menu'))


@unittest.skipUnless(READY, SKIP)
class SiteTests(PageHarness, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sites = {s: create_app(cls.engine, cls.auth, lambda: NOW, provider=cls.provider, simulated_payments=True,
                                   wallet_cfg=cls.wallet_on, surface=s) for s in SITES}

    def sign_in(self, site, phone, role=None, located=False):
        """A browser signed in on one site. role: make the account first (the customer site makes customers itself)."""
        if role:
            with self.engine.begin() as c:
                c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i, :r, :p) ON CONFLICT (phone) DO "
                                  "UPDATE SET role = :r"), {'i': f'{role}-{phone[-4:]}', 'r': role, 'p': phone})
        b = client(self.sites[site])
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        b.last_verify = r
        if located and r.status_code == 303:
            b.post('/app/location', data={'lat': str(NEAR[0]), 'lng': str(NEAR[1])})
        return b

    def staff_phone(self, tail):  # a valid Rwandan number outside the ranges the other tests use
        return f'+250789{int(tail):06d}'

    # --- the app itself ---------------------------------------------------------------------------------------
    def test_the_app_with_no_surface_is_unchanged(self):
        self.assertEqual(self.app.state.surface, 'all')
        self.assertEqual(self.app.state.session_cookie, 'ke_session')
        b = self.browser()
        self.assertIsNotNone(b.cookies.get('ke_session'))
        self.assertEqual(b.get('/app/').status_code, 200)

    def test_an_unknown_surface_is_refused_when_the_app_is_made(self):
        with self.assertRaises(ValueError):
            create_app(self.engine, self.auth, lambda: NOW, surface='staff')

    def test_every_route_is_served_by_at_least_one_site(self):
        for route in self.app.routes:
            if not hasattr(route, 'methods') or route.path in ('/docs', '/redoc', '/openapi.json'):
                continue
            for method in route.methods - {'HEAD', 'OPTIONS'}:
                with self.subTest(method=method, path=route.path):
                    path = re.sub(r'\{[^}]+\}', 'x', route.path)
                    self.assertTrue(any(surfaces.allows(s, method, path) for s in SITES),
                                    f'{method} {route.path} is on no site, so nobody could reach it')

    def test_a_route_is_only_served_on_sites_that_can_sign_its_role_in(self):
        for route in self.app.routes:
            if not hasattr(route, 'methods') or not hasattr(route, 'dependant'):
                continue
            guards = [d.call for d in route.dependant.dependencies if hasattr(d.call, 'allowed_roles')]
            if not guards:
                continue
            roles = set(guards[0].allowed_roles)
            for method in route.methods - {'HEAD', 'OPTIONS'}:
                path = re.sub(r'\{[^}]+\}', 'x', route.path)
                for site in SITES:
                    if surfaces.allows(site, method, path):
                        with self.subTest(method=method, path=route.path, site=site):
                            self.assertTrue(roles & surfaces.sign_in_roles(site),
                                            f'{method} {route.path} needs {sorted(roles)} but {site} signs in '
                                            f'{sorted(surfaces.sign_in_roles(site))}')

    def test_a_role_only_route_is_on_the_site_for_that_role(self):
        # an admin-only route must not be on any other site, and likewise for restaurants
        for route in self.app.routes:
            if not hasattr(route, 'methods') or not hasattr(route, 'dependant'):
                continue
            guards = [d.call for d in route.dependant.dependencies if hasattr(d.call, 'allowed_roles')]
            if not guards or set(guards[0].allowed_roles) not in ({'admin'}, {'restaurant'}):
                continue
            only = next(iter(guards[0].allowed_roles))
            for method in route.methods - {'HEAD', 'OPTIONS'}:
                path = re.sub(r'\{[^}]+\}', 'x', route.path)
                served = [s for s in SITES if surfaces.allows(s, method, path)]
                with self.subTest(method=method, path=route.path):
                    self.assertEqual(served, [only])

    # --- what each site shows -----------------------------------------------------------------------------------
    def test_every_site_serves_its_sign_in_page_health_and_the_fonts(self):
        for site in SITES:
            with self.subTest(site=site):
                b = client(self.sites[site])
                self.assertEqual(b.get('/app/sign-in').status_code, 200)
                self.assertEqual(b.get('/health').status_code, 200)
                self.assertEqual(b.get('/app/static/fonts/plus-jakarta-sans-latin.woff2').status_code, 200)
                self.assertEqual(b.get('/app/privacy').status_code, 200)

    def test_the_other_sites_pages_do_not_exist_here(self):
        wrong = {'customer': ('/app/admin/operations', '/app/restaurant/orders', '/app/courier/offers'),
                 'restaurant': ('/app/', '/app/cart', '/app/admin/operations', '/app/courier/offers'),
                 'courier': ('/app/', '/app/cart', '/app/admin/operations', '/app/restaurant/orders'),
                 'admin': ('/app/', '/app/cart', '/app/restaurant/orders', '/app/courier/offers')}
        for site, paths in wrong.items():
            b = client(self.sites[site])
            for path in paths:
                with self.subTest(site=site, path=path):
                    r = b.get(path)
                    self.assertEqual(r.status_code, 404, r.text[:200])
                    self.assertIn('another', r.text.lower())  # a page, not a stack trace

    def test_the_json_api_is_split_the_same_way(self):
        c, a = client(self.sites['customer']), client(self.sites['admin'])
        self.assertEqual(c.get('/admin/stats').status_code, 404)
        self.assertEqual(c.get('/courier/offers').status_code, 404)
        self.assertEqual(a.get('/orders').status_code, 404)
        self.assertEqual(a.post('/quotes', json={}).status_code, 404)
        self.assertEqual(a.get('/admin/stats').status_code, 401)  # present, and it wants a sign-in
        self.assertEqual(c.get('/orders').status_code, 401)
        r = c.get('/admin/stats')
        self.assertEqual(r.json(), {'detail': 'Not found'})

    def test_the_other_site_404_never_runs_the_route(self):
        # a POST to a page that is not on this site must not reach its handler or even check the form
        b = client(self.sites['admin'])
        r = b.post('/app/checkout', data={})
        self.assertEqual(r.status_code, 404)
        self.assertNotIn('location', r.headers)

    def test_the_go_to_home_button_leads_somewhere_this_site_has(self):
        elsewhere = {'customer': '/app/admin/operations', 'restaurant': '/app/cart', 'courier': '/app/cart',
                     'admin': '/app/cart'}  # a page that is on another site: this site answers with its error page
        for site in SITES:
            with self.subTest(site=site):
                html = client(self.sites[site]).get(elsewhere[site]).text
                home = re.search(r'<a class="btn" href="([^"]+)">Go to home</a>', html).group(1)
                self.assertEqual(home, surfaces.home(site))
                self.assertTrue(surfaces.allows(site, 'GET', home))

    def test_the_front_door_depends_on_the_site(self):
        c = client(self.sites['customer'])
        self.assertEqual((c.get('/').status_code, c.get('/').headers['location']), (303, '/app/welcome'))
        self.assertEqual(c.get('/app/welcome').status_code, 200)
        for site in ('restaurant', 'courier', 'admin'):
            with self.subTest(site=site):
                b = client(self.sites[site])
                r = b.get('/')
                self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))
                self.assertEqual(b.get('/app/welcome').status_code, 404)

    def test_the_sign_in_page_names_the_audience(self):
        words = {'customer': 'order from nearby', 'restaurant': 'for restaurants', 'courier': 'for couriers',
                 'admin': 'kigali eats admin'}
        for site, word in words.items():
            with self.subTest(site=site):
                html = client(self.sites[site]).get('/app/sign-in').text
                self.assertIn(word, re.sub(r'<[^>]+>', ' ', html).lower())
        staff = client(self.sites['admin']).get('/app/sign-in').text
        self.assertNotIn('Add your restaurant', staff)
        self.assertNotIn('Deliver with us', staff)

    # --- signing in -------------------------------------------------------------------------------------------
    def test_each_site_signs_its_own_audience_in_with_its_own_cookie(self):
        cases = (('customer', None, '/app/start'), ('restaurant', 'restaurant', '/app/restaurant/dashboard'),
                 ('courier', 'courier', '/app/courier/offers'), ('admin', 'admin', '/app/admin/operations'))
        for n, (site, role, landing) in enumerate(cases):
            with self.subTest(site=site):
                phone = self.staff_phone(f'4{n}0')
                b = self.sign_in(site, phone, role)
                self.assertEqual((b.last_verify.status_code, b.last_verify.headers['location']), (303, landing))
                self.assertIsNotNone(b.cookies.get(f'ke_session_{site}'))
                self.assertNotIn('ke_session', list(b.cookies.keys()))
                r = b.get(landing)  # served here, and this browser is recognised as signed in
                self.assertNotEqual(r.status_code, 404)
                self.assertNotEqual(r.headers.get('location'), '/app/sign-in')

    def test_two_sites_on_one_computer_do_not_sign_each_other_out(self):
        # a browser shares cookies across ports: signing in on the courier site must not replace the admin's
        browser = client(self.sites['admin'])
        admin_phone = self.staff_phone('510')
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('adm-510','admin',:p)"), {'p': admin_phone})
        browser.post('/app/sign-in', data={'phone': admin_phone})
        browser.post('/app/verify', data={'phone': admin_phone, 'code': self.sender.last(admin_phone)})
        courier_phone = self.staff_phone('511')
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('cou-511','courier',:p)"), {'p': courier_phone})
        # the same cookie jar goes to the courier site too, as one real browser would
        browser.app = self.sites['courier']
        other = client(self.sites['courier'])
        other.cookies.update(browser.cookies)
        other.post('/app/sign-in', data={'phone': courier_phone})
        other.post('/app/verify', data={'phone': courier_phone, 'code': self.sender.last(courier_phone)})
        self.assertIsNotNone(other.cookies.get('ke_session_admin'))
        self.assertIsNotNone(other.cookies.get('ke_session_courier'))
        admin_again = client(self.sites['admin'])
        admin_again.cookies.set('ke_session_admin', other.cookies.get('ke_session_admin'))
        self.assertEqual(admin_again.get('/app/admin/operations').status_code, 200)

    def test_a_cookie_from_another_site_is_not_a_sign_in(self):
        b = self.sign_in('customer', self.phone())
        token = b.cookies.get('ke_session_customer')
        for site in ('restaurant', 'courier', 'admin'):
            with self.subTest(site=site):
                other = client(self.sites[site])
                other.cookies.set('ke_session_customer', token)
                other.cookies.set('ke_session', token)
                r = other.get({'restaurant': '/app/restaurant/orders', 'courier': '/app/courier/offers',
                               'admin': '/app/admin/operations'}[site])
                self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))

    def revoked(self):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT COUNT(*) FROM revoked_tokens')).scalar()

    def test_an_account_for_another_site_is_refused_after_the_code_is_checked(self):
        owner = self.staff_phone('520')
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('own-520','restaurant',:p)"), {'p': owner})
        before = self.revoked()
        b = client(self.sites['customer'])
        b.post('/app/sign-in', data={'phone': owner})
        r = b.post('/app/verify', data={'phone': owner, 'code': self.sender.last(owner)})
        self.assertEqual(r.status_code, 403)
        text = re.sub(r'<[^>]+>', ' ', r.text).replace('&#39;', "'")
        self.assertIn('cannot sign in here', text)
        self.assertNotIn('restaurant account', text.lower())  # the account type is not named
        self.assertIsNone(b.cookies.get('ke_session_customer'))
        self.assertNotIn('set-cookie', r.headers)
        self.assertEqual(self.revoked(), before + 1)  # the session the check made was ended at once

    def test_every_account_type_is_refused_on_the_wrong_sites_and_welcome_on_its_own(self):
        roles = {'customer': 'customer', 'restaurant': 'restaurant', 'courier': 'courier', 'admin': 'admin'}
        for n, (role, home) in enumerate(roles.items()):
            phone = self.staff_phone(f'6{n}0')
            with self.engine.begin() as c:
                c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i, :r, :p)"),
                          {'i': f'x-6{n}0', 'r': role, 'p': phone})
            for site in SITES:
                with self.subTest(role=role, site=site):
                    b = client(self.sites[site])
                    b.post('/app/sign-in', data={'phone': phone})
                    codes = [c for p, c in self.sender.sent if p == phone]
                    if not codes:  # a staff site sends nothing to an account it does not serve
                        self.assertNotIn(role, surfaces.sign_in_roles(site))
                        continue
                    r = b.post('/app/verify', data={'phone': phone, 'code': codes[-1]})
                    ok = role in surfaces.sign_in_roles(site)
                    self.assertEqual(r.status_code, 303 if ok else 403)
                    self.sender.sent[:] = [(p, c) for p, c in self.sender.sent if p != phone]

    def test_a_customer_may_sign_in_on_the_courier_site_to_apply(self):
        phone = self.phone()
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i, 'customer', :p)"),
                      {'i': 'cust-apply', 'p': phone})
        b = self.sign_in('courier', phone)
        self.assertEqual((b.last_verify.status_code, b.last_verify.headers['location']), (303, '/app/courier/apply'))
        self.assertEqual(b.get('/app/courier/apply').status_code, 200)
        self.assertEqual(b.get('/app/orders').status_code, 404)  # and nothing else of the customer site

    def codes_for(self, phone):
        return [c for p, c in self.sender.sent if p == phone]

    def test_the_staff_sites_do_not_make_accounts_and_do_not_reveal_who_has_one(self):
        for site in ('restaurant', 'admin'):
            with self.subTest(site=site):
                stranger = self.phone()
                b = client(self.sites[site])
                r = b.post('/app/sign-in', data={'phone': stranger})
                self.assertEqual(r.status_code, 200)  # the same code page as for a real account
                self.assertIn('name="code"', r.text)
                r2 = b.post('/app/verify', data={'phone': stranger, 'code': '000000'})
                self.assertEqual(r2.status_code, 401)
                self.assertIn('Invalid or expired code', r2.text)
                with self.engine.connect() as c:
                    self.assertEqual(c.execute(sa.text('SELECT COUNT(*) FROM users WHERE phone = :p'),
                                               {'p': stranger}).scalar(), 0)

    def test_a_real_code_from_the_customer_site_does_nothing_on_the_admin_site(self):
        # codes belong to a phone number, not to a site: a code asked for on the customer site must not open an
        # account through the admin site, and must still work on the customer site afterwards
        for site in ('admin',):
            with self.subTest(site=site):
                stranger = self.phone()
                customer = client(self.sites['customer'])
                customer.post('/app/sign-in', data={'phone': stranger})
                code = self.codes_for(stranger)[-1]
                staff = client(self.sites[site])
                r = staff.post('/app/verify', data={'phone': stranger, 'code': code})
                self.assertEqual(r.status_code, 401)
                self.assertIn('Invalid or expired code', r.text)
                self.assertNotIn('set-cookie', r.headers)
                with self.engine.connect() as c:
                    self.assertEqual(c.execute(sa.text('SELECT COUNT(*) FROM users WHERE phone = :p'),
                                               {'p': stranger}).scalar(), 0)
                again = customer.post('/app/verify', data={'phone': stranger, 'code': code})
                self.assertEqual(again.status_code, 303)  # the code was not used up by the refused attempt

    def test_the_staff_sites_send_no_text_to_a_stranger_or_the_wrong_kind_of_account(self):
        stranger, owner, cust = self.phone(), self.staff_phone('530'), self.phone()
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('own-530','restaurant',:p),"
                              "('cu-530','customer',:q)"), {'p': owner, 'q': cust})
        restaurant, admin = client(self.sites['restaurant']), client(self.sites['admin'])
        admin.post('/app/sign-in', data={'phone': stranger})
        self.assertEqual(self.codes_for(stranger), [])
        admin.post('/app/sign-in', data={'phone': cust})
        self.assertEqual(self.codes_for(cust), [])
        admin.post('/app/sign-in', data={'phone': owner})  # a restaurant owner is not an admin
        self.assertEqual(self.codes_for(owner), [])
        restaurant.post('/app/sign-in', data={'phone': owner})
        self.assertEqual(len(self.codes_for(owner)), 1)

    def test_the_customer_courier_and_restaurant_sites_do_make_customer_accounts(self):
        for site in ('customer', 'courier', 'restaurant'):
            with self.subTest(site=site):
                phone = self.phone()
                b = self.sign_in(site, phone)
                self.assertEqual(b.last_verify.status_code, 303)
                with self.engine.connect() as c:
                    self.assertEqual(c.execute(sa.text('SELECT role FROM users WHERE phone = :p'),
                                               {'p': phone}).scalar(), 'customer')

    # --- signing out ------------------------------------------------------------------------------------------
    def test_signing_out_ends_the_session_and_clears_only_this_sites_cookie(self):
        b = self.sign_in('admin', self.staff_phone('540'), 'admin')
        token = b.cookies.get('ke_session_admin')
        r = b.post('/app/sign-out')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))
        self.assertIn('ke_session_admin=""', r.headers['set-cookie'].replace("'", '"'))
        again = client(self.sites['admin'])
        again.cookies.set('ke_session_admin', token)
        self.assertEqual(again.get('/app/admin/operations').status_code, 303)  # the session itself is over

    def test_sign_out_everywhere_works_on_a_site(self):
        phone = self.staff_phone('541')
        a = self.sign_in('admin', phone, 'admin')
        token = a.cookies.get('ke_session_admin')
        a.post('/app/sign-out-everywhere')
        again = client(self.sites['admin'])
        again.cookies.set('ke_session_admin', token)
        self.assertEqual(again.get('/app/admin/operations').status_code, 303)

    # --- the customer site really works ---------------------------------------------------------------------
    def test_a_customer_can_still_order_on_the_customer_site(self):
        b = self.sign_in('customer', self.phone(), located=True)
        self.assertEqual(b.get('/app/').status_code, 200)
        self.assertEqual(b.get('/app/more').status_code, 200)
        self.assertEqual(b.get('/app/restaurants/r1').status_code, 200)
        self.assertEqual(b.get('/app/cart').status_code, 200)
        self.assertEqual(b.get('/app/orders').status_code, 200)

    def test_the_privacy_page_names_the_cookie_this_site_uses(self):
        for site in SITES:
            with self.subTest(site=site):
                self.assertIn(f'ke_session_{site}', client(self.sites[site]).get('/app/privacy').text)
        self.assertIn('ke_session', client(self.app).get('/app/privacy').text)

    def test_the_docs_pages_only_exist_when_switched_on_and_not_on_a_site_unless_asked(self):
        for site in SITES:
            self.assertEqual(client(self.sites[site]).get('/docs').status_code, 404)


if __name__ == '__main__':
    unittest.main()
