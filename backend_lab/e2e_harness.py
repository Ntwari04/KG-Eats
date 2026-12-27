"""Black-box end-to-end harness: the real four sites, started the way a person starts them, driven over real HTTP.

One throwaway Postgres database is built from the migrations, then `run_sites.py` starts the customer, restaurant,
courier and admin sites on four free ports with the demo data and an admin on 0788000001. The tests sign in through
the sign-in page with the code the site prints, click through pages with a cookie jar per person, and check what
comes back: status codes, redirects, page text and headers. They never import the app and never touch any database
but the throwaway one.

One copy of the sites is shared by every end-to-end test module in a run (it takes about half a minute to start) and
is stopped when the run ends. Needs KE_TEST_DATABASE_URL, httpx, and the project's own requirements.

Limits that would only get in the way of a test run (the per-address ceiling of code requests, which every test
shares because they all come from 127.0.0.1) are raised in a private copy of config/auth.json. The limit per phone
number and the lockout after wrong codes are left as shipped, and each test uses its own fresh phone numbers so one
test's lockout cannot reach another.
"""
import atexit
import html as html_lib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import html
import struct
import tempfile
import time
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pg_testdb  # noqa: E402

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None

AVAILABLE = pg_testdb.AVAILABLE and httpx is not None
SKIP_REASON = 'needs KE_TEST_DATABASE_URL, httpx and the project requirements'
SITES = ('customer', 'restaurant', 'courier', 'admin')

# The demo data the sites are started with (config/demo.json), plus the admin number given to --admin.
ADMIN = '0788000001'
CUSTOMER = '0788000002'
COURIER = '0788000003'
OWNER_IMIZI = '0788000004'   # owns Imizi Kitchen (demo-r1), area Remera
OWNER_KIMIRONKO = '0788000005'  # owns Kimironko Grill (demo-r2), area Kimironko
KIMIRONKO = 'demo-r2'
IMIZI = 'demo-r1'
KIM_CHICKEN = 'demo-r2-m1'   # Chicken and chips, 6,500 RWF
KIM_BURGER = 'demo-r2-m2'    # Beef burger, 7,000 RWF
IMIZI_ISOMBE = 'demo-r1-m1'  # Isombe with rice, 4,500 RWF
READY_SECONDS = 150

_instance = None


def _free_block(count=4, tries=200):
    """Four free ports in a row, below the range Windows and Linux hand out as the sending end of connections
    (49152 and up). Inside that range a poll of a port nobody listens on can connect to itself, which looks like a
    site that is up."""
    for _ in range(tries):
        base = 20000 + secrets.randbelow(25000)
        ok = True
        for port in range(base, base + count):
            with socket.socket() as s:
                try:
                    s.bind(('127.0.0.1', port))
                except OSError:
                    ok = False
                    break
        if ok:
            return base
    raise RuntimeError('no free block of four ports')


def png_bytes(width=2, height=2):
    """A small, real PNG image: what a phone camera photo looks like to the upload check."""
    def chunk(kind, data):
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)
    raw = b''.join(b'\x00' + b'\xc8\x32\x32' * width for _ in range(height))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def to_international(phone):
    return '+250' + phone[1:] if phone.startswith('0') else phone


def visible_text(page):
    """The words on a page, with tags, scripts and styles removed and white space squeezed."""
    page = re.sub(r'(?is)<(script|style)\b.*?</\1>', ' ', page)
    page = re.sub(r'<[^>]+>', ' ', page)
    return re.sub(r'\s+', ' ', html_lib.unescape(page)).strip()


def alert_text(page):
    """The text of the first role="alert" box (the red error message), or ''."""
    m = re.search(r'role="alert"[^>]*>(.*?)</', page, re.S)
    return visible_text(m.group(1)) if m else ''


class Browser:
    """One person's browser on one site: its own cookie jar, and every POST sent with the Origin the site expects."""

    def __init__(self, sites, site, phone=None):
        self.sites, self.site, self.phone = sites, site, phone
        self.base = sites.url(site)
        self.http = httpx.Client(base_url=self.base, follow_redirects=False, timeout=45)

    def close(self):
        self.http.close()

    def get(self, path, **kw):
        return self.http.get(path, **kw)

    def post(self, path, data=None, files=None, origin=True, **kw):
        headers = dict(kw.pop('headers', {}) or {})
        if origin is True:
            headers.setdefault('Origin', self.base)
        elif origin:
            headers['Origin'] = origin
        return self.http.post(path, data=data, files=files, headers=headers, **kw)

    def text(self, path):
        return visible_text(self.get(path).text)

    @property
    def cookies(self):
        return self.http.cookies

    def signed_in(self):
        """True when the site's own sign-in cookie still opens a page that needs one."""
        probe = {'customer': '/app/orders', 'restaurant': '/app/restaurant/orders', 'courier': '/app/courier/offers',
                 'admin': '/app/admin/operations'}[self.site]
        return self.get(probe).status_code == 200


class Sites:
    def __init__(self, strict=False):
        """`strict` keeps config/auth.json's real sign-in code limits (5 an hour per number and so on); the shared copy raises
        them, because the tests sign the same numbers in again and again."""
        self.strict = strict
        self.proc = None
        self.log_path = None
        self.drop = None
        self.base_port = None
        self.counter = secrets.randbelow(40000) + 100
        self.tmp = tempfile.TemporaryDirectory(prefix='ke_e2e_')
        self._staff = {}
        self.promo_n = 0

    # --- starting and stopping ------------------------------------------------------------------
    def start(self):
        self.url_db, self.drop = pg_testdb.create_migrated_database()
        auth = json.loads((ROOT / 'config' / 'auth.json').read_text(encoding='utf-8'))
        if not self.strict:
            auth['max_code_requests_per_hour'] = 100_000  # per number and address; the tests sign the same numbers in again and again
            auth['max_code_requests_per_address_per_hour'] = 100_000
            auth['max_code_requests_per_number_per_hour'] = 100_000
        auth_path = Path(self.tmp.name) / 'auth.json'
        auth_path.write_text(json.dumps(auth), encoding='utf-8')
        self.log_path = Path(self.tmp.name) / 'sites.log'
        self.base_port = _free_block()
        env = {k: v for k, v in os.environ.items() if not k.startswith('KE_')}
        env.update({'KE_DATABASE_URL': self.url_db, 'KE_AUTH_SECRET': secrets.token_hex(32),
                    'KE_AUTH_CONFIG': str(auth_path), 'PYTHONUNBUFFERED': '1', 'PYTHONIOENCODING': 'utf-8'})
        cmd = [sys.executable, str(ROOT / 'run_sites.py'), '--admin', ADMIN, '--load-demo', '--simulated-payments',
               '--base-port', str(self.base_port)]
        kwargs = {}
        if sys.platform == 'win32':
            kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs['start_new_session'] = True
        log = open(self.log_path, 'wb')
        self.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT, **kwargs)
        atexit.register(self.stop)
        deadline = time.time() + READY_SECONDS
        pending = set(SITES)
        while pending and time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError('the sites stopped while starting:\n' + self.log_text()[-3000:])
            for site in list(pending):
                try:
                    if httpx.get(self.url(site) + '/health', timeout=2).status_code == 200:
                        pending.discard(site)
                except httpx.HTTPError:
                    pass
            time.sleep(0.5)
        if pending:
            raise RuntimeError(f'these sites did not start in {READY_SECONDS} s: {sorted(pending)}\n' + self.log_text()[-3000:])

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            if sys.platform == 'win32':
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True)
            else:
                import signal
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                pass
        drop, self.drop = self.drop, None
        if drop:
            try:
                drop()
            except Exception:  # pragma: no cover - the database is throwaway
                pass
        try:
            self.tmp.cleanup()
        except Exception:  # pragma: no cover
            pass

    # --- helpers ---------------------------------------------------------------------------------
    def url(self, site):
        return f'http://127.0.0.1:{self.base_port + SITES.index(site)}'

    def log_text(self):
        return Path(self.log_path).read_text(encoding='utf-8', errors='replace') if self.log_path else ''

    def codes(self, phone):
        pattern = r'Sign-in code for ' + re.escape(to_international(phone)) + r': (\d+)'
        return re.findall(pattern, self.log_text())

    def wait_for_new_code(self, phone, before, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            got = self.codes(phone)
            if len(got) > before:
                return got[-1]
            time.sleep(0.2)
        raise AssertionError(f'no sign-in code was printed for {phone}')

    def new_phone(self):
        """A fresh, valid Rwandan mobile number that nothing else in this run has used."""
        self.counter += 1
        return f'07889{self.counter % 100000:05d}'

    def browser(self, site, phone=None):
        return Browser(self, site, phone)

    def sign_in(self, site, phone=None, expect_status=303):
        """Sign a person in through the real sign-in page. A new number makes a new customer account."""
        phone = phone or self.new_phone()
        b = self.browser(site, phone)
        before = len(self.codes(phone))
        r = b.post('/app/sign-in', data={'phone': phone})
        assert r.status_code == 200, f'sign-in page answered {r.status_code}: {visible_text(r.text)[:200]}'
        code = self.wait_for_new_code(phone, before)
        r = b.post('/app/verify', data={'phone': phone, 'code': code})
        assert r.status_code == expect_status, f'verify answered {r.status_code}: {visible_text(r.text)[:200]}'
        return b

    def staff(self, site, phone):
        """A shared, signed-in browser for one of the demo staff accounts. A number may ask for only five codes an
        hour from one address, so these are signed in once and reused; a test that signs out must not use one."""
        key = (site, phone)
        b = self._staff.get(key)
        if b is None or not b.signed_in():
            b = self.sign_in(site, phone)
            self._staff[key] = b
        return b

    def new_promo_code(self):
        self.promo_n += 1
        return f'E2E{secrets.token_hex(3).upper()}{self.promo_n}'

    def customer_at(self, lat=-1.949512, lng=30.126534, phone=None):
        """A signed-in customer whose delivery point is in Kimironko, next to Kimironko Grill."""
        b = self.sign_in('customer', phone)
        r = b.post('/app/location', data={'lat': str(lat), 'lng': str(lng)})
        assert r.status_code == 303, f'location answered {r.status_code}: {visible_text(r.text)[:200]}'
        return b


def shared():
    """The one copy of the sites shared by every end-to-end test module in this run."""
    global _instance
    if _instance is None:
        instance = Sites()
        try:
            instance.start()
        except Exception:
            instance.stop()
            raise
        _instance = instance
    return _instance


_strict_instance = None


def strict():
    """A second copy of the sites that keeps the real sign-in code limits. Started the first time a test asks for it."""
    global _strict_instance
    if _strict_instance is None:
        instance = Sites(strict=True)
        try:
            instance.start()
        except Exception:
            instance.stop()
            raise
        _strict_instance = instance
    return _strict_instance


class E2ETestCase(unittest.TestCase):
    """Base class: skips cleanly without a database, gives every test `self.sites` and a place to close browsers."""

    @classmethod
    def setUpClass(cls):
        if not AVAILABLE:
            raise unittest.SkipTest(SKIP_REASON)
        cls.sites = shared()

    def setUp(self):
        self._browsers = []

    def tearDown(self):
        for b in self._browsers:
            b.close()

    def person(self, site, phone=None):
        b = self.sites.sign_in(site, phone)
        self._browsers.append(b)
        return b

    def customer(self, **kw):
        b = self.sites.customer_at(**kw)
        self._browsers.append(b)
        return b

    def anonymous(self, site):
        b = self.sites.browser(site)
        self._browsers.append(b)
        return b

    def staff(self, site, phone):
        """A demo account of the restaurant, courier or admin site."""
        return self.person(site, phone)

    # --- reading pages -------------------------------------------------------------------------
    def words(self, response):
        return visible_text(response.text)

    def alert(self, response):
        return alert_text(response.text)

    def assertRedirect(self, response, to=None, msg=None):
        self.assertIn(response.status_code, (302, 303, 307), msg or f'expected a redirect, got {response.status_code}')
        if to is not None:
            self.assertEqual(response.headers.get('location'), to, msg)

    def assertRefused(self, response, msg=None):
        """The server said no without crashing: a 4xx, or a redirect to the sign-in page."""
        if response.status_code in (302, 303, 307):
            self.assertTrue(response.headers.get('location', '').startswith('/app/sign-in'),
                            msg or f'redirected to {response.headers.get("location")}')
        else:
            self.assertIn(response.status_code, (400, 401, 403, 404, 405, 409, 413, 415, 422, 429), msg or response.status_code)

    # --- the shared demo accounts ----------------------------------------------------------------
    def owner(self, restaurant=KIMIRONKO):
        return self.sites.staff('restaurant', OWNER_KIMIRONKO if restaurant == KIMIRONKO else OWNER_IMIZI)

    def courier(self):
        return self.sites.staff('courier', COURIER)

    def admin(self):
        return self.sites.staff('admin', ADMIN)

    # --- ordering ------------------------------------------------------------------------------
    def add_to_cart(self, b, item=KIM_CHICKEN, quantity=1, restaurant=KIMIRONKO):
        r = b.post('/app/cart/add', data={'restaurant_id': restaurant, 'item_id': item, 'quantity': str(quantity)})
        self.assertEqual(r.status_code, 303, f'adding to the cart answered {r.status_code}: {visible_text(r.text)[:200]}')
        return r

    def checkout(self, b, tip='0', landmark='', payer=None, method='momo', promo='', key=None):
        return b.post('/app/checkout', data={'key': key or secrets.token_hex(16), 'tip': tip, 'landmark': landmark,
                                             'payer_phone': payer if payer is not None else (b.phone or CUSTOMER),
                                             'method': method, 'promo': promo})

    def order_id(self, response):
        m = re.match(r'/app/orders/([0-9a-f-]{36})', response.headers.get('location', ''))
        self.assertIsNotNone(m, f'no order in the redirect: {response.status_code} {response.headers.get("location")} '
                                f'{visible_text(response.text)[:200]}')
        return m.group(1)

    def place_order(self, b, items=((KIM_CHICKEN, 1),), restaurant=KIMIRONKO, **kw):
        """Fill the cart and check out; returns the new order's id (the order is waiting for its payment)."""
        for item, quantity in items:
            self.add_to_cart(b, item, quantity, restaurant)
        r = self.checkout(b, **kw)
        self.assertEqual(r.status_code, 303, f'checkout answered {r.status_code}: {visible_text(r.text)[:300]}')
        return self.order_id(r)

    def approve_payment(self, b, order_id):
        r = b.post(f'/app/orders/{order_id}/demo-approve')
        self.assertEqual(r.status_code, 303, f'approving answered {r.status_code}')
        return r

    def paid_order(self, b, **kw):
        oid = self.place_order(b, **kw)
        self.approve_payment(b, oid)
        return oid

    # --- the restaurant and the courier ---------------------------------------------------------------
    def handover_code(self, order_id, action):
        """The code the courier would be told in person, read from the throwaway database."""
        import sqlalchemy as sa
        column = 'pickup_code' if action == 'picked-up' else 'delivery_code'
        engine = sa.create_engine(self.sites.url_db)
        try:
            with engine.begin() as c:
                c.execute(sa.text('INSERT INTO order_handovers (order_id, pickup_code, delivery_code) '
                                  "VALUES (:o, '1234', '5678') ON CONFLICT (order_id) DO NOTHING"), {'o': order_id})
                return c.execute(sa.text(f'SELECT {column} FROM order_handovers WHERE order_id = :o'),
                                 {'o': order_id}).scalar()
        finally:
            engine.dispose()

    def courier_move(self, order_id, action, browser=None):
        return (browser or self.courier()).post(f'/app/courier/orders/{order_id}/{action}',
                                                data={'code': self.handover_code(order_id, action)})

    def owner_does(self, order_id, action, restaurant=KIMIRONKO):
        return self.owner(restaurant).post(f'/app/restaurant/orders/{order_id}/{action}')

    def courier_goes(self, state):
        r = self.courier().post('/app/courier/online', data={'online': state})
        self.assertEqual(r.status_code, 303, f'going {state} answered {r.status_code}')
        return r

    def courier_shares(self, lat=-1.9500, lng=30.1270):
        return self.courier().post('/app/courier/position', data={'lat': str(lat), 'lng': str(lng), 'accuracy': '20'})

    def make_ready(self, order_id, owner=None):
        for action in ('accept', 'preparing', 'ready'):
            r = owner.post(f'/app/restaurant/orders/{order_id}/{action}') if owner else self.owner_does(order_id, action)
            self.assertEqual(r.status_code, 303, f'{action} answered {r.status_code}: {visible_text(r.text)[:200]}')

    def courier_claims(self, order_id):
        """The demo courier goes online, shares a spot near the demo restaurants (a new order goes to couriers near it
        first) and claims the order."""
        self.courier_goes('on')
        self.courier_shares()
        return self.courier().post(f'/app/courier/offers/{order_id}/accept')

    @staticmethod
    def share_spot(browser, lat=-1.9500, lng=30.1270):
        """A courier's browser shares a position, as the courier page does while the courier is online."""
        return browser.post('/app/courier/position', data={'lat': str(lat), 'lng': str(lng), 'accuracy': '20'})

    def deliver(self, order_id, owner=None):
        """Take a paid order all the way: restaurant accepts, prepares, marks ready; the courier claims, picks up and delivers.
        Pass `owner` (a browser) when the order belongs to a restaurant other than Kimironko Grill."""
        self.make_ready(order_id, owner)
        r = self.courier_claims(order_id)
        self.assertEqual(r.status_code, 303, f'claim answered {r.status_code}: {visible_text(r.text)[:200]}')
        for action in ('picked-up', 'delivered'):
            r = self.courier_move(order_id, action)
            self.assertEqual(r.status_code, 303, f'{action} answered {r.status_code}: {visible_text(r.text)[:200]}')

    def delivered_order(self, b, owner=None, **kw):
        oid = self.paid_order(b, **kw)
        self.deliver(oid, owner)
        return oid

    def make_promo(self, **overrides):
        """A promo code made through the admin screen. Returns the code."""
        code = overrides.pop('code', None) or self.sites.new_promo_code()
        form = {'code': code, 'kind': 'amount', 'amount': '500', 'percent': '', 'max_discount': '', 'min_food': '0',
                'starts': '2020-01-01', 'ends': '2099-12-31', 'max_uses': '100', 'first_order': ''}
        form.update(overrides)
        r = self.admin().post('/app/admin/promos', data=form)
        self.assertEqual(r.status_code, 303, f'the promo form answered {r.status_code}: {alert_text(r.text)}')
        return code

    def order_figures(self, page):
        """The money lines of an order page as whole RWF: {'Delivery': 532, 'Tip': 0, 'Discount': 700, 'Total': 6332}.
        (An order page has item lines and a 'Promo CODE -700 RWF' line, not the checkout page's 'Food subtotal' and 'Discount'.)"""
        text = visible_text(page)
        found = {}
        for label, pattern in (('Delivery', r'Delivery ([\d,]+) RWF'), ('Tip', r'Tip ([\d,]+) RWF'),
                               ('Discount', r'Promo [A-Z0-9]+ [-\u2212]([\d,]+) RWF'), ('Total', r'Total ([\d,]+) RWF')):
            m = re.search(pattern, text)
            if m:
                found[label] = int(m.group(1).replace(',', ''))
        return found

    def figures(self, page):
        """The money lines of a checkout or order page as whole RWF: {'Food subtotal': 20000, 'Total': 21032, ...}."""
        text = visible_text(page)
        found = {}
        for label in ('Food subtotal', 'Delivery', 'Tip', 'Discount', 'Total'):
            m = re.search(re.escape(label) + r'(?: \([^)]*\))? (?:Promo [A-Z0-9]+ )?[-\u2212]?([\d,]+) RWF', text)
            if m:
                found[label] = int(m.group(1).replace(',', ''))
        return found

    # --- accounts made through the real onboarding screens ---------------------------------------
    def apply_as_courier(self, vehicle='motorbike', name=None, files=None, phone=None, **form):
        """A new customer applies to deliver. Returns (browser, response, full_name)."""
        b = self.person('courier', phone)
        name = name or 'Rider ' + secrets.token_hex(3)
        png = png_bytes()
        sent = files if files is not None else {'doc_id': ('id.png', png, 'image/png'),
                                                 'doc_selfie': ('selfie.png', png, 'image/png'),
                                                 'doc_licence': ('licence.png', png, 'image/png')}
        data = {'full_name': name, 'vehicle': vehicle, 'payout_phone': b.phone}
        data.update(form)
        return b, b.post('/app/courier/apply', data=data, files=sent), name

    def admin_row_id(self, page, name, prefix):
        m = re.search(re.escape(html.escape(name)) + r'.*?' + re.escape(prefix) + r'([\w-]+)', page, re.S)
        self.assertIsNotNone(m, f'{name} is not in the admin list')
        return m.group(1)

    def courier_id_of(self, name):
        return self.admin_row_id(self.admin().get('/app/admin/couriers?status=pending').text, name, '/app/admin/couriers/')

    def approved_courier(self, **kw):
        """A new courier who applied and was approved through the admin screen. Returns (browser, courier_id)."""
        b, r, name = self.apply_as_courier(**kw)
        self.assertEqual(r.status_code, 303, alert_text(r.text))
        cid = self.courier_id_of(name)
        r = self.admin().post(f'/app/admin/couriers/{cid}/approve')
        self.assertEqual(r.status_code, 303, alert_text(r.text))
        return b, cid

    def apply_as_restaurant(self, name=None, area='0', phone=None, **form):
        """A new customer applies to sell. Returns (browser, response, restaurant_name)."""
        b = self.person('restaurant', phone)
        name = name or 'Cafe ' + secrets.token_hex(3)
        data = {'restaurant_name': name, 'owner_name': 'Owner ' + secrets.token_hex(2), 'payout_phone': b.phone,
                'area': area, 'lat': '', 'lng': ''}
        data.update(form)
        return b, b.post('/app/restaurant/apply', data=data), name

    def restaurant_user_id_of(self, name, tab='pending'):
        return self.admin_row_id(self.admin().get(f'/app/admin/restaurants?status={tab}').text, name, '/app/admin/restaurants/')

    def approved_restaurant(self, commission='12', **kw):
        """A new restaurant approved through the admin screen. Returns (owner browser, restaurant id, name)."""
        b, r, name = self.apply_as_restaurant(**kw)
        self.assertEqual(r.status_code, 303, alert_text(r.text))
        uid = self.restaurant_user_id_of(name)
        r = self.admin().post(f'/app/admin/restaurants/{uid}/approve', data={'commission': commission})
        self.assertEqual(r.status_code, 303, alert_text(r.text))
        rid = re.search(r'name="restaurant_id"\s+value="([^"]+)"', b.get('/app/restaurant/menu').text)
        self.assertIsNotNone(rid, 'the new restaurant has no id on its menu page')
        return b, rid.group(1), name

    def create_dish(self, owner, restaurant, name=None, price='3000', category='Chicken', **extra):
        """Add a dish through the menu form. Returns its id."""
        name = name or 'Dish ' + secrets.token_hex(3)
        data = {'restaurant_id': restaurant, 'name': name, 'price': price, 'category': category,
                'description': 'Tasty', 'ingredients': 'Salt'}
        data.update(extra)
        r = owner.post('/app/restaurant/menu/new', data=data)
        self.assertEqual(r.status_code, 303, f'new dish answered {r.status_code}: {alert_text(r.text)}')
        menu = owner.get('/app/restaurant/menu').text
        m = re.search(re.escape(html.escape(name)) + r'(?:(?!/app/restaurant/menu/).)*?/app/restaurant/menu/([\w-]+)', menu, re.S)
        self.assertIsNotNone(m, 'the new dish is not on the menu page')
        return m.group(1)
