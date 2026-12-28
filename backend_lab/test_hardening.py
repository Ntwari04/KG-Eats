"""Fixes from the December 2026 security and QA pass.

Each test here pins one finding of that report: security headers, the staff sites' sign-in API, the restaurant's view
of the drop-off point, sign-in lock-outs and limits per network address, the request-size limit without a
Content-Length, the dish price ceiling, junk ids, the branded 404 page, the step-up claims and the courier's view of
a finished delivery. Pure checks always run; the rest need Postgres like the page tests.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import client_ip, menu  # noqa: E402
from app.auth import PhoneLocked, RateLimited  # noqa: E402
from test_web import CITY, NOW, PageHarness, READY, SKIP, client  # noqa: E402
import dataclasses  # noqa: E402

try:
    import sqlalchemy as sa
    from app.api import create_app
    from app.auth import AuthService
except ImportError:
    sa = None

TEMPLATES = ROOT / 'app' / 'web' / 'templates'


class PureTests(unittest.TestCase):
    def test_no_template_has_an_inline_script_so_the_policy_can_forbid_them(self):
        for path in sorted(TEMPLATES.glob('*.html')):
            for tag in re.findall(r'<script\b[^>]*>', path.read_text(encoding='utf-8')):
                self.assertIn(' src=', tag, f'{path.name}: inline scripts are refused by the Content-Security-Policy')

    def test_no_template_uses_inline_event_handlers(self):
        for path in sorted(TEMPLATES.glob('*.html')):
            self.assertNotRegex(path.read_text(encoding='utf-8'), r'\son[a-z]+=|javascript:', path.name)

    def test_a_dish_price_has_a_ceiling_from_config(self):
        cfg = menu.load_menu_config()
        self.assertEqual(cfg.max_price_rwf, 1_000_000)
        self.assertEqual(menu.check_price(1_000_000, cfg), 1_000_000)
        for too_much in (1_000_100, 200_000_000, 3_000_000_000):
            with self.assertRaisesRegex(ValueError, 'at most 1,000,000 RWF'):
                menu.check_price(too_much, cfg)

    def test_the_ceiling_must_sit_above_the_floor(self):
        with self.assertRaises(ValueError):
            menu.MenuConfig(price_step_rwf=100, min_price_rwf=500, max_price_rwf=400)


@unittest.skipUnless(READY, SKIP)
class HardeningTests(PageHarness, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # the shipped limits on top of the harness's: per number from all addresses, per address for all numbers
        cls.cfg = dataclasses.replace(cls.cfg, max_code_requests_per_number_per_hour=10,
                                      max_code_requests_per_address_per_hour=10)
        cls.auth = AuthService(cls.cfg, b's' * 32, cls.sender)
        cls.app = create_app(cls.engine, cls.auth, lambda: NOW, provider=cls.provider, simulated_payments=True,
                             wallet_cfg=cls.wallet_on)
        cls.sites = {s: create_app(cls.engine, cls.auth, lambda: NOW, provider=cls.provider, simulated_payments=True,
                                   wallet_cfg=cls.wallet_on, surface=s, courier_site_url='https://couriers.example')
                     for s in ('customer', 'restaurant', 'admin')}
        cls.bare_customer = create_app(cls.engine, cls.auth, lambda: NOW, surface='customer')
        cls.app.state.handover_codes = False  # test_handover.py covers the codes

    def owner(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300002'))
        return b

    def sent_to(self, phone):
        return [c for p, c in self.sender.sent if p == phone]

    # --- headers --------------------------------------------------------------------------------------------
    def test_every_page_says_how_it_may_be_framed_sniffed_and_scripted(self):
        for path in ('/app/sign-in', '/app/welcome', '/app/static/style.css', '/health'):
            with self.subTest(path=path):
                h = client(self.app).get(path).headers
                csp = h['content-security-policy']
                self.assertIn("frame-ancestors 'none'", csp)
                self.assertRegex(csp, r"script-src 'self'(;|$)")
                self.assertIn("object-src 'none'", csp)
                self.assertIn("base-uri 'none'", csp)
                self.assertIn("form-action 'self'", csp)
                self.assertEqual(h['x-frame-options'], 'DENY')
                self.assertEqual(h['x-content-type-options'], 'nosniff')
                self.assertEqual(h['referrer-policy'], 'strict-origin-when-cross-origin')
                self.assertIn('camera=()', h['permissions-policy'])

    def test_the_map_tiles_and_address_search_are_allowed_by_the_policy(self):
        csp = client(self.app).get('/app/sign-in').headers['content-security-policy']
        for origin in ('https://tile.openstreetmap.org', 'https://server.arcgisonline.com',
                       'https://nominatim.openstreetmap.org'):
            self.assertIn(origin, csp)

    def test_signed_in_pages_are_never_cached_but_the_app_files_are(self):
        b = self.browser()
        self.assertEqual(b.get('/app/orders').headers['cache-control'], 'no-store')
        admin = client(self.app)
        admin.cookies.set('ke_session', self.known_token('+250788300001'))
        self.assertEqual(admin.get('/app/admin/operations').headers['cache-control'], 'no-store')
        files = client(self.app)  # the app's own files keep their own rules: re-checked, or kept for 30 days (fonts)
        self.assertEqual(files.get('/app/static/style.css').headers['cache-control'], 'no-cache')
        self.assertIn('max-age', files.get('/app/static/fonts/plus-jakarta-sans-latin.woff2').headers['cache-control'])

    def test_https_requests_get_strict_transport_security_and_plain_http_does_not(self):
        secure = client(self.app)
        secure.base_url = 'https://testserver'
        self.assertIn('max-age=', secure.get('https://testserver/app/sign-in').headers['strict-transport-security'])
        self.assertNotIn('strict-transport-security', client(self.app).get('/app/sign-in').headers)

    # --- the staff sites' sign-in API -------------------------------------------------------------------------
    def test_the_admin_sites_api_sends_no_code_to_a_stranger_and_makes_no_account(self):
        # the restaurant site does make accounts now: that is how a new restaurant applies (test_onboarding_payouts)
        for site, phone in (('admin', '+250788710001'),):
            with self.subTest(site=site):
                api = client(self.sites[site])
                r = api.post('/auth/request-code', json={'phone': phone})
                self.assertEqual(r.status_code, 202)  # the same answer as for a real account
                self.assertEqual(self.sent_to(phone), [])
                r = api.post('/auth/verify', json={'phone': phone, 'code': '123456'})
                self.assertEqual(r.status_code, 401)
                with self.engine.connect() as c:
                    self.assertIsNone(c.execute(sa.text('SELECT id FROM users WHERE phone = :p'), {'p': phone}).first())

    def test_the_staff_sites_api_still_signs_in_its_own_people(self):
        api = client(self.sites['admin'])
        self.assertEqual(api.post('/auth/request-code', json={'phone': '+250788300001'}).status_code, 202)
        code = self.sent_to('+250788300001')[-1]
        r = api.post('/auth/verify', json={'phone': '+250788300001', 'code': code})
        self.assertEqual((r.status_code, r.json()['role']), (200, 'admin'))

    def test_a_customer_cannot_sign_in_through_the_admin_sites_api(self):
        customer = self.browser(located=False)
        api = client(self.sites['admin'])
        before = len(self.sent_to(customer.phone))
        api.post('/auth/request-code', json={'phone': customer.phone})
        self.assertEqual(len(self.sent_to(customer.phone)), before)
        self.assertEqual(api.post('/auth/verify', json={'phone': customer.phone, 'code': '123456'}).status_code, 401)

    # --- sign-in limits per network address ------------------------------------------------------------------
    def request(self, phone, ip):
        token = client_ip.current.set(ip)
        try:
            with self.engine.begin() as c:
                self.auth.request_code(c, phone, NOW)
        finally:
            client_ip.current.reset(token)

    def verify(self, phone, code, ip):
        token = client_ip.current.set(ip)
        try:
            with self.engine.begin() as c:
                return self.auth.verify_code(c, phone, code, NOW)
        finally:
            client_ip.current.reset(token)

    def test_wrong_codes_lock_the_number_only_for_the_address_that_guessed(self):
        phone, attacker, owner = '+250788720001', '198.51.100.21', '203.0.113.21'
        self.request(phone, attacker)
        right = self.sent_to(phone)[-1]
        wrong = '000000' if right != '000000' else '111111'
        for _ in range(self.cfg.max_attempts):
            self.assertFalse(self.verify(phone, wrong, attacker).ok)
        self.assertEqual(self.verify(phone, right, attacker).reason, 'locked')
        with self.assertRaises(PhoneLocked):
            self.request(phone, attacker)
        self.request(phone, owner)  # the real person, elsewhere, still gets a code and gets in
        self.assertTrue(self.verify(phone, self.sent_to(phone)[-1], owner).ok)

    def test_a_burned_code_cannot_be_used_from_another_address_either(self):
        phone = '+250788720002'
        self.request(phone, '198.51.100.22')
        right = self.sent_to(phone)[-1]
        wrong = '000000' if right != '000000' else '111111'
        for _ in range(self.cfg.max_attempts):
            self.verify(phone, wrong, '198.51.100.22')
        result = self.verify(phone, right, '203.0.113.22')
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, 'invalid')  # ask for a new code, which works (above)

    def test_one_address_can_ask_codes_for_only_so_many_numbers_an_hour(self):
        ip = '198.51.100.23'
        cap = self.cfg.max_code_requests_per_address_per_hour
        for n in range(cap):
            self.request(f'+25078873{n:04d}', ip)
        with self.assertRaises(RateLimited):
            self.request('+250788739999', ip)
        self.request('+250788739999', '203.0.113.23')  # a different address is not held back

    def test_one_address_cannot_use_up_a_numbers_codes_for_everyone(self):
        phone = '+250788740001'
        for _ in range(self.cfg.max_code_requests_per_hour):
            self.request(phone, '198.51.100.24')
        with self.assertRaises(RateLimited):
            self.request(phone, '198.51.100.24')
        self.request(phone, '203.0.113.24')  # the real person still gets a code

    def test_a_number_still_has_a_ceiling_across_all_addresses(self):
        phone = '+250788750001'
        for n in range(self.cfg.max_code_requests_per_number_per_hour):
            self.request(phone, f'198.51.100.{100 + n}')
        with self.assertRaises(RateLimited):
            self.request(phone, '203.0.113.25')

    # --- request size --------------------------------------------------------------------------------------
    def test_a_chunked_upload_with_no_length_is_cut_off_at_the_limit(self):
        token = self.api_token(self.phone())
        limit = self.app.state.body_limit

        def body():
            chunk = b'x' * 65536
            for _ in range(limit // len(chunk) + 4):
                yield chunk

        r = client(self.app).post('/courier/documents/id', content=body(), headers={
            'Authorization': f'Bearer {token}', 'Content-Type': 'multipart/form-data; boundary=zz'})
        self.assertEqual(r.status_code, 413, r.text[:200])

    def test_a_chunked_page_upload_gets_the_branded_page(self):
        b = self.browser()

        def body():
            for _ in range(3 * self.app.state.body_limit // 65536 + 4):  # this form carries three photos
                yield b'x' * 65536

        r = b.post('/app/courier/apply', content=body(), headers={'Content-Type': 'multipart/form-data; boundary=zz'})
        self.assertEqual(r.status_code, 413)
        self.assertIn('text/html', r.headers['content-type'])

    # --- dish prices -----------------------------------------------------------------------------------------
    def test_a_huge_dish_price_is_a_form_error_not_a_crash(self):
        b = self.owner()
        for price in ('2000000', '200000000', '3000000000', '999999999999'):
            with self.subTest(price=price):
                r = b.post('/app/restaurant/menu/m3', data={'price': price})
                self.assertEqual(r.status_code, 400)
                self.assertIn('at most 1,000,000 RWF', r.text)
        self.assertEqual(self.one("SELECT price_rwf FROM menu_items WHERE id = 'm3'")[0], 6500)

    def test_the_api_refuses_a_huge_price_the_same_way(self):
        r = self.api(self.known_token('+250788300002'), 'PATCH', '/restaurant/menu/m3', json={'price_rwf': 3_000_000_000})
        self.assertEqual(r.status_code, 400)

    # --- junk in ids, unknown pages ---------------------------------------------------------------------------
    def test_a_nul_byte_in_an_address_is_a_plain_not_found(self):
        b = self.browser()
        for path in ('/app/orders/%00', '/app/orders/x%00y/track', '/app/restaurants/%00', '/app/orders?view=%00'):
            with self.subTest(path=path):
                r = b.get(path)
                self.assertIn(r.status_code, (400, 404))
                self.assertIn('text/html', r.headers['content-type'])
        r = self.api(self.api_token(b.phone), 'GET', '/orders/%00')
        self.assertIn(r.status_code, (400, 404))

    def test_a_huge_cursor_on_the_sign_in_trail_is_refused_not_a_crash(self):
        admin = client(self.app)
        admin.cookies.set('ke_session', self.known_token('+250788300001'))
        self.assertEqual(admin.get('/app/admin/sign-ins?before_id=99999999999999999999').status_code, 400)
        r = self.api(self.known_token('+250788300001'), 'GET', '/admin/auth-events?before_id=99999999999999999999')
        self.assertEqual(r.status_code, 400)

    def test_an_unknown_page_under_app_is_the_branded_not_found_page(self):
        for app in (self.app, self.sites['customer'], self.sites['admin']):
            r = client(app).get('/app/no-such-page')
            self.assertEqual(r.status_code, 404)
            self.assertIn('text/html', r.headers['content-type'])
            self.assertIn('Kigali Eats', r.text)
        r = client(self.app).get('/no-such-route')
        self.assertEqual((r.status_code, r.headers['content-type']), (404, 'application/json'))

    # --- the courier card on the customer site ---------------------------------------------------------------
    def test_the_customer_sites_courier_card_opens_the_courier_site(self):
        b = client(self.sites['customer'])
        phone = self.phone()
        b.post('/app/sign-in', data={'phone': phone})
        b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        html = b.get('/app/more').text
        self.assertIn('href="https://couriers.example/app/sign-in"', html)
        self.assertNotIn('href="/app/courier/apply"', html)

    def test_without_a_courier_site_address_the_card_is_left_out(self):
        b = client(self.bare_customer)
        phone = self.phone()
        b.post('/app/sign-in', data={'phone': phone})
        b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        html = b.get('/app/more').text
        self.assertNotIn('/app/courier/apply', html)
        self.assertNotIn('Deliver with Kigali Eats', html)

    def test_the_all_in_one_app_keeps_its_own_courier_link(self):
        self.assertIn('href="/app/courier/apply"', self.browser().get('/app/more').text)

    def test_a_courier_site_address_must_be_a_web_address(self):
        for bad in ('couriers.example', 'javascript:alert(1)', 'ftp://x'):
            with self.assertRaises(ValueError):
                create_app(self.engine, self.auth, lambda: NOW, surface='customer', courier_site_url=bad)

    # --- step-up claims are for one purpose ------------------------------------------------------------------
    def test_a_profile_confirmation_does_not_open_the_wallet_pin_and_the_reverse(self):
        b = self.browser()
        b.post('/app/more/personal/verify/send')
        r = b.post('/app/more/personal/verify', data={'code': self.sender.last(b.phone)})
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(b.get('/app/more/personal/edit').status_code, 200)
        self.assertEqual(b.get('/app/more/wallet/pin').status_code, 303)  # still asks for a wallet code

        w = self.browser()
        w.post('/app/more/wallet/verify/send')
        r = w.post('/app/more/wallet/verify', data={'code': self.sender.last(w.phone), 'next': 'pin'})
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(w.get('/app/more/wallet/pin').status_code, 200)
        self.assertEqual(w.get('/app/more/personal/edit').status_code, 303)

    # --- one delivery, followed by the restaurant and the courier --------------------------------------------
    def test_the_restaurant_never_sees_the_drop_off_and_the_courier_loses_it_after_delivery(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        owner = self.known_token('+250788300002')
        for step in ('accept', 'preparing', 'ready'):
            self.assertEqual(self.api(owner, 'POST', f'/restaurant/orders/{oid}/{step}').status_code, 200)
        courier = self.courier_token()
        self.assertEqual(self.api(courier, 'POST', f'/courier/offers/{oid}/accept').status_code, 200)

        feed = self.owner().get(f'/app/restaurant/orders/{oid}/courier-position').json()
        self.assertEqual([p['kind'] for p in feed['pins']], ['shop'])
        self.assertNotIn('dropoff', str(feed).lower())

        self.assertIsNotNone(self.api(courier, 'GET', f'/orders/{oid}').json()['address'])
        self.assertEqual(self.api(courier, 'POST', f'/courier/orders/{oid}/picked-up').status_code, 200)
        self.assertEqual(self.api(courier, 'POST', f'/courier/orders/{oid}/delivered').status_code, 200)
        after = self.api(courier, 'GET', f'/orders/{oid}').json()
        self.assertEqual(after['status'], 'delivered')
        self.assertIsNone(after['address'])
        self.assertEqual(after['courier_pay_rwf'] >= 0, True)  # the pay record stays

    # --- found in the end-to-end pass (18 Dec 2026) -----------------------------------------------------------
    def courier_browser(self, token):
        c = client(self.app)
        c.cookies.set('ke_session', token)
        return c

    def ready_order_with_courier(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        owner = self.known_token('+250788300002')
        for step in ('accept', 'preparing', 'ready'):
            self.assertEqual(self.api(owner, 'POST', f'/restaurant/orders/{oid}/{step}').status_code, 200)
        courier = self.courier_token()
        self.assertEqual(self.api(courier, 'POST', f'/courier/offers/{oid}/accept').status_code, 200)
        return oid, courier

    def test_the_courier_sees_what_to_collect_and_can_navigate_to_the_restaurant(self):
        oid, courier = self.ready_order_with_courier()
        html = self.courier_browser(courier).get(f'/app/courier/orders/{oid}').text
        self.assertRegex(html, r'(?s)<ul class="collect-list"[^>]*>.*?Isombe.*?</ul>')  # what to check against the bag
        self.assertNotRegex(html, r'(?s)<ul class="collect-list".*?RWF.*?</ul>')  # the courier needs names, not prices
        lat, lng = round(CITY[0], 5), round(CITY[1], 5)
        # a geo: link opens the courier's own map app (Google Maps, Waze, ...), and this app names no map company
        self.assertIn(f'<a class="btn btn-secondary btn-pill nav-go" href="geo:{lat},{lng}?q={lat},{lng}">', html)
        self.assertIn('Navigate to the restaurant', html)
        self.assertNotIn('Navigate to the customer', html)

    def test_after_pick_up_the_courier_can_navigate_to_the_customers_pin_and_loses_it_after_delivery(self):
        oid, courier = self.ready_order_with_courier()
        self.assertEqual(self.api(courier, 'POST', f'/courier/orders/{oid}/picked-up').status_code, 200)
        drop = self.one('SELECT dropoff_lat, dropoff_lng FROM orders WHERE id = :i', i=oid)
        html = self.courier_browser(courier).get(f'/app/courier/orders/{oid}').text
        self.assertIn('Navigate to the customer', html)
        self.assertIn(f'href="geo:{round(drop[0], 5)},{round(drop[1], 5)}?q=', html)
        self.assertEqual(self.api(courier, 'POST', f'/courier/orders/{oid}/delivered').status_code, 200)
        after = self.api(courier, 'GET', f'/orders/{oid}').json()
        for key in ('dropoff', 'pickup', 'items'):
            self.assertIsNone(after.get(key), key)  # gone with the address once the delivery is done
        html = self.courier_browser(courier).get(f'/app/courier/orders/{oid}').text
        self.assertNotIn('geo:', html)

    def test_on_a_computer_the_navigate_button_opens_a_web_map(self):
        # Windows and Linux computers have nothing to open a geo: link with, so the button did nothing there
        oid, courier = self.ready_order_with_courier()
        lat, lng = round(CITY[0], 5), round(CITY[1], 5)
        for agent in ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36',
                      'Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0',
                      'Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 Chrome/131.0 Safari/537.36'):
            with self.subTest(agent=agent[:30]):
                html = self.courier_browser(courier).get(f'/app/courier/orders/{oid}', headers={'User-Agent': agent}).text
                self.assertIn(f'href="https://www.openstreetmap.org/directions?to={lat}%2C{lng}"', html)
                self.assertNotIn('geo:', html)

    def test_on_an_iphone_the_navigate_button_opens_apple_maps(self):
        # Safari on iOS does nothing with a geo: link, so Apple devices get an Apple Maps directions link instead
        oid, courier = self.ready_order_with_courier()
        lat, lng = round(CITY[0], 5), round(CITY[1], 5)
        for agent in ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 Version/18.1 Mobile Safari/604.1',
                      'Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15',
                      'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/17.0 Safari/605.1.15'):
            with self.subTest(agent=agent[:30]):
                b = self.courier_browser(courier)
                html = b.get(f'/app/courier/orders/{oid}', headers={'User-Agent': agent}).text
                self.assertIn(f'href="https://maps.apple.com/?daddr={lat},{lng}&amp;dirflg=d"', html)
                self.assertNotIn('geo:', html)
        android = 'Mozilla/5.0 (Linux; Android 14; SM-A146B) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36'
        html = self.courier_browser(courier).get(f'/app/courier/orders/{oid}', headers={'User-Agent': android}).text
        self.assertIn(f'href="geo:{lat},{lng}?q={lat},{lng}"', html)
        self.assertNotIn('maps.apple.com', html)

    def test_the_sign_in_and_welcome_pages_promise_nothing_that_is_not_there(self):
        for b, path in ((client(self.app), '/app/sign-in'), (client(self.app), '/app/welcome'),
                        (client(self.sites['customer']), '/app/sign-in')):
            with self.subTest(path=path):
                html = b.get(path).text
                self.assertNotIn('coming soon', html.lower())
        # these sites were given no restaurant site address, so there is no "Add your restaurant" link to promise
        self.assertNotIn('Add your restaurant', client(self.sites['customer']).get('/app/sign-in').text)
        self.assertIn('href="/app/restaurant/apply"', client(self.app).get('/app/sign-in').text)
        self.assertIn('href="/app/courier/apply"', client(self.app).get('/app/welcome').text)
        self.assertIn('href="https://couriers.example/app/sign-in"', client(self.sites['customer']).get('/app/sign-in').text)
        self.assertNotIn('Deliver with us', client(self.bare_customer).get('/app/sign-in').text)  # no door, no sign

    def test_checkout_offers_only_ways_to_pay_that_work(self):
        b = self.browser()
        self.add(b, 'm1')
        cart = b.get('/app/cart').text
        self.assertNotIn('Promo code', cart)
        html = b.get('/app/checkout').text
        self.assertNotIn('Coming later', html)
        self.assertNotIn('pay-add', html)
        self.assertNotIn('pay-option off', html)

    def test_the_payment_screen_does_not_count_one_step(self):
        b = self.browser()
        html = b.get(f'/app/orders/{self.placed_order_id(b)}/pay').text
        self.assertNotIn('Step 1 of 1', html)

    def test_every_phone_page_has_one_main_landmark_and_the_tab_icon_exists(self):
        b = self.browser()
        for path in ('/app/', '/app/cart', '/app/more', '/app/welcome'):
            with self.subTest(path=path):
                html = (b if path != '/app/welcome' else client(self.app)).get(path).text
                self.assertEqual(len(re.findall(r'<main\b', html)), 1)
                self.assertIn('<link rel="icon" href="/app/static/icon.svg" type="image/svg+xml">', html)
        r = client(self.app).get('/app/static/icon.svg')
        self.assertEqual(r.status_code, 200)
        self.assertIn('image/svg+xml', r.headers['content-type'])

    def test_a_dish_without_its_own_photo_gets_a_lettered_tile_not_another_dishs_photo(self):
        b = self.browser()
        html = b.get('/app/restaurants/r1/dishes/m1').text  # Isombe: no photo of it exists
        self.assertNotIn('class="food-photo"', html)
        self.assertIn('<span class="food-hero" aria-hidden="true">I</span>', html)
        self.assertRegex(b.get('/app/restaurants/r1').text, r'<span class="dish-art" aria-hidden="true">I</span>')

    def test_an_admin_signs_in_to_the_overview(self):
        b = client(self.app)
        phone = '+250788300001'
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/admin/operations'))


if __name__ == '__main__':
    unittest.main()
