"""HTTP API: role checks on every endpoint, sign-in, KYC and the order loop.

Done when a customer cannot call a courier or restaurant endpoint.
Needs Postgres plus fastapi and httpx (see pg_testdb.py); skipped otherwise.
"""
import sys
import unittest
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pg_testdb
from test_documents import JPEG, PNG

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        from fastapi.testclient import TestClient
    HAVE_HTTP = True
except ImportError:
    HAVE_HTTP = False

READY = pg_testdb.AVAILABLE and HAVE_HTTP
SKIP = 'needs fastapi, httpx, sqlalchemy/alembic and KE_TEST_DATABASE_URL'

if READY:
    import sqlalchemy as sa
    from app.api import create_app
    from app.delivery import DeliveryConfig
    from app.documents import DocumentsConfig
    from app.auth import AuthConfig, AuthService
    from app.payments.provider import SimulatedProvider
    from app.payments.service import apply_outcome, start_payment
    from app.placement import place_order
    from app.pricing import load_pricing_config

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
SECRET = b's' * 32
AUTH_CFG = None  # set below when available
ROLES = ('customer', 'restaurant', 'courier', 'admin')
ALL = set(ROLES)

# Every route, and the roles allowed to call it. A route missing from this
# table fails test_every_route_has_a_role_rule.
MATRIX = {
    ('GET', '/me'): ALL,
    ('POST', '/auth/sign-out'): ALL,
    ('POST', '/me/start'): {'customer'},
    ('POST', '/auth/sign-out-everywhere'): ALL,
    ('GET', '/orders/{order_id}'): ALL,
    ('GET', '/orders'): {'customer'},
    ('GET', '/restaurants'): {'customer'},
    ('GET', '/restaurants/{restaurant_id}/menu'): {'customer'},
    ('POST', '/quotes'): {'customer'},
    ('POST', '/orders'): {'customer'},
    ('POST', '/orders/{order_id}/cancel'): {'customer'},
    ('POST', '/orders/{order_id}/reorder'): {'customer'},
    ('GET', '/favourites'): {'customer'},
    ('PUT', '/favourites/{restaurant_id}'): {'customer'},
    ('DELETE', '/favourites/{restaurant_id}'): {'customer'},
    ('GET', '/restaurants/{restaurant_id}/reviews'): {'customer'},
    ('GET', '/notifications'): {'customer'},
    ('POST', '/notifications/read'): {'customer'},
    ('GET', '/restaurant/notifications'): {'restaurant'},
    ('POST', '/restaurant/notifications/read'): {'restaurant'},
    ('GET', '/courier/notifications'): {'courier'},
    ('POST', '/courier/notifications/read'): {'courier'},
    ('POST', '/orders/{order_id}/pay'): {'customer'},
    ('PATCH', '/restaurants/{restaurant_id}/location'): {'restaurant'},
    ('GET', '/restaurant/menu'): {'restaurant'},
    ('POST', '/restaurant/menu'): {'restaurant'},
    ('PATCH', '/restaurant/menu/{item_id}'): {'restaurant'},
    ('POST', '/restaurant/menu/{item_id}/photo'): {'restaurant'},
    ('GET', '/restaurant/orders'): {'restaurant'},
    ('GET', '/restaurant/earnings'): {'restaurant'},
    ('POST', '/restaurant/orders/{order_id}/accept'): {'restaurant'},
    ('POST', '/restaurant/orders/{order_id}/reject'): {'restaurant'},
    ('POST', '/restaurant/orders/{order_id}/preparing'): {'restaurant'},
    ('POST', '/restaurant/orders/{order_id}/ready'): {'restaurant'},
    ('GET', '/courier/kyc'): {'customer', 'courier'},
    ('POST', '/courier/kyc'): {'customer'},
    ('GET', '/courier/offers'): {'courier'},
    ('GET', '/courier/earnings'): {'courier'},
    ('POST', '/courier/offers/{order_id}/accept'): {'courier'},
    ('POST', '/courier/documents/{kind}'): {'customer'},
    ('GET', '/admin/couriers/{courier_id}/documents/{kind}'): {'admin'},
    ('POST', '/courier/orders/{order_id}/picked-up'): {'courier'},
    ('POST', '/courier/orders/{order_id}/delivered'): {'courier'},
    ('GET', '/admin/couriers'): {'admin'},
    ('POST', '/admin/couriers/{courier_id}/approve'): {'admin'},
    ('POST', '/admin/couriers/{courier_id}/reject'): {'admin'},
    ('POST', '/admin/couriers/{courier_id}/suspend'): {'admin'},
    ('POST', '/admin/couriers/{courier_id}/reinstate'): {'admin'},
    ('GET', '/admin/reconciliation'): {'admin'},
    ('GET', '/admin/stats'): {'admin'},
    ('GET', '/admin/payouts'): {'admin'},
    ('POST', '/admin/payouts/{kind}/{payee_id}'): {'admin'},
    ('GET', '/restaurant/payouts'): {'restaurant'},
    ('GET', '/courier/payouts'): {'courier'},
    ('GET', '/admin/auth-events'): {'admin'},
    ('GET', '/courier/online'): {'courier'},
    ('PATCH', '/courier/online'): {'courier'},
    ('POST', '/courier/position'): {'courier'},
    ('POST', '/payments/simulated/{payment_id}/outcome'): {'admin'},
    ('POST', '/auth/device'): {'customer', 'restaurant', 'courier', 'admin'},
}
PUBLIC = {('GET', '/health'), ('POST', '/auth/request-code'), ('POST', '/auth/verify'), ('GET', '/')}
WEB_PREFIX = '/app'  # the server-rendered screens have their own route table in test_web.py
DOC_PATHS = {'/openapi.json', '/docs', '/docs/oauth2-redirect', '/redoc'}

DOCS_MOTO = {'id': 'f/id.jpg', 'licence': 'f/lic.jpg', 'selfie': 'f/self.jpg'}
ITEMS = [{'item_id': 'm1', 'quantity': 2}]
CITY = (-1.9441, 30.0619)
AIRPORT = (-1.9686, 30.1395)
NEAR = (CITY[0] + 0.009, CITY[1])  # about 1 km from r1, 1,300 m billed


class Sender:
    def __init__(self):
        self.sent = []

    def send(self, phone, code):
        self.sent.append((phone, code))

    def last(self, phone):
        return [c for p, c in self.sent if p == phone][-1]


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def fill(path):
    return (path.replace('{order_id}', 'no-such-order').replace('{courier_id}', 'no-such-user')
            .replace('{payment_id}', 'no-such-payment')
            .replace('{restaurant_id}', 'no-such-restaurant').replace('{item_id}', 'no-such-item')
            .replace('{kind}', 'id'))


@unittest.skipUnless(READY, SKIP)
class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=30)
        cls.cfg = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=5, lockout_seconds=900,
                             max_code_requests_per_hour=5, session_ttl_seconds=604_800)
        cls.sender, cls.clock = Sender(), Clock()
        auth = AuthService(cls.cfg, SECRET, cls.sender)
        cls.provider = SimulatedProvider()
        cls.app = create_app(cls.engine, auth, cls.clock, provider=cls.provider, simulated_payments=True)
        cls.app.state.handover_codes = False  # test_handover.py covers the codes
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            cls.http = TestClient(cls.app)
        cls.n = 0
        cls.pricing = load_pricing_config()
        with cls.engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO users (id, role, phone) VALUES "
                "('admin-1','admin','+250788200001'),('owner-1','restaurant','+250788200002'),"
                "('owner-2','restaurant','+250788200003')"))
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) VALUES "
                              "('r1','owner-1','Imizi Kitchen',1500,:a,:b),"
                              "('r2','owner-2','Moto Burger',1500,:c,:d)"),
                      {'a': CITY[0], 'b': CITY[1], 'c': AIRPORT[0], 'd': AIRPORT[1]})
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf,available) VALUES "
                              "('m1','r1','Isombe',4500,true),('m2','r1','Fish',8000,false),"
                              "('m3','r2','Burger',6500,true)"))
        cls.admin = cls.signin('+250788200001')
        cls.owner1 = cls.signin('+250788200002')
        cls.owner2 = cls.signin('+250788200003')

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.engine.dispose()
        cls.drop()

    # --- helpers ---------------------------------------------------------------
    @classmethod
    def new_phone(cls):
        cls.n += 1
        return f'+2507883{cls.n:05d}'

    @classmethod
    def signin(cls, phone):
        assert cls.http.post('/auth/request-code', json={'phone': phone}).status_code == 202
        r = cls.http.post('/auth/verify', json={'phone': phone, 'code': cls.sender.last(phone)})
        assert r.status_code == 200, r.text
        return r.json()['token']

    @staticmethod
    def h(token):
        return {'Authorization': f'Bearer {token}'}

    def customer(self):
        token = self.signin(self.new_phone())
        return token, self.http.get('/me', headers=self.h(token)).json()['id']

    def upload(self, token, kind, data=PNG, name='photo.png', client=None):
        return (client or self.http).post(f'/courier/documents/{kind}', headers=self.h(token),
                                          files={'file': (name, data, 'application/octet-stream')})

    def docs(self, token, vehicle='motorbike'):
        """Uploads the photos an application needs and returns the references."""
        kinds = ('id', 'licence', 'selfie') if vehicle == 'motorbike' else ('id', 'selfie')
        refs = {}
        for kind in kinds:
            r = self.upload(token, kind)
            assert r.status_code == 201, r.text
            refs[kind] = r.json()['ref']
        return refs

    def courier(self, approve=True):
        token, uid = self.customer()
        r = self.http.post('/courier/kyc', headers=self.h(token), json={
            'full_name': 'Jean Claude', 'vehicle': 'motorbike', 'payout_phone': '0788123456',
            'documents': self.docs(token)})
        assert r.status_code == 201, r.text
        if approve:
            r = self.http.post(f'/admin/couriers/{uid}/approve', headers=self.h(self.admin), json={})
            assert r.status_code == 200, r.text
            r = self.http.patch('/courier/online', headers=self.h(token), json={'online': True})
            assert r.status_code == 200, r.text
            self.at_the_restaurant(token)
        return token, uid

    def at_the_restaurant(self, token):
        """The courier app reports a position at r1, so its orders count as near."""
        r = self.http.post('/courier/position', headers=self.h(token), json={'lat': CITY[0], 'lng': CITY[1]})
        assert r.status_code == 200, r.text

    def order(self, customer_id, restaurant='r1', items=ITEMS, status=None, paid=True):
        type(self).n += 1
        with self.engine.begin() as c:
            order = place_order(c, customer_id, restaurant, items, 'Kimironko, near the market', 3000, 300,
                                f'api-key-{self.n:06d}', self.pricing)
            if paid:  # through the real payment flow, as a customer's payment would arrive
                payment = start_payment(c, self.provider, customer_id, order['id'], '0788123456', NOW)
                apply_outcome(c, payment['id'], 'succeeded', NOW)
            if status:
                c.execute(sa.text('UPDATE orders SET status=:s WHERE id=:i'), {'s': status, 'i': order['id']})
        return order['id']

    def post(self, token, path, json=None):
        return self.http.post(path, headers=self.h(token), json={} if json is None else json)

    def get(self, token, path):
        return self.http.get(path, headers=self.h(token))

    def one(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).one()

    # --- every endpoint has a role rule ------------------------------------------
    def routes(self):
        found = {}
        for route in self.app.routes:
            if route.path in DOC_PATHS or route.path.startswith(WEB_PREFIX) or not hasattr(route, 'methods'):
                continue
            for method in route.methods - {'HEAD', 'OPTIONS'}:
                found[(method, route.path)] = route
        return found

    def test_every_route_has_a_role_rule(self):
        found = self.routes()
        self.assertEqual(set(found), set(MATRIX) | PUBLIC,
                         'Add every new route to MATRIX (with its roles) or to PUBLIC.')
        for key, route in found.items():
            guards = [d.call for d in route.dependant.dependencies if hasattr(d.call, 'allowed_roles')]
            if key in PUBLIC:
                self.assertEqual(guards, [], f'{key} is public but has a role guard')
            else:
                self.assertEqual(len(guards), 1, f'{key} must have exactly one role guard')
                self.assertEqual(set(guards[0].allowed_roles), MATRIX[key], key)

    # --- unauthenticated -------------------------------------------------------------
    def test_protected_routes_need_a_valid_token(self):
        bad_headers = {'no header': {}, 'wrong scheme': {'Authorization': 'Basic abc'},
                       'empty bearer': {'Authorization': 'Bearer '},
                       'garbage token': {'Authorization': 'Bearer nonsense'},
                       'tampered token': {'Authorization': 'Bearer ' + self.admin[:-3] + 'xyz'}}
        for (method, path) in MATRIX:
            for label, headers in bad_headers.items():
                with self.subTest(route=f'{method} {path}', case=label):
                    r = self.http.request(method, fill(path), headers=headers, json={})
                    self.assertEqual(r.status_code, 401, r.text)

    def test_expired_session_is_refused(self):
        token = self.signin(self.new_phone())
        self.assertEqual(self.get(token, '/me').status_code, 200)
        self.clock.advance(self.cfg.session_ttl_seconds)
        try:
            self.assertEqual(self.get(token, '/me').status_code, 401)
        finally:
            self.clock.now = NOW

    def test_public_routes_need_no_token(self):
        self.assertEqual(self.http.get('/health').status_code, 200)
        self.assertEqual(self.http.post('/auth/request-code', json={'phone': self.new_phone()}).status_code, 202)

    # --- the role matrix --------------------------------------------------------------
    def tokens(self):
        cust, _ = self.customer()
        courier, _ = self.courier()
        return {'customer': cust, 'restaurant': self.owner1, 'courier': courier, 'admin': self.admin}

    def test_wrong_role_gets_403_on_every_route(self):
        tokens = self.tokens()
        for (method, path), allowed in MATRIX.items():
            for role in ROLES:
                if role in allowed:
                    continue
                for body in ({}, {'bogus': 1}):  # valid JSON, wrong shape: role is checked first
                    with self.subTest(route=f'{method} {path}', role=role, body=body):
                        r = self.http.request(method, fill(path), headers=self.h(tokens[role]), json=body)
                        self.assertEqual(r.status_code, 403, r.text)

    def test_allowed_roles_get_past_the_guard(self):
        tokens = self.tokens()
        for (method, path), allowed in MATRIX.items():
            if path in ('/auth/sign-out', '/auth/sign-out-everywhere'):
                continue  # they end sessions, which these shared tokens must survive; see the tests below
            for role in allowed:
                with self.subTest(route=f'{method} {path}', role=role):
                    r = self.http.request(method, fill(path), headers=self.h(tokens[role]), json={})
                    self.assertNotIn(r.status_code, (401, 403), r.text)
                    self.assertLess(r.status_code, 500, r.text)

    def test_a_customer_cannot_call_any_courier_restaurant_or_admin_endpoint(self):
        token, _ = self.customer()
        for (method, path) in MATRIX:
            if path in ('/courier/kyc', '/courier/documents/{kind}') or not path.startswith(('/courier', '/restaurant/', '/admin')):
                continue  # applying to deliver is the customer's own door in
            with self.subTest(route=f'{method} {path}'):
                r = self.http.request(method, fill(path), headers=self.h(token), json={})
                self.assertEqual(r.status_code, 403, r.text)

    def test_role_comes_from_the_database_not_the_token(self):
        token, uid = self.customer()
        self.assertEqual(self.post(token, '/courier/kyc', {}).status_code, 422)  # customers may apply
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE users SET role='restaurant' WHERE id=:i"), {'i': uid})
        self.assertEqual(self.post(token, '/courier/kyc', {}).status_code, 403)  # same token, new role
        self.assertEqual(self.get(token, '/restaurant/orders').status_code, 200)

    def test_me_reports_the_role(self):
        token, uid = self.customer()
        me = self.get(token, '/me').json()
        self.assertEqual((me['id'], me['role']), (uid, 'customer'))
        self.assertEqual(self.get(self.admin, '/me').json()['role'], 'admin')

    # --- sign-in over HTTP ---------------------------------------------------------------
    def test_the_code_is_never_in_the_response(self):
        phone = self.new_phone()
        r = self.http.post('/auth/request-code', json={'phone': phone})
        self.assertEqual(r.status_code, 202)
        self.assertNotIn(self.sender.last(phone), r.text)

    def test_wrong_codes_are_counted_and_lock_the_number(self):
        phone = self.new_phone()
        self.http.post('/auth/request-code', json={'phone': phone})
        right = self.sender.last(phone)
        wrong = '000000' if right != '000000' else '111111'
        for _ in range(self.cfg.max_attempts):
            r = self.http.post('/auth/verify', json={'phone': phone, 'code': wrong})
            self.assertEqual(r.status_code, 401)
        r = self.http.post('/auth/verify', json={'phone': phone, 'code': right})
        self.assertEqual(r.status_code, 429)  # locked, even for the right code
        self.assertNotIn('token', r.json())
        self.assertEqual(self.http.post('/auth/request-code', json={'phone': phone}).status_code, 429)

    def test_expired_code_is_refused(self):
        phone = self.new_phone()
        self.http.post('/auth/request-code', json={'phone': phone})
        code = self.sender.last(phone)
        self.clock.advance(self.cfg.code_ttl_seconds)
        try:
            r = self.http.post('/auth/verify', json={'phone': phone, 'code': code})
            self.assertEqual(r.status_code, 401)
        finally:
            self.clock.now = NOW

    def test_too_many_requests_and_bad_input(self):
        phone = self.new_phone()
        for _ in range(self.cfg.max_code_requests_per_hour):
            self.assertEqual(self.http.post('/auth/request-code', json={'phone': phone}).status_code, 202)
        self.assertEqual(self.http.post('/auth/request-code', json={'phone': phone}).status_code, 429)
        self.assertEqual(self.http.post('/auth/request-code', json={'phone': '12345'}).status_code, 400)
        self.assertEqual(self.http.post('/auth/request-code', json={}).status_code, 422)
        self.assertEqual(self.http.post('/auth/verify', json={'phone': phone}).status_code, 422)
        self.assertEqual(self.http.post('/auth/verify', json={'phone': '12345', 'code': '123456'}).status_code, 401)

    # --- courier KYC over HTTP ---------------------------------------------------------------
    def test_apply_review_approve_and_see_offers(self):
        token, uid = self.customer()
        self.assertEqual(self.get(token, '/courier/kyc').status_code, 404)  # nothing submitted yet
        r = self.post(token, '/courier/kyc', {'full_name': 'Jean Claude', 'vehicle': 'motorbike',
                                              'payout_phone': '078 812 3456', 'documents': self.docs(token)})
        self.assertEqual((r.status_code, r.json()['status']), (201, 'pending'))
        self.assertEqual(self.get(token, '/courier/kyc').json()['status'], 'pending')
        queue = self.get(self.admin, '/admin/couriers?status=pending').json()
        self.assertIn(uid, [a['user_id'] for a in queue])
        self.assertEqual(self.get(token, '/courier/offers').status_code, 403)  # still a customer
        self.assertEqual(self.post(self.admin, f'/admin/couriers/{uid}/approve').status_code, 200)
        self.assertEqual(self.get(token, '/courier/kyc').json()['status'], 'approved')
        self.assertEqual(self.get(token, '/courier/offers').status_code, 200)

    def test_rejection_shows_the_reason_and_allows_reapplying(self):
        token, uid = self.customer()
        body = {'full_name': 'Jean Claude', 'vehicle': 'bicycle', 'payout_phone': '0788123456',
                'documents': self.docs(token, 'bicycle')}
        self.post(token, '/courier/kyc', body)
        self.assertEqual(self.post(self.admin, f'/admin/couriers/{uid}/reject', {}).status_code, 400)  # needs a reason
        self.assertEqual(self.post(self.admin, f'/admin/couriers/{uid}/reject',
                                   {'reason': 'Selfie is blurry'}).status_code, 200)
        seen = self.get(token, '/courier/kyc').json()
        self.assertEqual((seen['status'], seen['decision_reason']), ('rejected', 'Selfie is blurry'))
        self.assertEqual(self.post(token, '/courier/kyc', body).status_code, 201)

    def test_kyc_input_and_state_errors(self):
        token, uid = self.customer()
        base = {'full_name': 'Jean Claude', 'vehicle': 'motorbike', 'payout_phone': '0788123456'}
        self.assertEqual(self.post(token, '/courier/kyc', {**base, 'documents': {'id': 'a'}}).status_code, 400)
        self.assertEqual(self.post(token, '/courier/kyc', {**base, 'documents': 'x'}).status_code, 422)
        docs = self.docs(token)
        self.assertEqual(self.post(token, '/courier/kyc', {**base, 'documents': docs, 'extra': 1}).status_code, 422)
        self.assertEqual(self.post(token, '/courier/kyc', {**base, 'documents': docs}).status_code, 201)
        self.assertEqual(self.post(token, '/courier/kyc', {**base, 'documents': docs}).status_code, 409)
        self.assertEqual(self.post(self.admin, f'/admin/couriers/{uid}/suspend', {'reason': 'x'}).status_code, 409)
        self.assertEqual(self.get(self.admin, '/admin/couriers?status=banned').status_code, 400)

    # --- document uploads over HTTP ----------------------------------------------------------------------
    def small_app(self, **kw):
        auth = AuthService(self.cfg, SECRET, self.sender)
        cfg = DocumentsConfig(1000, 12, ('image/jpeg', 'image/png'))
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            return TestClient(create_app(self.engine, auth, self.clock, provider=self.provider, documents_cfg=cfg, **kw))

    def test_a_photo_is_stored_and_only_the_admin_can_see_it(self):
        token, uid = self.customer()
        r = self.upload(token, 'id', JPEG, name='anything.txt')  # the bytes decide, not the name
        self.assertEqual((r.status_code, r.json()['content_type'], r.json()['size_bytes']), (201, 'image/jpeg', len(JPEG)))
        self.assertRegex(r.json()['ref'], r'^upload:[0-9a-f-]{36}$')
        refs = self.docs(token, 'bicycle')
        body = {'full_name': 'Jean Claude', 'vehicle': 'bicycle', 'payout_phone': '0788123456', 'documents': refs}
        self.assertEqual(self.post(token, '/courier/kyc', body).status_code, 201)
        seen = self.get(self.admin, f'/admin/couriers/{uid}/documents/id')
        self.assertEqual((seen.status_code, seen.content, seen.headers['content-type']), (200, PNG, 'image/png'))
        self.assertEqual(seen.headers['x-content-type-options'], 'nosniff')
        self.assertEqual(seen.headers['content-disposition'], 'inline')
        self.assertIn('no-store', seen.headers['cache-control'])
        self.assertIn("default-src 'none'", seen.headers['content-security-policy'])
        for who, expected in ((token, 403), (self.owner1, 403), (self.courier()[0], 403), (None, 401)):
            headers = self.h(who) if who else {}
            r = self.http.get(f'/admin/couriers/{uid}/documents/id', headers=headers)
            self.assertEqual(r.status_code, expected, who)
        self.assertEqual(self.get(self.admin, f'/admin/couriers/{uid}/documents/licence').status_code, 404)  # none on file
        self.assertEqual(self.get(self.admin, '/admin/couriers/nobody/documents/id').status_code, 404)
        self.assertEqual(self.get(self.admin, f'/admin/couriers/{uid}/documents/passport').status_code, 400)

    def test_uploads_that_are_not_photos_are_refused(self):
        token, _ = self.customer()
        cases = {'a web page named .png': (b'<html><script>alert(1)</script></html>', 'x.png'),
                 'a pdf': (b'%PDF-1.7 hello', 'scan.pdf'), 'empty': (b'', 'x.jpg'),
                 'svg': (b'<svg xmlns="http://www.w3.org/2000/svg"/>', 'x.svg')}
        for label, (data, name) in cases.items():
            with self.subTest(label):
                self.assertEqual(self.upload(token, 'id', data, name).status_code, 415)
        self.assertEqual(self.upload(token, 'passport').status_code, 400)
        self.assertEqual(self.http.post('/courier/documents/id', headers=self.h(token)).status_code, 422)  # no file
        self.assertEqual(self.one('SELECT count(*) FROM uploaded_files WHERE owner_id=:i',
                                  i=self.get(token, '/me').json()['id'])[0], 0)

    def test_the_size_limit_is_enforced_before_the_whole_body_is_read(self):
        token, _ = self.customer()
        small = self.small_app()
        at_limit = PNG + b'\x00' * (1000 - len(PNG))
        self.assertEqual(self.upload(token, 'id', at_limit, client=small).status_code, 201)
        over = self.upload(token, 'id', at_limit + b'\x00', client=small)
        self.assertEqual(over.status_code, 413, over.text)
        huge = self.upload(token, 'id', PNG + b'\x00' * 200_000, client=small)  # refused from the header alone
        self.assertEqual(huge.status_code, 413)
        self.assertEqual(huge.json()['detail'], 'That request is too large')  # the header guard, not the upload code
        self.assertEqual(small.get('/health').status_code, 200)

    def test_an_application_must_use_photos_the_applicant_uploaded_for_that_kind(self):
        token, _ = self.customer()
        other, _ = self.customer()
        base = {'full_name': 'Jean Claude', 'vehicle': 'bicycle', 'payout_phone': '0788123456'}
        mine, theirs = self.docs(token, 'bicycle'), self.docs(other, 'bicycle')
        for label, docs in {'typed names': {'id': 'files/id.jpg', 'selfie': 'files/self.jpg'},
                            "someone else's": {**mine, 'id': theirs['id']},
                            'swapped kinds': {'id': mine['selfie'], 'selfie': mine['id']},
                            'one photo twice': {'id': mine['id'], 'selfie': mine['id']}}.items():
            with self.subTest(label):
                self.assertEqual(self.post(token, '/courier/kyc', {**base, 'documents': docs}).status_code, 400)
        self.assertEqual(self.get(token, '/courier/kyc').status_code, 404)  # nothing was saved
        self.assertEqual(self.post(token, '/courier/kyc', {**base, 'documents': mine}).status_code, 201)

    def test_a_photo_cannot_be_uploaded_by_a_restaurant_or_admin(self):
        for token in (self.owner1, self.admin):
            self.assertEqual(self.upload(token, 'id').status_code, 403)

    def test_deciding_on_someone_who_never_applied_is_404_like_the_screens(self):
        owner = self.get(self.owner1, '/me').json()['id']
        for who in ('no-such-user', owner):
            for action in ('approve', 'reject', 'suspend', 'reinstate'):
                with self.subTest(who=who, action=action):
                    r = self.post(self.admin, f'/admin/couriers/{who}/{action}', {'reason': 'x'})
                    self.assertEqual(r.status_code, 404, r.text)
        # an applicant whose move is not allowed is still 409: see test_kyc_input_and_state_errors

    # --- orders over HTTP ----------------------------------------------------------------------
    def test_full_order_loop(self):
        cust, cid = self.customer()
        courier, _ = self.courier()
        oid = self.order(cid)
        for step in ('accept', 'preparing', 'ready'):
            r = self.post(self.owner1, f'/restaurant/orders/{oid}/{step}')
            self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(oid, [o['order_id'] for o in self.get(courier, '/courier/offers').json()])
        r = self.post(courier, f'/courier/offers/{oid}/accept')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn(oid, [o['order_id'] for o in self.get(courier, '/courier/offers').json()])
        self.assertEqual(self.post(courier, f'/courier/orders/{oid}/picked-up').status_code, 200)
        done = self.post(courier, f'/courier/orders/{oid}/delivered')
        self.assertEqual(done.status_code, 200, done.text)
        final = self.get(cust, f'/orders/{oid}').json()
        self.assertEqual((final['status'], final['payment_status']), ('delivered', 'paid'))
        events = [e[0] for e in self.engine.connect().execute(
            sa.text('SELECT event FROM order_events WHERE order_id=:o ORDER BY id'), {'o': oid}).all()]
        self.assertEqual(events, ['placed', 'accepted', 'preparing', 'ready', 'courier_assigned',
                                  'picked_up', 'delivered'])

    def test_illegal_moves_and_other_peoples_orders(self):
        cust, cid = self.customer()
        other, _ = self.customer()
        oid = self.order(cid)
        self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{oid}/ready').status_code, 409)  # skipping
        self.assertEqual(self.post(self.owner2, f'/restaurant/orders/{oid}/accept').status_code, 404)  # not theirs
        self.assertEqual(self.get(other, f'/orders/{oid}').status_code, 404)  # not yours
        self.assertEqual(self.post(other, f'/orders/{oid}/cancel').status_code, 404)
        self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{oid}/accept').status_code, 200)
        self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{oid}/accept').status_code, 409)  # twice
        self.assertEqual(self.post(cust, f'/orders/{oid}/cancel').status_code, 409)  # too late to cancel
        self.assertEqual(self.get(self.admin, f'/orders/{oid}').status_code, 200)

    def test_customer_can_cancel_before_acceptance_and_restaurant_can_reject(self):
        cust, cid = self.customer()
        a, b = self.order(cid), self.order(cid)
        self.assertEqual(self.post(cust, f'/orders/{a}/cancel').json()['status'], 'cancelled')
        self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{b}/reject').json()['status'], 'cancelled')
        self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{a}/accept').status_code, 409)

    def test_restaurant_sees_only_its_own_orders(self):
        _, cid = self.customer()
        mine, theirs = self.order(cid, 'r1'), self.order(cid, 'r2', [{'item_id': 'm3', 'quantity': 1}])
        ids = [o['id'] for o in self.get(self.owner1, '/restaurant/orders').json()]
        self.assertIn(mine, ids)
        self.assertNotIn(theirs, ids)
        placed = [o['id'] for o in self.get(self.owner1, '/restaurant/orders?status=placed').json()]
        self.assertIn(mine, placed)
        self.assertEqual(self.get(self.owner1, '/restaurant/orders?status=nope').status_code, 400)

    def test_courier_who_did_not_claim_cannot_move_the_order(self):
        _, cid = self.customer()
        winner, _ = self.courier()
        loser, _ = self.courier()
        oid = self.order(cid, status='ready')
        self.assertEqual(self.post(winner, f'/courier/offers/{oid}/accept').status_code, 200)
        self.assertEqual(self.post(loser, f'/courier/offers/{oid}/accept').status_code, 409)
        self.assertEqual(self.post(loser, f'/courier/orders/{oid}/picked-up').status_code, 404)
        self.assertEqual(self.post(winner, f'/courier/orders/{oid}/delivered').status_code, 409)  # not picked up yet
        self.assertEqual(self.post(winner, f'/courier/orders/{oid}/picked-up').status_code, 200)

    def test_unapproved_courier_cannot_accept_an_offer(self):
        _, cid = self.customer()
        pending, _ = self.courier(approve=False)
        oid = self.order(cid, status='ready')
        self.assertEqual(self.post(pending, f'/courier/offers/{oid}/accept').status_code, 403)

    # --- suspension over HTTP --------------------------------------------------------------------
    def test_suspended_courier_loses_offers_but_finishes_the_job_underway(self):
        _, cid = self.customer()
        courier, uid = self.courier()
        underway, waiting = self.order(cid, status='ready'), self.order(cid, status='ready')
        self.post(courier, f'/courier/offers/{underway}/accept')
        self.post(courier, f'/courier/orders/{underway}/picked-up')
        r = self.post(self.admin, f'/admin/couriers/{uid}/suspend', {'reason': 'Complaint'})
        self.assertEqual((r.status_code, r.json()['released_order_ids']), (200, []))  # nothing unstarted to release
        self.assertEqual(self.get(courier, '/courier/offers').status_code, 403)
        self.assertEqual(self.post(courier, f'/courier/offers/{waiting}/accept').status_code, 403)
        self.assertEqual(self.post(courier, f'/courier/orders/{waiting}/picked-up').status_code, 404)
        self.assertEqual(self.post(courier, f'/courier/orders/{underway}/delivered').status_code, 200)
        self.assertEqual(self.post(self.admin, f'/admin/couriers/{uid}/reinstate').status_code, 200)
        self.assertEqual(self.get(courier, '/courier/offers').status_code, 200)

    # --- what each role may see -------------------------------------------------------------------
    def test_a_courier_with_a_job_underway_cannot_accept_another_until_it_is_delivered(self):
        courier, _ = self.courier()
        cust, cid = self.customer()
        first, second = self.order(cid, status='ready'), self.order(cid, status='ready')
        self.assertEqual(self.post(courier, f'/courier/offers/{first}/accept').status_code, 200)
        busy = self.post(courier, f'/courier/offers/{second}/accept')
        self.assertEqual(busy.status_code, 409)
        self.assertIn('current', busy.json()['detail'].lower())
        self.assertIsNone(self.one('SELECT courier_id FROM orders WHERE id=:o', o=second)[0])
        self.assertEqual(self.post(courier, f'/courier/orders/{first}/picked-up').status_code, 200)
        self.assertEqual(self.post(courier, f'/courier/offers/{second}/accept').status_code, 409)
        self.assertEqual(self.post(courier, f'/courier/orders/{first}/delivered').status_code, 200)
        self.assertEqual(self.post(courier, f'/courier/offers/{second}/accept').status_code, 200)

    def test_an_unpaid_order_is_not_offered_and_cannot_be_accepted(self):
        courier, _ = self.courier()
        _, cid = self.customer()
        unpaid, paid = self.order(cid, paid=False, status='ready'), self.order(cid, status='ready')
        offered = [o['order_id'] for o in self.get(courier, '/courier/offers').json()]
        self.assertIn(paid, offered)
        self.assertNotIn(unpaid, offered)
        self.assertEqual(self.post(courier, f'/courier/offers/{unpaid}/accept').status_code, 409)
        self.assertIsNone(self.one('SELECT courier_id FROM orders WHERE id=:o', o=unpaid)[0])

    def test_a_courier_goes_online_and_offline_over_http(self):
        token, uid = self.courier(approve=False)
        online = lambda body: self.http.patch('/courier/online', headers=self.h(token), json=body)
        self.assertEqual(online({'online': True}).status_code, 403)  # an applicant is not a courier yet
        self.assertEqual(self.http.post(f'/admin/couriers/{uid}/approve', headers=self.h(self.admin), json={}).status_code, 200)
        self.assertEqual(self.one('SELECT online FROM couriers WHERE user_id=:i', i=uid)[0], False)  # approved, still offline
        _, cid = self.customer()
        oid = self.order(cid, status='ready')
        self.assertEqual(self.get(token, '/courier/offers').json(), [])
        r = self.post(token, f'/courier/offers/{oid}/accept')
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(online({'online': True}).json(), {'online': True})
        self.at_the_restaurant(token)
        self.assertIn(oid, [o['order_id'] for o in self.get(token, '/courier/offers').json()])
        self.assertEqual(self.post(token, f'/courier/offers/{oid}/accept').status_code, 200)
        self.assertEqual(online({'online': False}).json(), {'online': False})  # the job underway stays theirs
        self.assertEqual(self.get(token, f'/orders/{oid}').status_code, 200)
        self.assertEqual(self.one('SELECT courier_id FROM orders WHERE id=:o', o=oid)[0], uid)
        for bad in ({}, {'online': 'true'}, {'online': 1}, {'online': None}, {'online': True, 'extra': 1}):
            self.assertEqual(online(bad).status_code, 422, bad)

    def test_a_courier_app_sends_its_position_and_then_sees_nearby_orders(self):
        token, uid = self.courier(approve=False)
        self.assertEqual(self.http.post(f'/admin/couriers/{uid}/approve', headers=self.h(self.admin), json={}).status_code, 200)
        here = {'lat': CITY[0], 'lng': CITY[1], 'accuracy_m': 12}
        r = self.post(token, '/courier/position', json=here)
        self.assertEqual(r.status_code, 409, r.text)  # offline: nothing is kept
        self.http.patch('/courier/online', headers=self.h(token), json={'online': True})
        r = self.post(token, '/courier/position', json=here)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {'ok': True})
        row = self.one('SELECT lat, lng, accuracy_m FROM courier_positions WHERE courier_id=:c', c=uid)
        self.assertEqual((round(row[0], 4), round(row[1], 4), row[2]), (CITY[0], CITY[1], 12))
        _, cid = self.customer()
        oid = self.order(cid, status='ready')
        offer = next(o for o in self.get(token, '/courier/offers').json() if o['order_id'] == oid)
        self.assertLess(offer['pickup_distance_m'], 50)
        self.assertFalse(offer['widened'])
        for bad in ({}, {'lat': 91, 'lng': 0}, {'lat': 0, 'lng': 181}, {'lat': '1', 'lng': 2},
                    {'lat': 0, 'lng': 0, 'accuracy_m': -1}, {'lat': 0, 'lng': 0, 'accuracy_m': 1.5},
                    {'lat': 0, 'lng': 0, 'extra': 1}, {'lat': True, 'lng': 0}):
            with self.subTest(bad=bad):
                self.assertIn(self.post(token, '/courier/position', json=bad).status_code, (400, 422))
        customer, _ = self.customer()
        self.assertEqual(self.post(customer, '/courier/position', json=here).status_code, 403)

    def test_a_suspended_courier_cannot_go_online(self):
        token, uid = self.courier()
        self.assertEqual(self.post(self.admin, f'/admin/couriers/{uid}/suspend', {'reason': 'checking'}).status_code, 200)
        self.assertEqual(self.one('SELECT online FROM couriers WHERE user_id=:i', i=uid)[0], False)
        r = self.http.patch('/courier/online', headers=self.h(token), json={'online': True})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.http.patch('/courier/online', headers=self.h(token), json={'online': False}).status_code, 200)

    def test_admin_stats_over_http(self):
        before = self.get(self.admin, '/admin/stats')
        self.assertEqual(before.status_code, 200, before.text)
        self.assertEqual(set(before.json()), {'generated_at', 'delivered', 'now', 'live_orders', 'sweep', 'scanner'})
        _, cid = self.customer()
        done = self.order(cid, status='delivered')
        open_one = self.order(cid, status='ready')
        after = self.get(self.admin, '/admin/stats').json()
        was = before.json()['delivered']
        self.assertEqual(after['delivered']['orders'], was['orders'] + 1)
        self.assertEqual(after['delivered']['food_sales_rwf'], was['food_sales_rwf'] + 9000)  # 2 x 4,500
        self.assertEqual(after['delivered']['platform_earnings_rwf'] - was['platform_earnings_rwf'],
                         self.one('SELECT platform_take_rwf FROM orders WHERE id=:o', o=done)[0])
        self.assertEqual(after['now']['waiting_for_courier'], before.json()['now']['waiting_for_courier'] + 1)
        self.assertEqual(after['now']['couriers_online'],
                         self.one('SELECT COUNT(*) FROM couriers WHERE online')[0])
        row = next(r for r in after['live_orders'] if r['order_id'] == open_one)
        self.assertEqual((row['restaurant_name'], row['courier_name'], row['status']), ('Imizi Kitchen', None, 'ready'))
        for who in (self.owner1, self.customer()[0], self.courier()[0]):
            self.assertEqual(self.get(who, '/admin/stats').status_code, 403)
        self.assertEqual(self.http.get('/admin/stats').status_code, 401)

    def test_every_role_can_sign_out_of_its_own_session(self):
        for role, shared in self.tokens().items():
            phone = self.get(shared, '/me').json()['phone']
            fresh = self.signin(phone)  # a session of its own, so the shared one stays usable
            with self.subTest(role):
                self.assertEqual(self.post(fresh, '/auth/sign-out').status_code, 200)
                self.assertEqual(self.get(fresh, '/me').status_code, 401)
                self.assertEqual(self.get(shared, '/me').status_code, 200)

    def test_signing_out_ends_that_token_and_only_that_one(self):
        phone = self.new_phone()
        token = self.signin(phone)
        self.assertEqual(self.get(token, '/me').status_code, 200)
        other = self.signin(phone)  # a second device
        r = self.post(token, '/auth/sign-out')
        self.assertEqual((r.status_code, r.json()), (200, {'signed_out': True}), r.text)
        self.assertEqual(self.get(token, '/me').status_code, 401)  # the ended session is dead everywhere
        self.assertEqual(self.post(token, '/auth/sign-out').status_code, 401)
        self.assertEqual(self.get(other, '/me').status_code, 200)  # the other device is untouched
        self.assertEqual(self.get(token, '/orders').status_code, 401)
        self.assertEqual(self.http.post('/auth/sign-out').status_code, 401)

    def test_signing_out_everywhere_ends_all_my_sessions_and_nobody_elses(self):
        phone = self.new_phone()
        laptop, mobile = self.signin(phone), self.signin(phone)
        bystander = self.signin(self.new_phone())
        r = self.post(laptop, '/auth/sign-out-everywhere')
        self.assertEqual((r.status_code, r.json()), (200, {'signed_out_everywhere': True}), r.text)
        for token in (laptop, mobile):
            self.assertEqual(self.get(token, '/me').status_code, 401)
            self.assertEqual(self.get(token, '/orders').status_code, 401)
            self.assertEqual(self.post(token, '/auth/sign-out-everywhere').status_code, 401)
        self.assertEqual(self.get(bystander, '/me').status_code, 200)
        again = self.signin(phone)  # signing in afterwards starts a fresh session at once
        self.assertEqual(self.get(again, '/me').status_code, 200)
        self.assertEqual(self.http.post('/auth/sign-out-everywhere').status_code, 401)

    def test_every_role_can_sign_out_everywhere(self):
        for role in ROLES:
            phone = self.new_phone()
            token = self.signin(phone)
            with self.engine.begin() as c:  # a person of this role, so the shared test sessions stay alive
                c.execute(sa.text('UPDATE users SET role = :r WHERE phone = :p'), {'r': role, 'p': phone})
            with self.subTest(role):
                self.assertEqual(self.post(token, '/auth/sign-out-everywhere').status_code, 200)
                self.assertEqual(self.get(token, '/me').status_code, 401)

    def test_each_role_sees_only_what_it_needs(self):
        cust, cid = self.customer()
        courier, _ = self.courier()
        oid = self.order(cid, status='ready')
        self.post(courier, f'/courier/offers/{oid}/accept')
        views = {'customer': self.get(cust, f'/orders/{oid}').json(),
                 'restaurant': self.get(self.owner1, f'/orders/{oid}').json(),
                 'courier': self.get(courier, f'/orders/{oid}').json(),
                 'admin': self.get(self.admin, f'/orders/{oid}').json()}
        for secret in ('commission_rwf', 'platform_take_rwf', 'courier_pay_rwf'):
            self.assertNotIn(secret, views['customer'])
        self.assertEqual(views['customer']['total_rwf'], 10700)
        self.assertNotIn('address', views['restaurant'])
        self.assertNotIn('customer_id', views['restaurant'])
        self.assertEqual(views['restaurant']['restaurant_receives_rwf'], 9000 - 1350)
        self.assertEqual(views['courier']['address'], 'Kimironko, near the market')
        self.assertEqual((views['courier']['courier_pay_rwf'], views['courier']['tip_rwf']), (1150, 300))
        for hidden in ('subtotal_rwf', 'commission_rwf', 'platform_take_rwf', 'total_rwf'):
            self.assertNotIn(hidden, views['courier'])
        for field in ('commission_rwf', 'platform_take_rwf', 'courier_pay_rwf', 'address'):
            self.assertIn(field, views['admin'])
        self.assertEqual(views['customer']['items'][0]['name'], 'Isombe')

    # --- payments over HTTP ---------------------------------------------------------------------------------
    def pay(self, token, order_id, payer='0788123456'):
        return self.post(token, f'/orders/{order_id}/pay', {'payer_phone': payer})

    def outcome(self, payment_id, outcome):
        return self.post(self.admin, f'/payments/simulated/{payment_id}/outcome', {'outcome': outcome})

    def test_restaurant_never_sees_an_unpaid_order(self):
        cust, cid = self.customer()
        oid = self.order(cid, paid=False)
        self.assertNotIn(oid, [o['id'] for o in self.get(self.owner1, '/restaurant/orders').json()])
        self.assertEqual(self.get(self.owner1, f'/orders/{oid}').status_code, 404)
        self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{oid}/accept').status_code, 404)
        self.assertEqual(self.get(cust, f'/orders/{oid}').json()['payment_status'], 'unpaid')

    def test_pay_then_success_lets_the_restaurant_see_and_accept(self):
        cust, cid = self.customer()
        oid = self.order(cid, paid=False)
        first = self.pay(cust, oid)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual((first.json()['status'], first.json()['amount_rwf'], first.json()['created']),
                         ('pending', 10700, True))
        self.assertEqual(self.get(cust, f'/orders/{oid}').json()['payment_status'], 'pending')
        again = self.pay(cust, oid).json()  # a double tap
        self.assertEqual((again['id'], again['created']), (first.json()['id'], False))
        self.assertNotIn(oid, [o['id'] for o in self.get(self.owner1, '/restaurant/orders').json()])
        self.assertEqual(self.outcome(first.json()['id'], 'success').status_code, 200)
        self.assertEqual(self.get(cust, f'/orders/{oid}').json()['payment_status'], 'paid')
        self.assertIn(oid, [o['id'] for o in self.get(self.owner1, '/restaurant/orders').json()])
        self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{oid}/accept').status_code, 200)

    def test_failure_and_timeout_leave_the_order_placed_and_payable_again(self):
        cust, cid = self.customer()
        for outcome in ('failure', 'timeout'):
            with self.subTest(outcome=outcome):
                oid = self.order(cid, paid=False)
                p1 = self.pay(cust, oid).json()
                self.assertEqual(self.outcome(p1['id'], outcome).status_code, 200)
                view = self.get(cust, f'/orders/{oid}').json()
                self.assertEqual((view['status'], view['payment_status']), ('placed', 'failed'))
                self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{oid}/accept').status_code, 404)
                p2 = self.pay(cust, oid).json()  # try again
                self.assertNotEqual(p1['id'], p2['id'])
                self.outcome(p2['id'], 'success')
                self.assertEqual(self.get(cust, f'/orders/{oid}').json()['payment_status'], 'paid')

    def test_a_duplicate_callback_over_http_changes_nothing(self):
        cust, cid = self.customer()
        oid = self.order(cid, paid=False)
        pid = self.pay(cust, oid).json()['id']
        first, second = self.outcome(pid, 'success'), self.outcome(pid, 'success')
        self.assertEqual((first.json()['applied'], second.json()['applied']), (True, False))
        conflict = self.outcome(pid, 'failure')
        self.assertEqual((conflict.status_code, conflict.json()['applied']), (200, False))
        self.assertEqual(self.get(cust, f'/orders/{oid}').json()['payment_status'], 'paid')

    def test_cancelling_a_paid_order_marks_the_refund(self):
        cust, cid = self.customer()
        oid = self.order(cid)
        view = self.post(cust, f'/orders/{oid}/cancel').json()
        self.assertEqual(view['status'], 'cancelled')
        self.assertEqual(self.get(cust, f'/orders/{oid}').json()['payment_status'], 'refund_pending')

    def test_paying_has_its_own_errors(self):
        cust, cid = self.customer()
        other, _ = self.customer()
        oid = self.order(cid, paid=False)
        self.assertEqual(self.pay(other, oid).status_code, 404)  # not your order
        self.assertEqual(self.pay(cust, oid, payer='12345').status_code, 400)
        self.assertEqual(self.post(cust, f'/orders/{oid}/pay', {}).status_code, 422)
        self.post(cust, f'/orders/{oid}/cancel')
        self.assertEqual(self.pay(cust, oid).status_code, 409)  # cancelled orders cannot be paid
        self.assertEqual(self.outcome('no-such-payment', 'success').status_code, 409)
        self.assertEqual(self.post(self.admin, '/payments/simulated/x/outcome', {'outcome': 'bogus'}).status_code, 422)

    def make_app(self, **kw):
        auth = AuthService(self.cfg, SECRET, self.sender)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            return TestClient(create_app(self.engine, auth, self.clock, provider=self.provider, **kw))

    def test_the_api_documentation_pages_are_off_unless_switched_on(self):
        cust, _ = self.customer()
        for client in (self.http, self.make_app()):  # the default, with and without a token
            for path in ('/docs', '/redoc', '/openapi.json', '/docs/oauth2-redirect'):
                with self.subTest(path=path):
                    self.assertEqual(client.get(path).status_code, 404)
                    self.assertEqual(client.get(path, headers=self.h(cust)).status_code, 404)
        self.assertEqual(self.http.get('/health').status_code, 200)  # only the docs went, not the API
        on = self.make_app(docs_enabled=True)
        for path in ('/docs', '/redoc', '/openapi.json'):
            with self.subTest(path=path, enabled=True):
                self.assertEqual(on.get(path).status_code, 200)
        self.assertIn('/orders', on.get('/openapi.json').json()['paths'])

    def test_simulated_payment_route_does_not_exist_unless_switched_on(self):
        auth = AuthService(self.cfg, SECRET, self.sender)
        plain = create_app(self.engine, auth, self.clock, provider=self.provider)  # default: off
        paths = {r.path for r in plain.routes}
        self.assertNotIn('/payments/simulated/{payment_id}/outcome', paths)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            client = TestClient(plain)
        r = client.post('/payments/simulated/x/outcome', headers=self.h(self.admin), json={'outcome': 'success'})
        self.assertEqual(r.status_code, 404)

    def test_reconciliation_report_over_http(self):
        cust, cid = self.customer()
        delivered_unpaid = self.order(cid, status='delivered', paid=False)
        paid_in_flight = self.order(cid, status='accepted')
        report = self.get(self.admin, '/admin/reconciliation').json()
        self.assertIn(delivered_unpaid, [r['order_id'] for r in report['delivered_not_paid']])
        self.assertIn(paid_in_flight, [r['order_id'] for r in report['paid_not_delivered']])
        self.assertIn('balanced', report['totals'])
        recent = self.get(self.admin, '/admin/reconciliation?since=2100-01-01T00:00:00Z').json()
        self.assertEqual(recent['delivered_not_paid'], [])
        self.assertEqual(self.get(self.admin, '/admin/reconciliation?since=yesterday').status_code, 422)
        self.assertEqual(self.get(cust, '/admin/reconciliation').status_code, 403)

    # --- finding food, quotes and placing an order ------------------------------------------
    def body(self, **kw):
        return {'restaurant_id': 'r1', 'items': ITEMS, 'lat': NEAR[0], 'lng': NEAR[1], 'tip_rwf': 300, **kw}

    def place(self, token, key, **kw):
        order = {**self.body(), 'address': 'Kimironko, near the market', 'payer_phone': '0788123456', **kw}
        return self.http.post('/orders', headers={**self.h(token), 'Idempotency-Key': key}, json=order)

    def test_nearby_restaurants_and_menu(self):
        cust, _ = self.customer()
        r = self.get(cust, f'/restaurants?lat={NEAR[0]}&lng={NEAR[1]}')
        self.assertEqual(r.status_code, 200, r.text)
        rows = r.json()
        self.assertEqual([x['id'] for x in rows], ['r1'])  # r2 is at the airport: out of range
        self.assertEqual(set(rows[0]), {'id', 'name', 'distance_m', 'delivery_fee_rwf', 'rating_tenths', 'review_count'})
        self.assertEqual(self.get(cust, '/restaurants?lat=95&lng=30').status_code, 400)
        self.assertEqual(self.get(cust, '/restaurants').status_code, 422)
        menu = self.get(cust, '/restaurants/r1/menu')
        self.assertEqual([(m['id'], m['available']) for m in menu.json()], [('m1', True), ('m2', False)])
        self.assertEqual(self.get(cust, '/restaurants/nope/menu').status_code, 404)

    def test_quote_is_calculated_by_the_server(self):
        cust, _ = self.customer()
        r = self.post(cust, '/quotes', self.body())
        self.assertEqual(r.status_code, 200, r.text)
        q = r.json()
        self.assertEqual(set(q), {'restaurant_id', 'food_rwf', 'delivery_fee_rwf', 'tip_rwf', 'total_rwf',
                                  'distance_m', 'discount_rwf', 'promo_code'})
        self.assertEqual(q['food_rwf'], 9000)
        self.assertEqual(q['total_rwf'], q['food_rwf'] + q['delivery_fee_rwf'] + 300)
        for field in ('price', 'total_rwf', 'delivery_fee_rwf', 'distance_m'):  # clients cannot set money
            self.assertEqual(self.post(cust, '/quotes', self.body(**{field: 1})).status_code, 422, field)

    def test_quote_errors(self):
        cust, _ = self.customer()
        sold_out = self.post(cust, '/quotes', self.body(items=[{'item_id': 'm2', 'quantity': 1}]))
        self.assertEqual(sold_out.status_code, 409)
        far = self.post(cust, '/quotes', self.body(lat=AIRPORT[0], lng=AIRPORT[1]))
        self.assertEqual(far.status_code, 422)
        self.assertEqual(self.post(cust, '/quotes', self.body(restaurant_id='nope')).status_code, 404)
        self.assertEqual(self.post(cust, '/quotes', self.body(tip_rwf=-1)).status_code, 400)
        self.assertEqual(self.post(cust, '/quotes', self.body(lat=200.0)).status_code, 400)

    def test_order_by_http_matches_the_quote_and_runs_the_whole_loop(self):
        cust, cid = self.customer()
        courier, _ = self.courier()
        quote = self.post(cust, '/quotes', self.body()).json()
        r = self.place(cust, 'http-order-0001')
        self.assertEqual(r.status_code, 201, r.text)
        order, payment = r.json()['order'], r.json()['payment']
        self.assertEqual((order['subtotal_rwf'], order['delivery_rwf'], order['total_rwf']),
                         (quote['food_rwf'], quote['delivery_fee_rwf'], quote['total_rwf']))
        self.assertEqual((payment['status'], payment['amount_rwf']), ('pending', quote['total_rwf']))
        for secret in ('commission_rwf', 'platform_take_rwf', 'courier_pay_rwf'):
            self.assertNotIn(secret, order)
        stored = self.one('SELECT distance_m, dropoff_lat, dropoff_lng FROM orders WHERE id=:i', i=order['id'])
        self.assertEqual(tuple(stored), (quote['distance_m'], NEAR[0], NEAR[1]))
        self.assertEqual(self.outcome(payment['id'], 'success').status_code, 200)
        oid = order['id']
        for step in ('accept', 'preparing', 'ready'):
            self.assertEqual(self.post(self.owner1, f'/restaurant/orders/{oid}/{step}').status_code, 200)
        self.assertEqual(self.post(courier, f'/courier/offers/{oid}/accept').status_code, 200)
        self.assertEqual(self.post(courier, f'/courier/orders/{oid}/picked-up').status_code, 200)
        self.assertEqual(self.post(courier, f'/courier/orders/{oid}/delivered').status_code, 200)
        final = self.get(cust, f'/orders/{oid}').json()
        self.assertEqual((final['status'], final['payment_status']), ('delivered', 'paid'))

    def test_retrying_an_order_returns_the_same_order_and_payment(self):
        cust, _ = self.customer()
        first, again = self.place(cust, 'http-retry-0001'), self.place(cust, 'http-retry-0001')
        self.assertEqual((first.status_code, again.status_code), (201, 200))
        self.assertEqual(first.json()['order']['id'], again.json()['order']['id'])
        self.assertEqual(first.json()['payment']['id'], again.json()['payment']['id'])
        self.assertEqual(self.one('SELECT count(*) FROM orders WHERE idempotency_key=:k', k='http-retry-0001')[0], 1)
        changed = self.place(cust, 'http-retry-0001', lat=NEAR[0] + 0.001)
        self.assertEqual(changed.status_code, 400)

    def test_a_huge_tip_is_refused_with_400_not_a_crash(self):
        cust, _ = self.customer()
        for n, tip in enumerate((50_001, 10_000_000, 10**12, 10**30)):
            with self.subTest(tip=tip):
                key = f'http-tip-{n:04d}'
                self.assertEqual(self.place(cust, key, tip_rwf=tip).status_code, 400)
                self.assertEqual(self.one('SELECT count(*) FROM orders WHERE idempotency_key=:k', k=key)[0], 0)
                self.assertEqual(self.post(cust, '/quotes', self.body(tip_rwf=tip)).status_code, 400)
        top = self.place(cust, 'http-tip-top-01', tip_rwf=50_000)
        self.assertEqual((top.status_code, top.json()['order']['tip_rwf']), (201, 50_000), top.text)

    def test_order_needs_an_idempotency_key(self):
        cust, _ = self.customer()
        r = self.http.post('/orders', headers=self.h(cust),
                           json={**self.body(), 'address': 'Kimironko, near the market', 'payer_phone': '0788123456'})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.place(cust, 'short').status_code, 400)

    def test_order_refuses_client_prices_and_unknown_fields(self):
        cust, _ = self.customer()
        for n, field in enumerate(('total_rwf', 'delivery_fee_rwf', 'distance_m', 'subtotal_rwf', 'price')):
            r = self.place(cust, f'http-price-{n:04d}', **{field: 1})
            self.assertEqual(r.status_code, 422, field)
        self.assertEqual(self.one("SELECT count(*) FROM orders WHERE idempotency_key LIKE 'http-price-%'")[0], 0)

    def test_order_errors_leave_nothing_behind(self):
        cust, _ = self.customer()
        cases = {'sold out': (dict(items=[{'item_id': 'm2', 'quantity': 1}]), 409),
                 'out of range': (dict(lat=AIRPORT[0], lng=AIRPORT[1]), 422),
                 'unknown restaurant': (dict(restaurant_id='nope'), 404),
                 'bad pin': (dict(lat=95.0), 400),
                 'bad payer': (dict(payer_phone='12345'), 400)}
        for n, (label, (kw, status)) in enumerate(cases.items()):
            with self.subTest(label):
                key = f'http-error-{n:04d}'
                self.assertEqual(self.place(cust, key, **kw).status_code, status)
                self.assertEqual(self.one('SELECT count(*) FROM orders WHERE idempotency_key=:k', k=key)[0], 0)

    def test_minimum_order_over_http(self):
        auth = AuthService(self.cfg, SECRET, self.sender)
        strict = create_app(self.engine, auth, self.clock, provider=self.provider,
                            delivery_cfg=DeliveryConfig(3000, 8000, 10_000, 50_000))
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            client = TestClient(strict)
        cust, _ = self.customer()
        r = client.post('/orders', headers={**self.h(cust), 'Idempotency-Key': 'http-minimum-01'},
                        json={**self.body(), 'address': 'Kimironko, near the market', 'payer_phone': '0788123456'})
        self.assertEqual(r.status_code, 422, r.text)  # 9,000 food is below the 10,000 minimum
        self.assertEqual(client.post('/quotes', headers=self.h(cust), json=self.body()).status_code, 422)

    def test_restaurant_sets_its_location_over_http(self):
        type(self).n += 1
        rid = f'loc-http-{self.n}'
        far = (-2.2, 30.5)
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps) "
                              "VALUES (:r, 'owner-1', 'Pin Me Cafe', 1500)"), {'r': rid})
        cust, _ = self.customer()
        path = f'/restaurants/{rid}/location'
        self.assertEqual(self.get(cust, f'/restaurants?lat={far[0]}&lng={far[1]}').json(), [])
        def patch(token, body, p=path):
            return self.http.patch(p, headers=self.h(token), json=body)
        r = patch(self.owner1, {'lat': far[0], 'lng': far[1]})
        self.assertEqual((r.status_code, r.json()), (200, {'id': rid, 'lat': far[0], 'lng': far[1]}), r.text)
        self.assertEqual([x['id'] for x in self.get(cust, f'/restaurants?lat={far[0]}&lng={far[1]}').json()], [rid])
        self.assertEqual(patch(self.owner2, {'lat': 0.0, 'lng': 0.0}).status_code, 404)  # not theirs
        self.assertEqual(patch(self.owner1, {'lat': 0.0, 'lng': 0.0}, '/restaurants/nope/location').status_code, 404)
        self.assertEqual(patch(self.owner1, {'lat': 95.0, 'lng': 0.0}).status_code, 400)
        self.assertEqual(patch(self.owner1, {'lat': 1.0}).status_code, 422)
        self.assertEqual(patch(self.owner1, {'lat': 1.0, 'lng': 1.0, 'name': 'x'}).status_code, 422)
        self.assertEqual(patch(cust, {'lat': 1.0, 'lng': 1.0}).status_code, 403)
        self.assertEqual(self.one('SELECT lat FROM restaurants WHERE id=:r', r=rid)[0], far[0])

    def test_restaurant_edits_its_menu_over_http(self):
        type(self).n += 1
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf) VALUES (:i,'r1','Edit Me',1000)"),
                      {'i': f'edit-{self.n}'})
        item, path = f'edit-{self.n}', f'/restaurant/menu/edit-{self.n}'
        cust, _ = self.customer()

        def patch(token, body, p=path):
            return self.http.patch(p, headers=self.h(token), json=body)

        def listed():
            return {m['id']: m for m in self.get(cust, '/restaurants/r1/menu').json()}[item]

        r = patch(self.owner1, {'price_rwf': 1200})
        self.assertEqual((r.status_code, r.json()), (200, {'id': item, 'name': 'Edit Me', 'price_rwf': 1200,
                                                          'available': True}), r.text)
        self.assertEqual(listed()['price_rwf'], 1200)
        self.assertEqual(patch(self.owner1, {'available': False}).json()['available'], False)
        self.assertFalse(listed()['available'])
        sold_out = self.post(cust, '/quotes', self.body(items=[{'item_id': item, 'quantity': 1}]))
        self.assertEqual(sold_out.status_code, 409)  # the server refuses it, not only the screen
        self.assertEqual(patch(self.owner1, {'available': True, 'price_rwf': 1300}).status_code, 200)
        self.assertEqual(self.post(cust, '/quotes', self.body(items=[{'item_id': item, 'quantity': 1}])
                                   ).json()['food_rwf'], 1300)
        for label, body, status in [('below floor', {'price_rwf': 400}, 400), ('off step', {'price_rwf': 1250}, 400),
                                    ('float', {'price_rwf': 1300.5}, 422), ('string', {'price_rwf': '1300'}, 422),
                                    ('bool price', {'price_rwf': True}, 422), ('string flag', {'available': 'no'}, 422),
                                    ('int flag', {'available': 0}, 422), ('empty', {}, 400),
                                    ('extra field', {'price_rwf': 1300, 'name': 'x'}, 422)]:
            with self.subTest(label):
                self.assertEqual(patch(self.owner1, body).status_code, status)
        self.assertEqual(patch(self.owner2, {'price_rwf': 9000}).status_code, 404)  # not their dish
        self.assertEqual(patch(self.owner1, {'price_rwf': 9000}, '/restaurant/menu/nope').status_code, 404)
        self.assertEqual(patch(cust, {'price_rwf': 9000}).status_code, 403)
        self.assertEqual(listed()['price_rwf'], 1300)

    def test_owner_menu_list_over_http(self):
        cust, _ = self.customer()
        mine = self.get(self.owner1, '/restaurant/menu')
        self.assertEqual(mine.status_code, 200, mine.text)
        by_id = {m['id']: m for m in mine.json()}
        self.assertIn('m1', by_id)
        self.assertIn('m2', by_id)  # sold-out dishes are listed, with their ids, for the owner
        self.assertFalse(by_id['m2']['available'])
        self.assertEqual({m['restaurant_id'] for m in mine.json()} - {'r1', *self.owned_extra()}, set())
        theirs = {m['id'] for m in self.get(self.owner2, '/restaurant/menu').json()}
        self.assertIn('m3', theirs)
        self.assertEqual(theirs & set(by_id), set())  # nobody sees another owner's dishes
        self.assertEqual(self.get(cust, '/restaurant/menu').status_code, 403)

    def owned_extra(self):
        with self.engine.connect() as c:
            return [r[0] for r in c.execute(sa.text("SELECT id FROM restaurants WHERE owner_id='owner-1'")).all()]

    def test_a_restaurant_cannot_place_an_order(self):
        self.assertEqual(self.place(self.owner1, 'http-owner-0001').status_code, 403)

    def test_customer_order_list_over_http(self):
        cust, cid = self.customer()
        other, oid2 = self.customer()
        mine = self.order(cid)
        self.order(oid2)
        rows = self.get(cust, '/orders').json()
        self.assertEqual([r['id'] for r in rows], [mine])
        self.assertEqual(rows[0]['restaurant_name'], 'Imizi Kitchen')
        self.assertEqual(self.get(self.owner1, '/orders').status_code, 403)

    def test_earnings_over_http(self):
        cust, cid = self.customer()
        oid = self.order(cid, status='delivered')
        report = self.get(self.owner1, '/restaurant/earnings').json()
        self.assertIn(oid, [o['id'] for o in report['orders']])
        self.assertEqual(report['receives_rwf'], report['food_rwf'] - report['commission_rwf'])
        self.assertEqual(self.get(cust, '/restaurant/earnings').status_code, 403)

    def test_errors_do_not_leak_internals(self):
        r = self.get(self.admin, '/orders/no-such-order')
        self.assertEqual(r.status_code, 404)
        self.assertNotIn('Traceback', r.text)
        self.assertNotIn('SELECT', r.text)


if __name__ == '__main__':
    unittest.main()
