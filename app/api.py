"""The HTTP API (FastAPI).

Every route is either listed as public or carries exactly one role guard,
created with roles(...). The guard reads the Authorization: Bearer token, looks
the user up in the database (the role is never taken from the token) and
answers 401 for a missing, bad or expired token and 403 for the wrong role.
The guard runs before the request body is checked, so a wrong-role caller
learns nothing about the endpoint's input.

Each request runs its work in one database transaction. An exception rolls it
back and is turned into an HTTP error by the handlers at the bottom. A failed
sign-in is *returned*, not raised, so the wrong-code counter is committed.

Prices and distances are never read from a request: bodies are strict (an extra
field such as a price is refused) and this module only shows server numbers. The
server works the delivery distance out from the restaurant's location and the
customer's pin (app/delivery.py).
"""
import copy
import logging
import time
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlparse

from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from app import scanner as scanning
from app import email_confirm, surfaces
from app import audit, client_ip, delivery, documents, earnings, kyc, menu, nul_guard, order_flow, profile, push, quoting, restaurants, sms, wallet
from app import handover
from app import service_hours
from app.auth import AuthError, PhoneLocked, RateLimited, normalize_phone
from app.claims import ClaimUnavailable, claim_order
from app.orders import InvalidTransition
from app.placement import BelowMinimumOrder, ItemUnavailable, PriceChanged
from app.payments import service as payments
from sqlalchemy.exc import DataError
from app.payments.provider import ProviderError, SimulatedProvider
from app.pricing import load_pricing_config
from app import tracking as courier_tracking
from app import auth_trail, availability, dish_photos, favourites, heartbeat, notifications, onboarding, payouts, promos, \
    reorder, retention, reviews, settings, stats
from app.reconciliation import reconciliation_report
from app.web import config as web_config
from app.web import routes as web_routes

ALL_ROLES = ('customer', 'restaurant', 'courier', 'admin')

# Sent with every response. Scripts come only from the app's own files (no inline script anywhere: a test checks the
# templates); style attributes are allowed because the templates use a few. The maps load tiles from two tile
# servers and search addresses at one geocoder; nothing else leaves the site. No page may be put in a frame.
CONTENT_SECURITY_POLICY = '; '.join((
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: https://tile.openstreetmap.org https://server.arcgisonline.com",
    "connect-src 'self' https://nominatim.openstreetmap.org",
    "font-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))
# The courier's Call form is answered with a redirect to tel:, and the browser checks that redirect against
# form-action. Only a page that sets request.state.dialer gets this; everywhere else forms stay on this site.
DIALER_POLICY = CONTENT_SECURITY_POLICY.replace("form-action 'self'", "form-action 'self' tel:")
SECURITY_HEADERS = {
    'Content-Security-Policy': CONTENT_SECURITY_POLICY,
    'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'strict-origin-when-cross-origin',  # the tile servers still see which site asks, as they require
    'Permissions-Policy': 'geolocation=(self), camera=(), microphone=(), payment=()',
}
HSTS = 'max-age=31536000; includeSubDomains'
_DOCS = ('/docs', '/redoc')  # the API docs pages load their own scripts from a CDN; they only exist when switched on


class StreamLimit:
    """Counts a request body's bytes as they arrive and stops at `limit`, for bodies sent in chunks with no
    Content-Length (the header guard catches the rest before reading anything). Past the limit the app is told the
    client went away, whatever it would answer is dropped, and refuse(request) answers instead."""

    def __init__(self, app, limit, refuse, larger=None):
        self.app, self.limit, self.refuse, self.larger = app, limit, refuse, larger or {}

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        seen, over, started = 0, False, False
        limit = self.larger.get(scope['path'], self.limit)

        async def counted():
            nonlocal seen, over
            if over:
                return {'type': 'http.disconnect'}
            message = await receive()
            if message['type'] == 'http.request':
                seen += len(message.get('body', b''))
                if seen > limit:
                    over = True
                    return {'type': 'http.disconnect'}
            return message

        async def guarded(message):
            nonlocal started
            if over:
                return
            if message['type'] == 'http.response.start':
                started = True
            await send(message)

        try:
            await self.app(scope, counted, guarded)
        except Exception:
            if not over:
                raise
        if over and not started:
            await self.refuse(Request(scope))(scope, receive, send)


def check_site_url(url, site='courier'):
    """An http(s) address with a host and nothing after it, such as https://couriers.example, or ValueError."""
    parts = urlparse(url) if isinstance(url, str) else None
    if (parts is None or parts.scheme not in ('http', 'https') or not parts.netloc
            or parts.path not in ('', '/') or parts.query or parts.fragment):
        raise ValueError(f'The {site} site address must look like https://{site}s.example')
    return url.rstrip('/')


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class PhoneBody(Strict):
    phone: str


class StartIn(Strict):
    start: str = Field(max_length=2048)  # the one-time claim /auth/verify gave a brand-new customer
    full_name: str = Field(default='', max_length=200)
    email: str = Field(default='', max_length=320)


class DeviceIn(Strict):
    token: str = Field(pattern=r'^[A-Za-z0-9_:.-]{32,4096}$')  # Firebase's address for one installed app
    platform: Literal['android', 'ios']


class VerifyBody(Strict):
    phone: str
    code: str


class KycBody(Strict):
    full_name: str
    vehicle: str
    payout_phone: str
    documents: dict[str, str]


class HandoverBody(Strict):
    code: str = Field('', max_length=12)


class ReasonBody(Strict):
    reason: str | None = None


class OnlineBody(Strict):
    online: StrictBool


class PositionBody(Strict):
    lat: StrictFloat | StrictInt
    lng: StrictFloat | StrictInt
    accuracy_m: StrictInt | None = None


class PayBody(Strict):
    payer_phone: str


class LocationBody(Strict):
    lat: float
    lng: float


class MenuEditBody(Strict):
    price_rwf: StrictInt | None = None
    available: StrictBool | None = None


class NewDishBody(Strict):
    restaurant_id: StrictStr
    name: StrictStr
    price_rwf: StrictInt
    category: StrictStr
    description: StrictStr = ''
    ingredients: list[StrictStr] = []


class CartItem(Strict):
    item_id: str
    quantity: int


class QuoteBody(Strict):
    restaurant_id: str
    items: list[CartItem]
    lat: float
    lng: float
    tip_rwf: int = 0
    promo_code: str | None = None


class OrderBody(QuoteBody):
    address: str
    payer_phone: str
    quoted_total_rwf: int | None = None  # the total the client showed; a different price is refused with 409


class OutcomeBody(Strict):
    outcome: Literal['success', 'failure', 'timeout']


_OUTCOMES = {'success': 'succeeded', 'failure': 'failed', 'timeout': 'timed_out'}


def _bearer(request):
    header = request.headers.get('Authorization', '')
    scheme, _, token = header.partition(' ')
    if scheme.lower() != 'bearer' or not token.strip():
        raise HTTPException(401, 'Sign in required', headers={'WWW-Authenticate': 'Bearer'})
    return token.strip()


def roles(*allowed):
    """A dependency that signs the caller in and checks their role."""
    allowed = frozenset(allowed)

    def guard(request: Request) -> dict:
        token = _bearer(request)
        state = request.app.state
        try:
            with state.engine.begin() as conn:
                user = state.auth.authenticate(conn, token, state.clock())
        except AuthError:
            raise HTTPException(401, 'Sign in required', headers={'WWW-Authenticate': 'Bearer'})
        if user['role'] not in allowed:
            raise HTTPException(403, 'Not allowed for your role')
        return user

    guard.allowed_roles = allowed
    return guard


def create_app(engine, auth, clock=None, provider=None, payments_cfg=None, simulated_payments=False,
               delivery_cfg=None, pricing_cfg=None, menu_cfg=None, web_cfg=None, docs_enabled=False,
               documents_cfg=None, operations_cfg=None, retention_cfg=None, forwarded_hops=0,
               scanner=None, wallet_cfg=None, surface='all', courier_site_url=None, restaurant_site_url=None,
               onboarding_cfg=None, road_router=None, promos_cfg=None, reviews_cfg=None, push_cfg=None,
               service_cfg=None):
    """simulated_payments=True adds the test-only route that forces a payment outcome.
    Leave it off anywhere real customers could reach.

    docs_enabled=True serves /docs, /redoc and /openapi.json, which list every route. Off by default.

    surface picks the site this server is: 'customer', 'restaurant', 'courier' or 'admin' serves only that audience's
    pages and routes, with its own sign-in cookie (see app/surfaces.py). The default, 'all', serves everything.

    road_router measures road distances for quotes and orders (app/routing.py); None prices by the straight line."""
    documents_cfg = documents_cfg or documents.load_documents_config()
    body_limit = documents_cfg.max_bytes + 64 * 1024  # a photo plus the form around it; nothing else is this big
    app = FastAPI(title='Kigali Eats API', docs_url='/docs' if docs_enabled else None,
                  redoc_url='/redoc' if docs_enabled else None, openapi_url='/openapi.json' if docs_enabled else None)
    app.state.body_limit = body_limit
    app.state.handover_codes = True  # pickup and delivery need a code (handover.py)
    larger_limits = {'/app/courier/apply': 3 * documents_cfg.max_bytes + 64 * 1024}  # the one form with three photos
    # the customer site's "Become a courier" card opens the courier site (None: the card is left out there)
    app.state.courier_site_url = check_site_url(courier_site_url) if courier_site_url else None
    # and its "Add your restaurant" door opens the restaurant site
    app.state.restaurant_site_url = check_site_url(restaurant_site_url, 'restaurant') if restaurant_site_url else None
    app.state.onboarding = onboarding_cfg or onboarding.load_onboarding_config()
    app.state.promos = promos_cfg or promos.load_promos_config()
    app.state.reviews = reviews_cfg or reviews.load_reviews_config()
    app.state.road_router = road_router
    app.state.push_cfg = push_cfg  # phone notifications (app/push.py); None: off, and the switch is not shown
    app.state.surface = surfaces.parse(surface)
    app.state.session_cookie = surfaces.session_cookie(surface)
    app.state.engine = engine
    audit.install(engine)  # event log lines are written when their transaction commits
    app.state.auth = auth
    app.state.clock = clock or (lambda: datetime.now(timezone.utc))
    provider = provider or SimulatedProvider()
    payments_cfg = payments_cfg or payments.load_payments_config()
    delivery_cfg = delivery_cfg or delivery.load_delivery_config()
    pricing_cfg = pricing_cfg or load_pricing_config()
    menu_cfg = menu_cfg or menu.load_menu_config()
    web_cfg = web_cfg or web_config.load_web_config()
    operations_cfg = operations_cfg or stats.load_operations_config()
    wallet_cfg = wallet_cfg or wallet.load_wallet_config()
    app.state.retention = retention_cfg or retention.load_retention_config()
    # admins change these on the Settings page (app/settings.py): the files are the starting values, and everything
    # below reads the current ones through stand-ins, so a change needs no restart
    service_cfg = service_cfg or service_hours.load_service_config()
    # the sign-in service is copied, so its limits can follow this app's settings without touching the caller's
    auth_base = auth.cfg._store.bases['auth'] if isinstance(auth.cfg, settings.Live) else auth.cfg
    app.state.settings = settings.Store(engine, {
        'pricing': pricing_cfg, 'delivery': delivery_cfg, 'operations': operations_cfg, 'payments': payments_cfg,
        'web': web_cfg, 'onboarding': app.state.onboarding, 'promos': app.state.promos, 'reviews': app.state.reviews,
        'retention': app.state.retention, 'service': service_cfg, 'auth': auth_base, 'menu': menu_cfg,
        'wallet': wallet_cfg, 'documents': documents_cfg})
    live = app.state.settings.live
    pricing_cfg, delivery_cfg, operations_cfg = live('pricing'), live('delivery'), live('operations')
    payments_cfg, web_cfg = live('payments'), live('web')
    menu_cfg, wallet_cfg, documents_cfg = live('menu'), live('wallet'), live('documents')
    app.state.onboarding, app.state.promos = live('onboarding'), live('promos')
    app.state.reviews, app.state.retention = live('reviews'), live('retention')
    app.state.service = live('service')
    auth = copy.copy(auth)
    auth.cfg = live('auth')
    app.state.auth = auth

    def ordering_closed():
        """None while new orders are taken, else the sentence customers read (app/service_hours.py)."""
        return service_hours.closed_message(app.state.service, app.state.clock(), web_cfg.utc_offset_minutes)

    app.state.ordering_closed = ordering_closed
    app.state.operations = operations_cfg
    app.state.mail = None  # an email sender (app/mail.py), or None: no email, no sign-in by email
    app.state.scanner = scanner  # a virus scanner for photos (app/scanner.py), or None for no scanning

    def now():
        return app.state.clock()

    def db():
        return engine.begin()

    def may_start_here(conn, number):
        """The staff sites only talk to accounts they serve: no text is sent to a stranger, and none is made."""
        if surfaces.creates_accounts(surface):
            return True
        role = conn.execute(order_flow.text('SELECT role FROM users WHERE phone = :p'), {'p': number}).scalar()
        return role in surfaces.sign_in_roles(surface)

    app.state.may_start_here = may_start_here  # the web sign-in asks the same question

    if surface != 'all':
        @app.middleware('http')
        async def only_this_site(request: Request, call_next):
            """The other sites' pages and routes do not exist here: a plain 404, before anything else runs."""
            if surfaces.allows(surface, request.method, request.url.path):
                return await call_next(request)
            if request.url.path.startswith('/app') and hasattr(app.state, 'error_page'):
                return app.state.error_page(request, 404, 'That page is on another Kigali Eats site.')
            return JSONResponse(status_code=404, content={'detail': 'Not found'})

    def too_large(request):
        if request.url.path.startswith('/app/') and hasattr(app.state, 'error_page'):
            return app.state.error_page(request, 413, 'That is too large to send. Photos can be at most '
                                        f'{documents.size_label(documents_cfg.max_bytes)} each: choose smaller ones.')
        return JSONResponse(status_code=413, content={'detail': 'That request is too large'})

    @app.middleware('http')
    async def limit_body(request: Request, call_next):
        """Refuse an oversized request from its Content-Length header, before any of it is read."""
        length = request.headers.get('content-length', '')
        if length.isascii() and length.isdigit() and int(length) > larger_limits.get(request.url.path, body_limit):
            return too_large(request)
        return await call_next(request)

    app.add_middleware(StreamLimit, limit=body_limit, refuse=too_large, larger=larger_limits)  # a body with no Content-Length, as it arrives

    @app.middleware('http')
    async def log_requests(request: Request, call_next):
        """One log line per request: method, route pattern, status and time. Nothing the visitor sent."""
        rid, started = audit.request_id(request.headers.get('x-request-id')), time.perf_counter()
        seen = client_ip.current.set(client_ip.from_request(request.client.host if request.client else None,
                                                             request.headers.get('x-forwarded-for'), forwarded_hops))

        def route():
            matched = request.scope.get('route')
            return getattr(matched, 'path', None) or 'unmatched'

        held = app.state.settings.begin_request()  # one set of settings for the whole request
        try:
            response = await call_next(request)
        except Exception as exc:
            audit.log_request(request.method, route(), 500, int((time.perf_counter() - started) * 1000), rid,
                              type(exc).__name__)
            raise
        finally:
            settings.Store.end_request(held)
            client_ip.current.reset(seen)
        audit.log_request(request.method, route(), response.status_code,
                          int((time.perf_counter() - started) * 1000), rid)
        response.headers['X-Request-ID'] = rid
        return response

    # registered last, so it runs first: its headers reach every response, the other guards' answers included
    @app.middleware('http')
    async def security_headers(request: Request, call_next):
        """Framing, sniffing and script rules on every response; nothing but the app's own files is cached."""
        path = request.url.path
        if '\x00' in path or '%00' in request.url.query:  # Postgres text cannot hold a NUL, so no id ever has one
            if path.startswith('/app') and hasattr(app.state, 'error_page'):
                response = app.state.error_page(request, 404, 'We could not find that page.')
            else:
                response = JSONResponse(status_code=404, content={'detail': 'Not found'})
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            if name == 'Content-Security-Policy' and path in _DOCS:
                continue
            if name == 'Content-Security-Policy' and getattr(request.state, 'dialer', False):
                value = DIALER_POLICY
            response.headers.setdefault(name, value)
        if request.url.scheme == 'https':
            response.headers.setdefault('Strict-Transport-Security', HSTS)
        if not path.startswith('/app/static/'):
            response.headers.setdefault('Cache-Control', 'no-store')
        return response

    # --- public ----------------------------------------------------------------
    @app.get('/health')
    def health():
        """For uptime checkers and Docker: 200 while this site reaches the database and, on the site that runs the
        payment sweep (admin), while the sweep has not gone quiet; 503 otherwise. The body names the part that is down,
        never an error message. A sweep that has not run yet is not down: the admin board says so instead."""
        down = {'status': 'down', 'database': 'unreachable'}
        try:
            with engine.connect() as conn:
                conn.execute(order_flow.text('SELECT 1'))
                sweep = None
                if surface in ('admin', 'all'):
                    sweep = heartbeat.status(conn, heartbeat.PAYMENT_SWEEP, now(),
                                             operations_cfg.sweep_stale_minutes)['state']
        except Exception as exc:  # any failure to reach the database
            logging.getLogger('kigali_eats.health').warning('health: database unreachable (%s)', type(exc).__name__)
            return JSONResponse(status_code=503, content=down)
        body = {'status': 'ok', 'database': 'ok'}
        if sweep is not None:
            body['sweep'] = sweep
            if sweep == 'stale':
                body['status'] = 'down'
                return JSONResponse(status_code=503, content=body)
        return body

    @app.post('/auth/request-code', status_code=202)
    def request_code(body: PhoneBody, later: BackgroundTasks):
        number, codes, copy = normalize_phone(body.phone), [], None
        with db() as conn:
            if may_start_here(conn, number):  # a stranger on a staff site gets the same answer, and no text
                copy = email_confirm.copy_address(conn, number) if app.state.mail else None
                auth.request_code(conn, number, now(), also=codes.append)
        if copy and codes:  # after the answer, so the time taken does not tell who has a confirmed address
            later.add_task(email_confirm.send_code, app.state.mail, copy.email, copy.language, codes[0])
        return {'status': 'sent'}

    @app.post('/auth/verify')
    def verify(body: VerifyBody):
        invalid = JSONResponse(status_code=401, content={'detail': 'Invalid or expired code'})
        try:
            number = normalize_phone(body.phone)
        except ValueError:
            return invalid
        with db() as conn:
            if not may_start_here(conn, number):  # never makes an account on a staff site
                return invalid
            first_time = not conn.execute(order_flow.text('SELECT 1 FROM users WHERE phone = :p'), {'p': number}).first()
            result = auth.verify_code(conn, number, body.code, now())
            role = None
            if result.ok:
                role = conn.execute(order_flow.text('SELECT role FROM users WHERE id = :i'),
                                    {'i': result.user_id}).scalar()
        if not result.ok:  # returned, not raised: the wrong-code counter must be committed
            status = 429 if result.reason == 'locked' else 401
            detail = 'Too many wrong codes. Try again later.' if status == 429 else 'Invalid or expired code'
            return JSONResponse(status_code=status, content={'detail': detail})
        allowed = surfaces.sign_in_roles(surface)
        if allowed is not None and role not in allowed:  # the right code, but the account belongs on another site
            with db() as conn:
                auth.revoke_token(conn, result.token, now())
            return JSONResponse(status_code=403, content={'detail': 'This account cannot sign in here.'})
        answer = {'token': result.token, 'user_id': result.user_id, 'role': role}
        if first_time and role == 'customer' and surface in ('all', 'customer'):
            # lets the customer app open the website's one-time setup screen, as the website's own sign-in does
            answer['start'] = auth.sign_claims('start', result.user_id, now(), web_routes.START_SECONDS)
        return answer

    # --- any signed-in user ---------------------------------------------------------
    @app.post('/auth/device', status_code=204)
    def register_device(body: DeviceIn, request: Request, user: dict = Depends(roles(*ALL_ROLES))):
        """One of our apps says where this phone can be reached, for as long as this session lasts."""
        jti, expires = app.state.auth.session(_bearer(request))
        with db() as conn:
            push.register_device(conn, user['id'], body.token, body.platform, jti, expires)

    @app.post('/auth/sign-out')
    def sign_out(request: Request, user: dict = Depends(roles(*ALL_ROLES))):
        """End this session. The token stops working on every device that holds a copy."""
        with db() as conn:
            app.state.auth.revoke_token(conn, _bearer(request), now())
        return {'signed_out': True}

    @app.post('/auth/sign-out-everywhere')
    def sign_out_everywhere(user: dict = Depends(roles(*ALL_ROLES))):
        """End every session of this person, on every device, this one included."""
        with db() as conn:
            app.state.auth.sign_out_everywhere(conn, user['id'], now())
        return {'signed_out_everywhere': True}

    @app.post('/me/start', status_code=204)
    def start_details(body: StartIn, user: dict = Depends(roles('customer'))):
        """The customer app's Register screen: the name and email typed before the code, for the new account."""
        if app.state.auth.read_claims(body.start, 'start', user['id'], now()) is None:
            raise HTTPException(403, 'Change your details from Personal info.')
        with db() as conn:
            stored = profile.load(conn, user['id'])
            values, errors = profile.clean_details(
                {'full_name': body.full_name, 'email': body.email, 'date_of_birth': '', 'gender': '',
                 'phone': stored['phone']}, now().date())
            if errors:
                raise HTTPException(400, ' '.join(errors.values()))
            if values['full_name'] or values['email']:
                profile.save(conn, user['id'], values, now())

    @app.get('/me')
    def me(user: dict = Depends(roles(*ALL_ROLES))):
        return user

    @app.get('/orders/{order_id}')
    def read_order(order_id: str, user: dict = Depends(roles(*ALL_ROLES))):
        with db() as conn:
            return order_flow.get_order(conn, user['id'], order_id)

    # --- customer ----------------------------------------------------------------------
    @app.get('/restaurants')
    def nearby_restaurants(lat: float, lng: float, user: dict = Depends(roles('customer'))):
        with db() as conn:
            rows = quoting.list_nearby(conn, lat, lng, pricing_cfg, delivery_cfg, app.state.road_router)
            rated = reviews.summaries(conn, [r['id'] for r in rows], app.state.reviews)
        # rating_tenths stays None until the restaurant has enough ratings (config/reviews.json)
        return [dict(r, rating_tenths=rated[r['id']]['rating_tenths'], review_count=rated[r['id']]['review_count'])
                for r in rows]

    @app.get('/restaurants/{restaurant_id}/reviews')
    def restaurant_reviews(restaurant_id: str, user: dict = Depends(roles('customer'))):
        """The rating and the newest public comments, first names only."""
        with db() as conn:
            return reviews.for_restaurant(conn, restaurant_id, app.state.reviews)

    @app.get('/restaurants/{restaurant_id}/menu')
    def restaurant_menu(restaurant_id: str, user: dict = Depends(roles('customer'))):
        with db() as conn:
            return quoting.menu(conn, restaurant_id)

    def cart(body):
        return [{'item_id': i.item_id, 'quantity': i.quantity} for i in body.items]

    @app.post('/quotes')
    def make_quote(body: QuoteBody, user: dict = Depends(roles('customer'))):
        with db() as conn:
            return quoting.quote(conn, body.restaurant_id, cart(body), body.lat, body.lng, body.tip_rwf,
                                 pricing_cfg, delivery_cfg, app.state.road_router, promo_code=body.promo_code,
                                 customer_id=user['id'], now=now())

    @app.post('/orders')
    def create_order(body: OrderBody, response: Response, user: dict = Depends(roles('customer')),
                     idempotency_key: str | None = Header(default=None)):
        if idempotency_key is None:
            raise ValueError('Idempotency-Key header is required')
        with db() as conn:
            distance, method = quoting.restaurant_distance(conn, body.restaurant_id, body.lat, body.lng, delivery_cfg,
                                                           app.state.road_router)
            result = payments.place_and_pay(
                conn, provider, user['id'], body.restaurant_id, cart(body), body.address, distance,
                body.tip_rwf, idempotency_key, pricing_cfg, body.payer_phone, now(),
                dropoff=(body.lat, body.lng), min_order_rwf=delivery_cfg.min_order_rwf,
                max_tip_rwf=delivery_cfg.max_tip_rwf, distance_method=method, promo_code=body.promo_code,
                closed=ordering_closed(), quoted_total_rwf=body.quoted_total_rwf)
            payment = result['payment']
            view = order_flow.get_order(conn, user['id'], result['order']['id'])
        response.status_code = 201 if payment['created'] else 200
        return {'order': view, 'payment': payment}

    @app.get('/orders')
    def my_orders(user: dict = Depends(roles('customer'))):
        with db() as conn:
            return order_flow.list_customer_orders(conn, user['id'])

    @app.post('/orders/{order_id}/cancel')
    def cancel_order(order_id: str, user: dict = Depends(roles('customer'))):
        with db() as conn:
            return order_flow.move_order(conn, user['id'], order_id, 'cancelled')

    def inbox_routes(prefix, role):
        @app.get(f'{prefix}/notifications', name=f'{role}_notifications')
        def list_notifications(user: dict = Depends(roles(role))):
            with db() as conn:
                return {'unread': notifications.unread_count(conn, user['id']),
                        'notifications': notifications.listed(conn, user['id'])}

        @app.post(f'{prefix}/notifications/read', status_code=204, name=f'{role}_notifications_read')
        def read_notifications(user: dict = Depends(roles(role))):
            with db() as conn:
                notifications.mark_read(conn, user['id'])
            return Response(status_code=204)

    for prefix, role in (('', 'customer'), ('/restaurant', 'restaurant'), ('/courier', 'courier')):
        inbox_routes(prefix, role)

    @app.post('/orders/{order_id}/reorder')
    def reorder_order(order_id: str, user: dict = Depends(roles('customer'))):
        """The past order's dishes still on sale, at today's prices, for the app to put in its cart."""
        with db() as conn:
            return reorder.again(conn, user['id'], order_id)

    @app.get('/favourites')
    def my_favourites(user: dict = Depends(roles('customer'))):
        with db() as conn:
            return {'restaurants': favourites.listed(conn, user['id'])}

    @app.put('/favourites/{restaurant_id}', status_code=204)
    def add_favourite(restaurant_id: str, user: dict = Depends(roles('customer'))):
        with db() as conn:
            favourites.add(conn, user['id'], restaurant_id)
        return Response(status_code=204)

    @app.delete('/favourites/{restaurant_id}', status_code=204)
    def remove_favourite(restaurant_id: str, user: dict = Depends(roles('customer'))):
        with db() as conn:
            favourites.remove(conn, user['id'], restaurant_id)
        return Response(status_code=204)

    @app.post('/orders/{order_id}/pay')
    def pay_order(order_id: str, body: PayBody, user: dict = Depends(roles('customer'))):
        with db() as conn:
            return payments.start_payment(conn, provider, user['id'], order_id, body.payer_phone, now())

    # --- restaurant --------------------------------------------------------------------
    @app.get('/restaurant/orders')
    def restaurant_orders(status: str | None = None, user: dict = Depends(roles('restaurant'))):
        with db() as conn:
            return order_flow.list_restaurant_orders(conn, user['id'], status)

    def restaurant_move(path, target):
        @app.post(f'/restaurant/orders/{{order_id}}/{path}', name=f'restaurant_{path}')
        def move(order_id: str, user: dict = Depends(roles('restaurant'))):
            with db() as conn:
                view = order_flow.move_order(conn, user['id'], order_id, target)
                if target == 'ready':
                    order_flow.tell_couriers(conn, order_id, now(), operations_cfg.offer_radius_m)
                return view

    for path, target in (('accept', 'accepted'), ('reject', 'cancelled'),
                         ('preparing', 'preparing'), ('ready', 'ready')):
        restaurant_move(path, target)

    @app.patch('/restaurants/{restaurant_id}/location')
    def set_restaurant_location(restaurant_id: str, body: LocationBody,
                                user: dict = Depends(roles('restaurant'))):
        with db() as conn:
            return restaurants.set_location(conn, user['id'], restaurant_id, body.lat, body.lng)

    @app.get('/restaurant/earnings')
    def restaurant_earnings(user: dict = Depends(roles('restaurant'))):
        with db() as conn:
            return earnings.restaurant_earnings(conn, user['id'])

    @app.get('/restaurant/menu')
    def owner_menu(user: dict = Depends(roles('restaurant'))):
        with db() as conn:
            dishes = menu.list_owner_menu(conn, user['id'])
            uploaded = dish_photos.ids_for(conn, [d['id'] for d in dishes])
        return [dict(d, photo_url=dish_photos.url(uploaded[d['id']]) if d['id'] in uploaded else None) for d in dishes]

    @app.post('/restaurant/menu/{item_id}/photo', status_code=201)
    async def upload_menu_photo(item_id: str, file: UploadFile = File(...), user: dict = Depends(roles('restaurant'))):
        data = await file.read(menu_cfg.photo_max_bytes + 1)  # one byte over is enough to know it is too big
        with db() as conn:
            return dish_photos.set_photo(conn, user['id'], item_id, data, now(), menu_cfg.photo_max_bytes,
                                         scanner=app.state.scanner, max_side=menu_cfg.photo_max_side_px,
                                         quality=menu_cfg.photo_quality)

    @app.post('/restaurant/menu', status_code=201)
    def add_menu_item(body: NewDishBody, user: dict = Depends(roles('restaurant'))):
        with db() as conn:
            return menu.add_item(conn, user['id'], body.restaurant_id, menu_cfg, body.name, body.price_rwf,
                                 body.category, body.description, ', '.join(body.ingredients))

    @app.patch('/restaurant/menu/{item_id}')
    def edit_menu_item(item_id: str, body: MenuEditBody, user: dict = Depends(roles('restaurant'))):
        with db() as conn:
            return menu.update_item(conn, user['id'], item_id, menu_cfg, body.price_rwf, body.available)

    # --- courier -----------------------------------------------------------------------
    @app.get('/courier/kyc')
    def read_kyc(user: dict = Depends(roles('customer', 'courier'))):
        with db() as conn:
            application = kyc.get_application(conn, user['id'])
        if application is None:
            raise HTTPException(404, 'No application yet')
        return application

    @app.post('/courier/kyc', status_code=201)
    def submit_kyc(body: KycBody, user: dict = Depends(roles('customer'))):
        with db() as conn:
            return kyc.submit_application(conn, user['id'], body.full_name, body.vehicle,
                                          body.payout_phone, body.documents, now(), require_uploads=True)

    @app.post('/courier/documents/{kind}', status_code=201)
    async def upload_document(kind: str, file: UploadFile = File(...), user: dict = Depends(roles('customer'))):
        data = await file.read(documents_cfg.max_bytes + 1)  # one byte over is enough to know it is too big
        with db() as conn:
            return documents.store_upload(conn, documents_cfg, user['id'], kind, data, now(), scanner=app.state.scanner)

    @app.get('/courier/online')
    def courier_online_state(user: dict = Depends(roles('courier'))):
        """Whether this courier is online now and may go online: the native app shows its switch from this."""
        with db() as conn:
            row = conn.execute(order_flow.text(
                'SELECT status, online, EXISTS(SELECT 1 FROM orders o WHERE o.courier_id = c.user_id '
                "AND o.status IN ('ready', 'picked_up')) AS on_delivery FROM couriers c WHERE user_id = :i"),
                {'i': user['id']}).one_or_none()
        if row is None:
            raise HTTPException(403, 'Only couriers have an online state')
        return {'online': bool(row.online), 'may_go_online': kyc.may_take_offers(row.status), 'status': row.status,
                'on_delivery': bool(row.on_delivery)}

    @app.patch('/courier/online')
    def courier_online(body: OnlineBody, user: dict = Depends(roles('courier'))):
        with db() as conn:
            return availability.set_online(conn, user['id'], body.online, now())

    @app.post('/courier/position')
    def courier_position(body: PositionBody, user: dict = Depends(roles('courier'))):
        """The courier app sends where it is while online or on a delivery. Offers go first to couriers near the
        restaurant, so a courier who never sends one only sees orders once they are open to everyone."""
        try:
            with db() as conn:
                courier_tracking.record_position(conn, user['id'], body.lat, body.lng, body.accuracy_m, now())
        except ValueError:
            raise HTTPException(400, 'That is not a valid location.')
        except courier_tracking.NotSharing:
            raise HTTPException(409, 'You are offline, so your location is not shared.')
        return {'ok': True}

    @app.get('/courier/offers')
    def offers(user: dict = Depends(roles('courier'))):
        with db() as conn:
            return kyc.list_offers(conn, user['id'], now(), operations_cfg.offer_radius_m,
                                   operations_cfg.no_courier_minutes)

    @app.get('/courier/earnings')
    def courier_earnings(user: dict = Depends(roles('courier'))):
        with db() as conn:
            return earnings.courier_earnings(conn, user['id'], now(), web_cfg.utc_offset_minutes)

    @app.post('/courier/offers/{order_id}/accept')
    def accept_offer(order_id: str, user: dict = Depends(roles('courier'))):
        with db() as conn:
            claim_order(conn, user['id'], order_id, now(), operations_cfg.offer_radius_m, operations_cfg.no_courier_minutes)
            return order_flow.get_order(conn, user['id'], order_id)

    def courier_move(path, target):
        @app.post(f'/courier/orders/{{order_id}}/{path}', name=f'courier_{target}')
        def move(order_id: str, body: HandoverBody | None = None, user: dict = Depends(roles('courier'))):
            refused = None
            with db() as conn:  # a refused code leaves the block normally, so the wrong try is kept
                try:
                    return order_flow.move_order(conn, user['id'], order_id, target, code=body.code if body else None,
                                                 require_code=app.state.handover_codes)
                except handover.CodeRefused as exc:
                    refused = exc
            raise HTTPException(429 if refused.locked else 400, str(refused))

    courier_move('picked-up', 'picked_up')
    courier_move('delivered', 'delivered')

    # --- admin -------------------------------------------------------------------------
    @app.get('/admin/couriers')
    def courier_queue(status: str | None = None, user: dict = Depends(roles('admin'))):
        with db() as conn:
            return kyc.list_applications(conn, user['id'], status)

    def admin_decision(path, function):
        @app.post(f'/admin/couriers/{{courier_id}}/{path}', name=f'admin_{path}')
        def decide(courier_id: str, body: ReasonBody | None = None, user: dict = Depends(roles('admin'))):
            with db() as conn:
                return function(conn, user['id'], courier_id, body.reason if body else None, now())

    @app.get('/admin/couriers/{courier_id}/documents/{kind}')
    def applicant_document(courier_id: str, kind: str, user: dict = Depends(roles('admin'))):
        with db() as conn:
            found = documents.read_application_document(conn, user['id'], courier_id, kind)
        if found is None:
            raise HTTPException(404, 'No such document')
        return Response(found['data'], media_type=found['content_type'], headers=documents.SAFE_HEADERS)

    for path, function in (('approve', kyc.approve_courier), ('reject', kyc.reject_courier),
                           ('suspend', kyc.suspend_courier), ('reinstate', kyc.reinstate_courier)):
        admin_decision(path, function)

    @app.get('/admin/reconciliation')
    def reconciliation(since: datetime | None = None, user: dict = Depends(roles('admin'))):
        with db() as conn:
            return reconciliation_report(conn, now(), payments_cfg, since)

    @app.get('/admin/auth-events')
    def auth_events(phone: str | None = None, event: str | None = None, before_id: int | None = None,
                    ip: str | None = None,
                    limit: int = Query(100, ge=1, le=auth_trail.MAX_LIMIT), user: dict = Depends(roles('admin'))):
        """The sign-in trail, newest first. Admin only: it holds phone numbers."""
        with db() as conn:
            return auth_trail.list_auth_events(conn, user['id'], phone, event, before_id, limit, ip)

    @app.get('/admin/stats')
    def admin_stats(user: dict = Depends(roles('admin'))):
        with db() as conn:
            report = stats.admin_stats(conn, user['id'], now(), operations_cfg, payments_cfg)
        report['scanner'] = {'state': scanning.status(app.state.scanner)}  # after the connection is released
        return report

    # --- payouts ---------------------------------------------------------------
    @app.get('/admin/payouts')
    def payout_balances(user: dict = Depends(roles('admin'))):
        with db() as conn:
            return payouts.balances(conn, user['id'])

    @app.post('/admin/payouts/{kind}/{payee_id}', status_code=201)
    def send_payout(kind: str, payee_id: str, user: dict = Depends(roles('admin'))):
        if kind not in payouts.KINDS:
            raise HTTPException(404, 'Not found')
        with db() as conn:
            return payouts.pay(conn, provider, user['id'], kind, payee_id, now())

    @app.get('/restaurant/payouts')
    def restaurant_payouts(user: dict = Depends(roles('restaurant'))):
        with db() as conn:
            return payouts.restaurant_statement(conn, user['id'])

    @app.get('/courier/payouts')
    def courier_payouts(user: dict = Depends(roles('courier'))):
        with db() as conn:
            return payouts.courier_statement(conn, user['id'])

    # --- test-only ---------------------------------------------------------------------
    if simulated_payments:
        @app.post('/payments/simulated/{payment_id}/outcome')
        def force_outcome(payment_id: str, body: OutcomeBody, user: dict = Depends(roles('admin'))):
            with db() as conn:
                return payments.apply_outcome(conn, payment_id, _OUTCOMES[body.outcome], now())

    # --- customer web screens (under /app) ---------------------------------------------
    web_routes.mount(app, provider=provider, pricing_cfg=pricing_cfg, delivery_cfg=delivery_cfg,
                     web_cfg=web_cfg, menu_cfg=menu_cfg,
                     simulated_payments=simulated_payments, documents_cfg=documents_cfg,
                     operations_cfg=operations_cfg, payments_cfg=payments_cfg, wallet_cfg=wallet_cfg)

    # --- errors -> HTTP ----------------------------------------------------------------
    def problem(status):
        def handler(request, exc):
            return JSONResponse(status_code=status, content={'detail': str(exc) or 'Request refused'})
        return handler

    app.add_exception_handler(ValueError, problem(400))
    app.add_exception_handler(DataError, nul_guard.handler)  # a NUL character in typed text: bad input, not a fault
    app.add_exception_handler(promos.PromoError, problem(422))
    app.add_exception_handler(payouts.PayoutStateError, problem(409))
    app.add_exception_handler(payouts.PayeeNotFound, problem(404))
    app.add_exception_handler(onboarding.ApplicationStateError, problem(409))
    app.add_exception_handler(onboarding.ApplicationNotFound, problem(404))
    app.add_exception_handler(documents.UploadTooLarge, problem(413))
    app.add_exception_handler(documents.UnsupportedType, problem(415))
    app.add_exception_handler(documents.VirusFound, problem(422))
    app.add_exception_handler(documents.ScanFailed, problem(503))
    app.add_exception_handler(sms.SmsError, problem(503))
    app.add_exception_handler(ItemUnavailable, problem(409))
    app.add_exception_handler(PriceChanged, problem(409))
    app.add_exception_handler(BelowMinimumOrder, problem(422))
    app.add_exception_handler(service_hours.OrderingClosed, problem(409))
    app.add_exception_handler(delivery.OutOfDeliveryRange, problem(422))
    app.add_exception_handler(quoting.RestaurantNotFound, problem(404))
    app.add_exception_handler(restaurants.RestaurantNotYours, problem(404))
    app.add_exception_handler(menu.MenuItemNotFound, problem(404))
    app.add_exception_handler(InvalidTransition, problem(409))
    app.add_exception_handler(kyc.KycStateError, problem(409))
    app.add_exception_handler(kyc.ApplicationNotFound, problem(404))
    app.add_exception_handler(payments.PaymentStateError, problem(409))
    app.add_exception_handler(ProviderError, problem(502))
    app.add_exception_handler(ClaimUnavailable, problem(409))
    app.add_exception_handler(PermissionError, problem(403))
    app.add_exception_handler(order_flow.OrderNotFound, problem(404))
    app.add_exception_handler(reorder.OrderNotFound, problem(404))
    app.add_exception_handler(reorder.NotFinished, problem(409))
    app.add_exception_handler(reorder.NothingAvailable, problem(409))
    app.add_exception_handler(favourites.RestaurantNotFound, problem(404))
    app.add_exception_handler(favourites.TooManyFavourites,
                              problem(409))
    app.add_exception_handler(RateLimited, problem(429))
    app.add_exception_handler(PhoneLocked, problem(429))
    app.add_exception_handler(AuthError, problem(401))
    return app
