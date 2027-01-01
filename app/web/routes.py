"""The customer, restaurant and courier screens (design-mockups/ boards C01-C13, R01-R03, K01-K07).

Every page is under /app. Pages are signed in with an HttpOnly cookie holding the same
signed token the API uses; the role is read from the database on every request.
A signed-out visitor is sent to the sign-in page, a signed-in non-customer gets a
403 page, and a POST from another site is refused.

Two small cookies hold state the server does not store:
- ke_cart: {"r": restaurant id, "i": {item id: quantity}}. Never prices. Every price on
  every page is looked up again from the menu, so editing the cookie changes nothing
  but what is in the basket.
- ke_loc: the customer's pin and a label. It is checked with the same rules as the API.

Not shown, because the backend has nothing behind it yet: promo banner, cuisine and prep
time, search, dish options and notes, courier name/phone/delivery code/live map, ratings,
saved addresses, language, service fee.
"""
import json
import re
import uuid
from datetime import timedelta
from urllib.parse import quote, unquote, urlencode, urlparse

from fastapi import BackgroundTasks, Depends, File, Form, Request, UploadFile
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pathlib import Path

from app import scanner as scanning, refunds
from app import email_confirm, mail, profile
from app import handover
from app import surfaces
from app import tracking as courier_tracking
from app import admin_search, push, dish_photos, favourites, notifications, onboarding, payouts, promos, reorder, reviews, settings
from app import service_hours
from app import addresses, auth_trail, i18n, availability, delivery, discovery, dish_details, documents, earnings, kyc, menu, order_flow, placement, quoting, restaurants, sms, stats, wallet
from app.claims import ClaimUnavailable, CourierBusy, CourierOffline, NotOffered, claim_order
from app.auth import AuthError, PhoneLocked, RateLimited, normalize_phone, text
from app.orders import InvalidTransition, RoleNotAllowed
from app.payments import service as payments
from app.placement import BelowMinimumOrder, ItemUnavailable, PriceChanged
from app.web import charts
from app.web import format as fmt
from app.web import more

HERE = Path(__file__).resolve().parent
CART_COOKIE, LOCATION_COOKIE = 'ke_cart', 'ke_loc'
WALLET_LOCKED = 'Too many wrong PINs. Try again later, or reset your PIN with a text-message code.'
LOCATION_COOKIE_DAYS = 30
MAX_QUANTITY = 20
MAX_TIP_DIGITS = 8
IN_APP_AGENT = 'KigaliEatsCourierApp/'  # what the native courier app adds to its user agent
SOLD_OUT_MESSAGE = 'A dish in your cart sold out. Go back to your cart to review it.'
PINNED = 'Pinned location'
TRANSLATED_DOORS = ('welcome.html', 'sign_in.html', 'code.html', 'location.html', 'error.html', 'dish.html',
                    'sign_in_email.html', 'start.html', 'privacy_fr.html')  # no tab bar
START_COOKIE, START_SECONDS = 'ke_start', 900
MAP_WAITING = 'Your courier appears here once they pick up your order.'
MAP_ON_THE_WAY = 'Your courier is on the way. The map updates by itself.'
LOCATION_NUMBER = re.compile(r'-?[0-9]{1,3}(\.[0-9]{1,12})?')  # a latitude or longitude as a phone sends it
LOCATION_WHOLE = re.compile(r'[0-9]{1,6}')

# What each order status means on the tracking screen (board C10): the step it is on.
STEPS = ('Order placed', 'Restaurant accepted', 'Being prepared', 'On the way', 'Delivered')
BOARD_STATUS_LABEL = {'placed': 'Placed', 'accepted': 'Accepted', 'preparing': 'Preparing', 'ready': 'Ready',
                      'picked_up': 'On the way', 'delivered': 'Delivered', 'cancelled': 'Cancelled'}
AUTH_EVENT_LABEL = {
    'code_requested': 'Code requested', 'code_request_blocked': 'Code request refused: number locked',
    'code_request_limited': 'Code request refused: too many codes', 'wrong_code': 'Wrong code',
    'locked_out': 'Number locked after wrong codes', 'sign_in_blocked': 'Sign-in refused: number locked',
    'code_rejected': 'Code expired or already used', 'signed_in': 'Signed in', 'signed_out': 'Signed out',
    'signed_out_everywhere': 'Signed out everywhere', 'code_confirmed': 'Code confirmed (not a sign-in)',
    'profile_updated': 'Profile updated', 'phone_changed': 'Phone number changed',
    'account_deleted': 'Account deleted'}
ALERT_LABEL = {'no_courier': 'Searching for a courier', 'restaurant_slow': 'Restaurant slow to accept',
               'late': 'Running late'}
STEP_OF = {'placed': 1, 'accepted': 2, 'preparing': 3, 'ready': 3, 'picked_up': 4, 'delivered': 5}
STATUS_LABEL = {'placed': 'Order placed', 'accepted': 'Restaurant accepted', 'preparing': 'Being prepared',
                'ready': 'Being prepared', 'picked_up': 'On the way', 'delivered': 'Delivered',
                'cancelled': 'Cancelled'}
FINISHED = ('delivered', 'cancelled')
KYC_TABS = {'pending': 'Pending', 'approved': 'Approved', 'suspended': 'Suspended', 'rejected': 'Rejected'}
RESTAURANT_TABS = {'pending': 'Pending', 'approved': 'Approved', 'rejected': 'Rejected'}
PAYOUT_LABEL = {'pending': 'On its way', 'paid': 'Paid', 'failed': 'Failed'}
DOCUMENT_LABEL = {'id': 'National ID photo', 'selfie': 'Selfie', 'licence': 'Driving licence'}
PHOTO_NAME = {'id': 'national ID', 'selfie': 'face (a selfie)', 'licence': 'driving licence'}
VEHICLE_LABEL = {'motorbike': 'Motorbike', 'bicycle': 'Bicycle', 'on_foot': 'On foot'}


class Prefixed:
    """Registers routes straight on the app under a prefix, hidden from the API docs.
    (Routes stay flat in app.routes, so the route-table tests can list them.)"""

    def __init__(self, app, prefix):
        self.app, self.prefix = app, prefix

    def get(self, path, **kw):
        return self.app.get(self.prefix + path, include_in_schema=False, **kw)

    def post(self, path, **kw):
        return self.app.post(self.prefix + path, include_in_schema=False, **kw)


class WebRedirect(Exception):
    def __init__(self, to):
        self.to = to


class WebError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def web_roles(*allowed):
    """Cookie sign-in plus a role check. Like api.roles(), but sends visitors to the sign-in page."""
    allowed = frozenset(allowed)

    def guard(request: Request) -> dict:
        state = request.app.state
        token = request.cookies.get(state.session_cookie)  # each site keeps its own sign-in (app/surfaces.py)
        if not token:
            raise WebRedirect('/app/sign-in')
        try:
            with state.engine.begin() as conn:
                user = state.auth.authenticate(conn, token, state.clock())
        except AuthError:
            raise WebRedirect('/app/sign-in')
        if user['role'] not in allowed:
            raise WebError(403, f'These screens are for {" or ".join(sorted(allowed))} accounts.')
        return user

    guard.allowed_roles = allowed
    return guard


def same_origin(request: Request):
    """Refuse a POST that a page on another site sent for the visitor."""
    origin = request.headers.get('origin')
    if origin is not None and urlparse(origin).netloc != request.headers.get('host'):
        raise WebError(403, 'That request came from another site, so it was refused.')


customer = web_roles('customer')
restaurant = web_roles('restaurant')
courier = web_roles('courier')
admin = web_roles('admin')
applicant = web_roles('customer', 'courier')


# --- cookies ---------------------------------------------------------------------------------------
def read_cart(request):
    """{'r': restaurant id or None, 'i': {item id: quantity}}, with anything odd dropped."""
    empty = {'r': None, 'i': {}}
    raw = request.cookies.get(CART_COOKIE)
    try:
        data = json.loads(unquote(raw))
        restaurant, items = data['r'], data['i']
        if not isinstance(restaurant, str) or not isinstance(items, dict):
            return empty
    except Exception:
        return empty
    clean = {k: v for k, v in items.items() if isinstance(k, str) and type(v) is int and 1 <= v <= MAX_QUANTITY}
    return {'r': restaurant, 'i': clean} if clean else empty


def cart_items(cart):
    return [{'item_id': k, 'quantity': v} for k, v in sorted(cart['i'].items())]


def without_sold_out(priced, cart):
    """(cart, names): the cart minus every dish the menu now marks sold out, and what was removed."""
    gone = [line for line in priced['lines'] if not line['available']]
    if not gone:
        return cart, []
    drop = {line['item_id'] for line in gone}
    return {'r': cart['r'], 'i': {k: v for k, v in cart['i'].items() if k not in drop}}, [l['name'] for l in gone]


def write_cart(request, response, cart):
    if cart['i']:
        value = quote(json.dumps({'r': cart['r'], 'i': cart['i']}, separators=(',', ':')), safe='')
        response.set_cookie(CART_COOKIE, value, httponly=True, samesite='lax',
                            secure=request.url.scheme == 'https', max_age=7 * 86400)
    else:
        response.delete_cookie(CART_COOKIE)


HOME_SORTS = {'all': 'All', 'near': 'Nearest', 'top': 'Top rated', 'fee': 'Lowest fee', 'fav': 'Favourites'}
# where the favourite button may send the customer back to: a page of this site, never another address
SAFE_NEXT = re.compile(r'^/app/[A-Za-z0-9_\-/?=&.%+]*$')

# Stand-in pictures for the restaurant cards on Home: the app holds no photo of any restaurant yet, so a stable
# food photo is picked from the ones in static/food. They are decorative (alt=""), never presented as the restaurant's own.
STAND_IN_PHOTOS = ('promo-skewers.jpg', 'promo-shrimp-rice.jpg', 'dish-salmon.jpg', 'dish-squid.jpg', 'dish-pizza.jpg')


def stand_in_photo(restaurant_id):
    present = [n for n in STAND_IN_PHOTOS if (HERE / 'static' / 'food' / n).is_file()]
    if not present:
        return None
    return present[sum(restaurant_id.encode('utf-8')) % len(present)]


# Photos that really show the dish are matched by words in its name. Any other dish gets no photo, so its lettered
# tile shows instead: a picture of different food would tell the customer the wrong thing about what they order.
DISH_PHOTOS = (('brochette', 'promo-skewers.jpg'), ('skewer', 'promo-skewers.jpg'), ('kebab', 'promo-skewers.jpg'),
               ('pizza', 'dish-pizza.jpg'), ('salmon', 'dish-salmon.jpg'), ('squid', 'dish-squid.jpg'),
               ('calamari', 'dish-squid.jpg'), ('soup', 'dish-shrimp-soup.jpg'), ('spaghetti', 'dish-spaghetti.jpg'),
               ('burger', 'hero-burger.jpg'))
INGREDIENT_PHOTOS = (('lettuce', 'ing-lettuce.jpg'), ('onion', 'ing-onion.jpg'), ('cheese', 'ing-cheese.jpg'),
                     ('chicken', 'ing-chicken.jpg'), ('tomato', 'ing-tomato.jpg'))


def _food_file(name):
    return name if (HERE / 'static' / 'food' / name).is_file() else None


def dish_photo(name, item_id, uploaded=None):
    """(address, alt) of a dish's photo: the one its restaurant uploaded, else one matched by its name, else
    (None, '') so its lettered tile shows. `uploaded` is {item_id: photo id} from dish_photos.ids_for."""
    if uploaded and uploaded.get(item_id):
        return dish_photos.url(uploaded[item_id]), name
    lowered = name.casefold()
    for word, file in DISH_PHOTOS:
        if word in lowered and _food_file(file):
            return f'/app/static/food/{file}', name
    return None, ''  # no photo of this dish: its lettered tile, never a picture of another dish


def order_title(items):
    """What an order row leads with: the dishes, not an id. 'Isombe, Brochettes', or 'A, B + 2 more'."""
    names = [i['name'] for i in items]
    if not names:
        return 'Order'
    if len(names) <= 2:
        return ', '.join(names)
    return f"{', '.join(names[:2])} + {len(names) - 2} more"


def ingredient_photo(name):
    lowered = name.casefold()
    for word, file in INGREDIENT_PHOTOS:
        if word in lowered and _food_file(file):
            return file
    return None


def read_location(request):
    """(lat, lng, label) or None."""
    raw = request.cookies.get(LOCATION_COOKIE)
    try:
        lat, lng, label = unquote(raw).split('|', 2)
        lat, lng = delivery.check_point(float(lat), float(lng))
    except Exception:
        return None
    return lat, lng, (label.strip()[:60] or PINNED)


def write_location(request, response, lat, lng, label):
    response.set_cookie(LOCATION_COOKIE, quote(f'{lat}|{lng}|{label}', safe=''), httponly=True, samesite='lax',
                        secure=request.url.scheme == 'https', max_age=LOCATION_COOKIE_DAYS * 86400)


def choose_point(areas, area, lat, lng):
    """((lat, lng), label) from a chosen area or a shared pin. Raises ValueError with a message to show."""
    if area not in (None, ''):
        if not (area.isascii() and area.isdigit()) or int(area) >= len(areas):
            raise ValueError('Choose one of the listed areas.')
        chosen = areas[int(area)]
        return (chosen.lat, chosen.lng), chosen.name
    if lat not in (None, '') and lng not in (None, ''):
        try:
            return delivery.check_point(float(lat), float(lng)), PINNED
        except ValueError:
            raise ValueError('That location is not valid. Choose an area or try again.')
    raise ValueError('Choose an area or share your current location.')


def parse_tip(raw, max_tip_rwf):
    """(tip, error). Digits only, so '-5', '1.5' and 'abc' are errors, not guesses. Never above max_tip_rwf."""
    raw = (raw or '0').strip() or '0'
    if not (raw.isascii() and raw.isdigit()) or len(raw) > MAX_TIP_DIGITS:
        return 0, 'Enter the tip as a whole number of RWF, for example 500.'
    if int(raw) > max_tip_rwf:
        return 0, f'The tip can be at most {fmt.rwf(max_tip_rwf)}.'
    return int(raw), None


FONT_CACHE_DAYS = 30


class RevalidatedStaticFiles(StaticFiles):
    """Static files that browsers re-check on every use (cheap: an unchanged file answers 304 from its ETag).
    Without this a browser guesses how long to keep the stylesheet and can show old styles after an update.
    The font files are the one exception: they are big, never change, and are kept for 30 days. Their names carry no
    version, so a font that is ever replaced must get a new file name, or visitors keep the old one for 30 days."""

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        is_font = Path(full_path).suffix == '.woff2'
        response.headers['Cache-Control'] = (f'public, max-age={FONT_CACHE_DAYS * 86400}' if is_font else 'no-cache')
        return response


def mount(app, *, provider, pricing_cfg, delivery_cfg, web_cfg, menu_cfg, simulated_payments, documents_cfg,
          operations_cfg, payments_cfg, wallet_cfg):
    def language_context(request):  # every page can say t('phrase') in the visitor's language (cookie ke_lang)
        lang = i18n.normalize(request.cookies.get(i18n.COOKIE))
        return {'lang': lang, 't': i18n.translator(lang),
                'tr': i18n.phrases(lang), 'dates': i18n.date_words(lang), 'surface': surface,
                'home': surfaces.home(surface), 'courier_door': courier_door(), 'restaurant_door': restaurant_door()}

    def restaurant_door():
        """Where "Add your restaurant" leads: the application here, or the restaurant site's sign-in; None for no link."""
        if surface == 'all':
            return '/app/restaurant/apply'
        if surface == 'customer' and app.state.restaurant_site_url:
            return f'{app.state.restaurant_site_url}/app/sign-in'
        return None

    def courier_door():
        """Where "Deliver with us" leads: the courier application here, or the courier site's sign-in. None when
        this site has no way to get there, and then the link is left out."""
        if surface == 'all':
            return '/app/courier/apply'
        if surface == 'customer' and app.state.courier_site_url:
            return f'{app.state.courier_site_url}/app/sign-in'
        return None

    templates = Jinja2Templates(directory=str(HERE / 'templates'), context_processors=[language_context])
    templates.env.filters.update(rwf=fmt.rwf, km=fmt.km, phone=fmt.phone, percent=fmt.percent)
    router = Prefixed(app, '/app')
    engine = app.state.engine
    surface, session_cookie = app.state.surface, app.state.session_cookie
    pin_secret = app.state.auth.pin_secret()

    def now():
        return app.state.clock()

    def db():
        return engine.begin()

    def uploaded_photos(item_ids):
        """{item_id: photo id} for those of these dishes whose restaurant uploaded a photo."""
        with db() as conn:
            return dish_photos.ids_for(conn, list(item_ids))

    @router.get('/dish-photos/{photo_id}')
    def dish_photo_file(photo_id: str):
        """A dish photo, for anyone: it sits on a public menu. Only dish_photos is read, never couriers' files."""
        with db() as conn:
            found = dish_photos.read_photo(conn, photo_id)
        if found is None:
            return Response(status_code=404, headers={'Cache-Control': 'no-store'})
        return Response(found['data'], media_type=found['content_type'], headers=dish_photos.SERVE_HEADERS)

    def viewer(request):
        """Who is signed in on this request, or None: only for the small counts the menus show."""
        token = request.cookies.get(session_cookie)
        if not token:
            return None
        try:
            with db() as conn:
                return app.state.auth.authenticate(conn, token, now())
        except AuthError:
            return None

    def live_order_count(user):
        """Orders still on their way to this customer: the dot on the bottom bar's Orders tab."""
        if not user or user['role'] != 'customer':
            return 0
        with db() as conn:
            return conn.execute(text("SELECT COUNT(*) FROM orders WHERE customer_id = :c "
                                     "AND status NOT IN ('delivered', 'cancelled')"), {'c': user['id']}).scalar()

    def admin_badges(user, report=None):
        """The admin sidebar's counts: courier applications waiting for a decision, live orders with an alert."""
        if not user or user['role'] != 'admin':
            return {}
        with db() as conn:
            pending = conn.execute(text("SELECT COUNT(*) FROM couriers WHERE status = 'pending'")).scalar()
            shops = onboarding.count_pending(conn)
            if report is None:
                report = stats.admin_stats(conn, user['id'], now(), operations_cfg, payments_cfg)
        return {'couriers': pending, 'restaurants': shops, 'alerts': sum(1 for o in report['live_orders'] if o['alert'])}

    def unread_for(user):
        """The number on the bell: inbox notes not read yet (customers, restaurants and couriers)."""
        if not user or user['role'] not in ('customer', 'restaurant', 'courier'):
            return 0
        with db() as conn:
            return notifications.unread_count(conn, user['id'])

    def page(request, template, status=200, **context):
        # the native courier app (courier_app/) shares the location itself and is already installed
        context.setdefault('in_app', IN_APP_AGENT in request.headers.get('user-agent', ''))
        context['translated'] = 'tab' in context or template in TRANSLATED_DOORS  # <html lang> says what is true
        me = viewer(request) if {'tab', 'ctab', 'rtab'} & set(context) else None
        if 'tab' in context:  # the customer's bottom bar: items waiting in the cart, orders still on their way
            context['cart_count'] = sum(read_cart(request)['i'].values())
            if 'nav_live' not in context:
                context['nav_live'] = live_order_count(me)
            context.setdefault('ordering_closed', app.state.ordering_closed())  # paused, or outside the hours
        if me is not None and 'unread' not in context:
            context['unread'] = unread_for(me)
        if 'atab' in context and 'badges' not in context:
            context['badges'] = admin_badges(viewer(request))
        if 'atab' in context:
            context.setdefault('ordering_closed', app.state.ordering_closed())
        # each role has its own logo (icon-<role>.*): by the pages being shown, else by the site this is
        role = 'courier' if 'ctab' in context else 'restaurant' if 'rtab' in context else 'admin' if 'atab' in context else surface
        context['logo'] = f'-{role}' if role in ('courier', 'restaurant', 'admin') else ''
        return templates.TemplateResponse(request, template, context, status_code=status)

    def local_now():
        return now() + timedelta(minutes=web_cfg.utc_offset_minutes)

    def first_name(full):
        return ((full or '').strip().split(' ') or [''])[0] or None

    def go(to, request=None, cart=None):
        response = RedirectResponse(to, status_code=303)
        if cart is not None:
            write_cart(request, response, cart)
        return response

    def error_page(request, status, message):
        context = {'message': message}
        if surface == 'all':  # one address for every role: "home" depends on who is looking
            user = viewer(request)
            if user and user['role'] in ('admin', 'restaurant', 'courier'):
                context['my_home'] = surfaces.home(user['role'])  # 'home' itself is set for every page
        return page(request, 'error.html', status, **context)

    app.state.error_page = error_page  # the API's request-size guard uses it for pages under /app

    @app.exception_handler(WebRedirect)
    async def _redirect(request, exc):
        return RedirectResponse(exc.to, status_code=303)

    @app.exception_handler(WebError)
    async def _error(request, exc):
        return error_page(request, exc.status, exc.message)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request, exc):
        """A page that does not exist, or a request too big, gets the branded page under /app; the API keeps JSON."""
        if request.url.path.startswith('/app'):
            message = {404: 'We could not find that page.', 405: 'We could not find that page.',
                       413: 'That is too large to send. Choose smaller photos.'}.get(exc.status_code, 'Something went wrong.')
            return error_page(request, 404 if exc.status_code == 405 else exc.status_code, message)
        return await http_exception_handler(request, exc)

    @app.get('/', include_in_schema=False)
    def root():  # the staff sites have no welcome page: they open on sign-in
        return RedirectResponse('/app/welcome' if surface in ('all', 'customer') else '/app/sign-in', status_code=303)

    # --- front door: a first look for new visitors; people who are already signed in go straight to their home ----
    @router.get('/welcome')
    def welcome_page(request: Request):
        token = request.cookies.get(session_cookie)
        if token:
            with db() as conn:
                try:
                    user = app.state.auth.authenticate(conn, token, now())
                except AuthError:  # a dead or junk cookie is just a visitor
                    user = None
            if user:
                return RedirectResponse(surfaces.landing(surface, user['role']), status_code=303)
        return page(request, 'welcome.html', deleted=request.query_params.get('deleted') == '1')

    # --- the privacy notice: public, and every number on it comes from config ---------------------------------
    @router.get('/privacy')
    def privacy_page(request: Request):
        french = i18n.normalize(request.cookies.get(i18n.COOKIE)) == 'fr'
        return page(request, 'privacy_fr.html' if french else 'privacy.html', session_cookie=session_cookie, retention=app.state.retention, company=web_cfg.company_name,
                    contact_email=web_cfg.contact_email, contact_phone=web_cfg.support_whatsapp,
                    session_days=max(1, app.state.auth.cfg.session_ttl_seconds // 86400),
                    location_days=LOCATION_COOKIE_DAYS)

    # --- C01, C02: sign in ------------------------------------------------------------------------
    def email_door():
        """Sign-in by email is for customers, where email is set up."""
        return app.state.mail is not None and surface in ('all', 'customer')

    @router.get('/sign-in')
    def sign_in_page(request: Request):
        return page(request, 'sign_in.html', email_door=email_door())

    @router.get('/sign-in/email')
    def email_sign_in_page(request: Request):
        if not email_door():
            return go('/app/sign-in')
        return page(request, 'sign_in_email.html')

    @router.post('/sign-in/email', dependencies=[Depends(same_origin)])
    def email_send_code(request: Request, later: BackgroundTasks, email: str = Form('')):
        """The same page whatever the address: nobody learns who has an account. The email goes out after the
        answer, so the time taken does not tell them either."""
        if not email_door():
            return go('/app/sign-in')
        address = email.strip().lower()
        if not mail.is_address(address):
            return page(request, 'sign_in_email.html', 400, error='Enter an email address like name@example.com.')
        codes, language = [], i18n.normalize(request.cookies.get(i18n.COOKIE))
        try:
            with db() as conn:
                phone = email_confirm.sign_in_phone(conn, address)
                if phone:
                    app.state.auth.request_code(conn, phone, now(), deliver=lambda _, code: codes.append(code))
        except (PhoneLocked, RateLimited):
            pass  # said nothing: an unknown address is never limited, so saying it would tell them apart
        if codes:
            tr, sender = i18n.phrases(language), app.state.mail

            def send():
                try:
                    sender.send(address, tr('Your Kigali Eats sign-in code'),
                                tr('Your sign-in code is {code}. Do not share it with anyone.', code=codes[0]))
                except mail.MailError:
                    pass  # already logged
            later.add_task(send)
        return page(request, 'code.html', email=address)

    def may_start_here(number):
        """The staff sites only talk to accounts they serve: no text is sent to a stranger, and none is made."""
        with db() as conn:
            return app.state.may_start_here(conn, number)  # the API's sign-in asks the same question (app/api.py)

    @router.post('/sign-in', dependencies=[Depends(same_origin)])
    def send_code(request: Request, later: BackgroundTasks, phone: str = Form('')):
        codes, copy = [], None
        try:
            number = normalize_phone(phone)
            if not may_start_here(number):  # looks the same, sends nothing
                return page(request, 'code.html', phone=number)
            with db() as conn:
                copy = email_confirm.copy_address(conn, number) if app.state.mail else None
                app.state.auth.request_code(conn, number, now(), also=codes.append)
        except (PhoneLocked, RateLimited) as exc:
            return page(request, 'sign_in.html', 429, error=str(exc), phone=phone)
        except sms.SmsError as exc:  # the request rolled back: no code was kept, no hourly request was used up
            return page(request, 'sign_in.html', 503, error=str(exc), phone=phone)
        except ValueError as exc:
            return page(request, 'sign_in.html', 400, error=str(exc), phone=phone)
        if copy and codes:
            later.add_task(email_confirm.send_code, app.state.mail, copy.email, copy.language, codes[0])
        return page(request, 'code.html', phone=number)

    @router.post('/verify', dependencies=[Depends(same_origin)])
    def verify(request: Request, phone: str = Form(''), code: str = Form(''), email: str = Form('')):
        address = email.strip().lower() if email_door() else ''
        if address:  # the number is looked up again here and is never put in the page
            with db() as conn:
                phone = email_confirm.sign_in_phone(conn, address) or ''
        try:
            number = normalize_phone(phone)
        except ValueError:
            number = None
        shown = {'email': address} if address else {'phone': phone}
        if number is None or not may_start_here(number):  # a stranger on a staff site: the same answer as a wrong code
            return page(request, 'code.html', 401, error='Invalid or expired code', **shown)
        with db() as conn:  # a wrong code is returned, not raised, so the attempt counter commits
            first_time = number is not None and not conn.execute(
                text('SELECT 1 FROM users WHERE phone = :p'), {'p': number}).first()
            result = app.state.auth.verify_code(conn, phone, code, now())
            role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': result.user_id}).scalar() \
                if result.ok else None
            default = addresses.default_for(conn, result.user_id) if role == 'customer' else None
            language = conn.execute(text('SELECT language FROM users WHERE id = :i'),
                                    {'i': result.user_id}).scalar() if role == 'customer' else None
        if not result.ok:
            locked = result.reason == 'locked' and not address  # a lock would show that the address has an account
            message = 'Too many wrong codes. Try again later.' if locked else 'Invalid or expired code'
            return page(request, 'code.html', 429 if locked else 401, error=message, **shown)
        allowed = surfaces.sign_in_roles(surface)
        if allowed is not None and role not in allowed:  # the code was right, but this account belongs on another site
            with db() as conn:
                app.state.auth.revoke_token(conn, result.token, now())
            return page(request, 'sign_in.html', 403,
                        error='This account cannot sign in here. Use the Kigali Eats site for your account type.')
        asked = first_time and role == 'customer' and surface in ('all', 'customer')
        response = RedirectResponse('/app/start' if asked else surfaces.landing(surface, role), status_code=303)
        if asked:  # opens /app/start, for this account only, for a short while
            response.set_cookie(START_COOKIE, app.state.auth.sign_claims('start', result.user_id, now(), START_SECONDS),
                                httponly=True, samesite='lax', secure=request.url.scheme == 'https',
                                max_age=START_SECONDS)
        response.set_cookie(session_cookie, result.token, httponly=True, samesite='lax',
                            secure=request.url.scheme == 'https', max_age=app.state.auth.cfg.session_ttl_seconds)
        if default and read_location(request) is None:  # a new device starts at the person's default address
            write_location(request, response, default['lat'], default['lng'], default['label'])
        if language and language != i18n.DEFAULT:  # the account's language replaces whatever this device had
            response.set_cookie(i18n.COOKIE, language, httponly=True, samesite='lax',
                                secure=request.url.scheme == 'https', max_age=i18n.COOKIE_SECONDS)
        elif language == i18n.DEFAULT and request.cookies.get(i18n.COOKIE) is not None:
            response.delete_cookie(i18n.COOKIE)  # an English account must not inherit the last person's language
        return response

    # --- a new customer's one-time step ----------------------------------------------------------------
    def starting(request, user):
        """Only straight after the first sign-in: saving here skips the SMS code that editing a profile asks for."""
        token = request.cookies.get(START_COOKIE)
        return bool(token) and app.state.auth.read_claims(token, 'start', user['id'], now()) is not None

    def start_page(request, form, errors=None, status=200):
        return page(request, 'start.html', status, form=form, errors=errors or {}, genders=profile.GENDERS,
                    today=(now() + timedelta(minutes=web_cfg.utc_offset_minutes)).date().isoformat())

    @router.get('/start')
    def start_form(request: Request, user: dict = Depends(customer)):
        if not starting(request, user):
            return go('/app/')
        return start_page(request, {})

    @router.post('/start', dependencies=[Depends(same_origin)])
    def start_save(request: Request, full_name: str = Form(''), email: str = Form(''), date_of_birth: str = Form(''),
                   gender: str = Form(''), user: dict = Depends(customer)):
        if not starting(request, user):
            return go('/app/')
        form = {'full_name': full_name, 'email': email, 'date_of_birth': date_of_birth, 'gender': gender}
        today = (now() + timedelta(minutes=web_cfg.utc_offset_minutes)).date()
        values, errors = profile.clean_details({**form, 'phone': user['phone']}, today)
        if errors:
            return start_page(request, form, errors, 400)
        if any(values[name] for name in form):
            with db() as conn:
                profile.save(conn, user['id'], values, now())
        confirm = values['email'] and app.state.mail is not None
        response = go('/app/more/personal/email' if confirm else '/app/')
        response.delete_cookie(START_COOKIE)
        if confirm:  # the SMS code was proven a moment ago, so confirming the address does not ask for another
            response.set_cookie(more.STEP_UP_COOKIE, app.state.auth.sign_claims('stepup', user['id'], now(),
                                more.CLAIM_SECONDS), httponly=True, samesite='lax',
                                secure=request.url.scheme == 'https', max_age=more.CLAIM_SECONDS)
        return response

    def signed_out():
        """Back to sign-in, leaving nothing of this person on a shared device: not the cart or the delivery spot."""
        response = RedirectResponse('/app/sign-in', status_code=303)
        for name in (session_cookie, CART_COOKIE, LOCATION_COOKIE):
            response.delete_cookie(name)
        return response

    @router.post('/sign-out', dependencies=[Depends(same_origin)])
    def sign_out(request: Request):
        token = request.cookies.get(session_cookie)
        if token:  # end the session itself, not just this browser's copy of the cookie
            with db() as conn:
                app.state.auth.revoke_token(conn, token, now())
        return signed_out()

    @router.post('/sign-out-everywhere', dependencies=[Depends(same_origin)])
    def sign_out_everywhere(request: Request):
        token = request.cookies.get(session_cookie)
        if token:
            with db() as conn:
                try:
                    user = app.state.auth.authenticate(conn, token, now())
                except AuthError:  # nothing to end: a session that is already over or never was
                    user = None
                if user:
                    app.state.auth.sign_out_everywhere(conn, user['id'], now())
        return signed_out()

    # --- location ---------------------------------------------------------------------------------------
    @router.get('/location')
    def location_page(request: Request, user: dict = Depends(customer)):
        return page(request, 'location.html', areas=web_cfg.areas, current=read_location(request))

    @router.post('/location', dependencies=[Depends(same_origin)])
    def set_location(request: Request, area: str | None = Form(None), lat: str | None = Form(None),
                     lng: str | None = Form(None), user: dict = Depends(customer)):
        def refuse(message):
            return page(request, 'location.html', 400, areas=web_cfg.areas, current=read_location(request),
                        error=message)
        try:
            point, label = choose_point(web_cfg.areas, area, lat, lng)
        except ValueError as exc:
            return refuse(str(exc))
        response = RedirectResponse('/app/', status_code=303)
        write_location(request, response, point[0], point[1], label)
        return response

    # --- C03: home ---------------------------------------------------------------------------------------
    def deliverable(conn, here):
        """Restaurants that deliver to this pin, nearest first, by road when the router answers (app/quoting.py)."""
        return quoting.list_nearby(conn, here[0], here[1], pricing_cfg, delivery_cfg, app.state.road_router)

    @router.get('/')
    def home(request: Request, q: str = '', s: str = 'all', user: dict = Depends(customer)):
        here = read_location(request)
        if here is None:
            return go('/app/location')
        with db() as conn:
            rows = deliverable(conn, here)
            favs = favourites.ids(conn, user['id'])
        q = q.strip()[:60]
        sort = s if s in HOME_SORTS else 'all'
        if sort == 'fav':
            rows = [r for r in rows if r['id'] in favs]
        if q:
            rows = [r for r in rows if q.casefold() in r['name'].casefold()]
        with db() as conn:
            rated = reviews.summaries(conn, [r['id'] for r in rows], app.state.reviews)
        for r in rows:
            r.update(rated[r['id']])
        if sort == 'top':  # rated restaurants, best first; then the new ones, nearest first
            rows = sorted(rows, key=lambda r: (r['rating_tenths'] is None, -(r['rating_tenths'] or 0),
                                               -r['review_count'], r['distance_m'], r['id']))
        elif sort == 'near':
            rows = sorted(rows, key=lambda r: (r['distance_m'], r['id']))
        elif sort == 'fee':
            rows = sorted(rows, key=lambda r: (r['delivery_fee_rwf'], r['distance_m'], r['id']))
        photos = {r['id']: stand_in_photo(r['id']) for r in rows}
        with db() as conn:
            name = conn.execute(text('SELECT full_name FROM users WHERE id = :i'), {'i': user['id']}).scalar()
        hour = local_now().hour
        greeting = 'Good morning' if hour < 12 else 'Good afternoon' if hour < 18 else 'Good evening'
        here_url = '/app/' + ('?' + urlencode({k: v for k, v in (('s', sort), ('q', q)) if v and v != 'all'})
                              if q or sort != 'all' else '')
        return page(request, 'home.html', restaurants=rows, here=here, tab='home', q=q, sort=sort,
                    sorts=list(HOME_SORTS.items()), photos=photos, greeting=greeting, first=first_name(name),
                    favs=favs, here_url=here_url,
                    hero=_food_file('hero-burger.jpg'), promo=_food_file('promo-skewers.jpg'))

    # --- discovery: every dish we can deliver, two to a row ----------------------------------------------
    @router.get('/discover')
    def discover(request: Request, q: str = '', c: str = '', user: dict = Depends(customer)):
        here = read_location(request)
        if here is None:
            return go('/app/location')
        q = q.strip()[:60]
        with db() as conn:
            ids = [r['id'] for r in deliverable(conn, here)]
            cats = discovery.categories(conn, ids)
            category = c if c in cats else ''  # a made-up category shows everything
            rows = discovery.dishes(conn, ids, q, category or None)
            hot = [] if (q or category) else discovery.popular(conn, ids)
        uploaded = uploaded_photos(d['id'] for d in rows + hot)
        for dish in rows + hot:
            dish['photo'] = dish_photo(dish['name'], dish['id'], uploaded)[0]  # decorative; the name sits beside it
        return page(request, 'discover.html', dishes=rows, popular=hot, cats=cats, category=category, q=q,
                    here=here, tab='discover')

    # --- C05: restaurant ---------------------------------------------------------------------------------
    @router.get('/restaurants/{restaurant_id}')
    def restaurant_page(request: Request, restaurant_id: str, user: dict = Depends(customer)):
        here = read_location(request)
        if here is None:
            return go('/app/location')
        try:
            with db() as conn:
                dishes = quoting.menu(conn, restaurant_id)
                nearby = {r['id']: r for r in deliverable(conn, here)}
                name = conn.execute(text('SELECT name FROM restaurants WHERE id = :i'),
                                    {'i': restaurant_id}).scalar()
                favourite = restaurant_id in favourites.ids(conn, user['id'])
                summary = reviews.summaries(conn, [restaurant_id], app.state.reviews)[restaurant_id]
                comments = reviews.public_comments(conn, restaurant_id, app.state.reviews)
                cart = read_cart(request)
                bar = None
                if cart['r'] == restaurant_id:
                    bar = quoting.cart_lines(conn, restaurant_id, cart_items(cart))
        except quoting.RestaurantNotFound:
            raise WebError(404, 'We could not find that restaurant.')
        removed = []
        if bar is not None:
            cart, removed = without_sold_out(bar, cart)
        count = sum(cart['i'].values()) if cart['r'] == restaurant_id else 0
        uploaded = uploaded_photos(d['id'] for d in dishes)
        for dish in dishes:
            dish['photo'] = dish_photo(dish['name'], dish['id'], uploaded)[0]  # decorative; the name sits beside it
        response = page(request, 'restaurant.html', restaurant_id=restaurant_id, name=name, dishes=dishes,
                        info=nearby.get(restaurant_id), bar=bar, count=count, removed=removed, tab='home',
                        photo=stand_in_photo(restaurant_id), favourite=favourite, summary=summary,
                        comments=stamp(comments, '%d %b %Y'))
        if removed:
            write_cart(request, response, cart)
        return response

    def stamp(rows, fmt, key='created_at'):
        """Each row gets 'when': its time in Kigali, formatted."""
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        for row in rows:
            row['when'] = (row[key] + offset).strftime(fmt)
        return rows

    # --- notifications: one inbox per site; opening it marks everything read ---------------------------------
    def inbox(request, user, **context):
        with db() as conn:
            rows = notifications.listed(conn, user['id'])
            notifications.mark_read(conn, user['id'])
        cfg = app.state.push_cfg
        return page(request, 'notifications.html', rows=stamp(rows, '%d %b, %H:%M'),
                    push_key=cfg.public_key if cfg else None, **context)

    # --- phone notifications (web push, app/push.py) ---------------------------------------------------------
    SW_JS = (Path(__file__).parent / 'static' / 'sw.js').read_text(encoding='utf-8')
    inbox_people = web_roles('customer', 'restaurant', 'courier')

    @router.get('/sw.js')
    def service_worker():
        """Served from /app/ rather than /app/static/ so it may look after every page under /app/."""
        return Response(SW_JS, media_type='text/javascript',
                        headers={'Cache-Control': 'no-cache', 'Service-Worker-Allowed': '/app/'})

    async def push_body(request):
        if app.state.push_cfg is None:
            raise WebError(404, 'Phone notifications are not switched on here.')
        try:
            return json.loads((await request.body())[:4096])
        except ValueError:
            raise WebError(400, 'That is not a browser subscription.')

    COURIER_MANIFEST = json.dumps({
        'name': 'Kigali Eats Courier', 'short_name': 'KE Courier', 'id': '/app/courier/',
        'description': 'Delivery offers, your active delivery and your earnings.',
        'start_url': '/app/courier/offers', 'scope': '/app/courier/', 'display': 'standalone',
        'orientation': 'portrait', 'theme_color': '#191927', 'background_color': '#F8F8FC',
        'icons': [{'src': '/app/static/icon-192.png', 'sizes': '192x192', 'type': 'image/png'},
                  {'src': '/app/static/icon-512.png', 'sizes': '512x512', 'type': 'image/png'},
                  {'src': '/app/static/icon-maskable-512.png', 'sizes': '512x512', 'type': 'image/png',
                   'purpose': 'maskable'}]}, indent=2).replace('/icon-', '/icon-courier-')

    # scope /app/, not /app/restaurant/: the sign-in page is at /app/sign-in and must stay inside the installed app
    RESTAURANT_MANIFEST = json.dumps({
        'name': 'Kigali Eats Restaurant', 'short_name': 'KE Restaurant', 'id': '/app/restaurant/',
        'description': 'Incoming orders, your menu, reviews and payouts.',
        'start_url': '/app/restaurant/orders', 'scope': '/app/', 'display': 'standalone',
        'theme_color': '#191927', 'background_color': '#F8F8FC',
        'icons': json.loads(COURIER_MANIFEST.replace('/icon-courier-', '/icon-restaurant-'))['icons']}, indent=2)

    @router.get('/restaurant/manifest.webmanifest')
    def restaurant_manifest():
        """What makes the restaurant site installable. Public, like the courier one."""
        return Response(RESTAURANT_MANIFEST, media_type='application/manifest+json',
                        headers={'Cache-Control': 'public, max-age=3600'})

    @router.get('/courier/manifest.webmanifest')
    def courier_manifest():
        """What makes the courier site installable. Public: a browser fetches it without the sign-in cookie."""
        return Response(COURIER_MANIFEST, media_type='application/manifest+json',
                        headers={'Cache-Control': 'public, max-age=3600'})

    @router.post('/push/subscribe', dependencies=[Depends(same_origin)])
    async def push_subscribe(request: Request, user: dict = Depends(inbox_people)):
        data = await push_body(request)
        try:
            with db() as conn:
                push.subscribe(conn, user['id'], data)
        except push.PushError as exc:
            return JSONResponse({'detail': str(exc)}, status_code=400)
        return Response(status_code=204)

    @router.post('/push/unsubscribe', dependencies=[Depends(same_origin)])
    async def push_unsubscribe(request: Request, user: dict = Depends(inbox_people)):
        data = await push_body(request)
        with db() as conn:
            push.unsubscribe(conn, user['id'], data.get('endpoint') if isinstance(data, dict) else None)
        return Response(status_code=204)

    @router.get('/notifications')
    def customer_inbox(request: Request, user: dict = Depends(customer)):
        return inbox(request, user, tab='more', back='/app/more')

    # --- favourite restaurants ------------------------------------------------------------------------------
    @router.post('/favourites/{restaurant_id}', dependencies=[Depends(same_origin)])
    def favourite(request: Request, restaurant_id: str, action: str = Form(''), next: str = Form(''),
                  user: dict = Depends(customer)):
        if action not in ('add', 'remove'):
            raise WebError(400, 'Unknown favourite action.')
        try:
            with db() as conn:
                if action == 'add':
                    favourites.add(conn, user['id'], restaurant_id)
                else:
                    favourites.remove(conn, user['id'], restaurant_id)
        except favourites.RestaurantNotFound:
            raise WebError(404, 'We could not find that restaurant.')
        except favourites.TooManyFavourites:
            raise WebError(409, f'You can keep up to {favourites.MAX_FAVOURITES} favourite restaurants. '
                                'Remove one first.')
        back = next if SAFE_NEXT.match(next or '') else f'/app/restaurants/{quote(restaurant_id, safe="")}'
        return go(back)

    @router.get('/favourites')
    def favourites_page(request: Request, user: dict = Depends(customer)):
        here = read_location(request)
        with db() as conn:
            rows = favourites.listed(conn, user['id'])
            nearby = {r['id']: r for r in deliverable(conn, here)} if here and rows else {}
            rated = reviews.summaries(conn, [r['id'] for r in rows], app.state.reviews)
        for r in rows:
            r['summary'] = rated[r['id']]
            r['info'] = nearby.get(r['id'])
            r['photo'] = stand_in_photo(r['id'])
        return page(request, 'favourites.html', rows=rows, here=here, tab='more')

    def wanted_quantity(raw):
        """1 to MAX_QUANTITY. Anything that is not a whole number counts as 1; a huge one is capped."""
        raw = (raw or '').strip()
        if not (raw.isascii() and raw.isdigit()) or len(raw) > 6:
            return 1
        return max(1, min(int(raw), MAX_QUANTITY))

    # --- Food Details --------------------------------------------------------------------------------------
    @router.get('/restaurants/{restaurant_id}/dishes/{item_id}')
    def dish_page(request: Request, restaurant_id: str, item_id: str, qty: str = '1', user: dict = Depends(customer)):
        here = read_location(request)
        if here is None:
            return go('/app/location')
        try:
            with db() as conn:
                dish = dish_details.get_dish(conn, restaurant_id, item_id)
                nearby = {r['id']: r for r in deliverable(conn, here)}
                shown_rating = reviews.summaries(conn, [restaurant_id], app.state.reviews)[restaurant_id]
        except dish_details.DishNotFound:
            raise WebError(404, 'We could not find that dish.')
        photo, alt = dish_photo(dish['name'], item_id, uploaded_photos([item_id]))
        quantity = wanted_quantity(qty)
        ingredients = [{'name': n, 'photo': ingredient_photo(n)} for n in dish['ingredients']]
        base = f'/app/restaurants/{quote(restaurant_id, safe="")}/dishes/{quote(item_id, safe="")}'
        return page(request, 'dish.html', dish=dish, photo=photo, alt=alt, quantity=quantity, max_quantity=MAX_QUANTITY,
                    total_rwf=dish['price_rwf'] * quantity, info=nearby.get(restaurant_id), ingredients=ingredients,
                    rating=shown_rating['rating'], base=base,  # hidden until there are enough, as on the menu
                    reviews=shown_rating['review_count'])

    # --- C06, C07: cart ----------------------------------------------------------------------------------
    @router.post('/cart/add', dependencies=[Depends(same_origin)])
    def cart_add(request: Request, restaurant_id: str = Form(''), item_id: str = Form(''), quantity: str = Form('1'),
                 user: dict = Depends(customer)):
        try:
            with db() as conn:
                found = quoting.cart_lines(conn, restaurant_id, [{'item_id': item_id, 'quantity': 1}])
        except quoting.RestaurantNotFound:
            raise WebError(404, 'We could not find that restaurant.')
        if not found['lines']:
            raise WebError(404, 'We could not find that dish.')
        if not found['lines'][0]['available']:
            raise WebError(409, 'That dish is sold out right now.')
        cart = read_cart(request)
        if cart['r'] != restaurant_id:  # one restaurant per cart: a different one starts fresh
            cart = {'r': restaurant_id, 'i': {}}
        cart['i'][item_id] = min(cart['i'].get(item_id, 0) + wanted_quantity(quantity), MAX_QUANTITY)
        return go(f'/app/restaurants/{quote(restaurant_id, safe="")}', request, cart)

    @router.post('/cart/update', dependencies=[Depends(same_origin)])
    def cart_update(request: Request, item_id: str = Form(''), action: str = Form(''),
                    user: dict = Depends(customer)):
        if action not in ('inc', 'dec', 'remove'):
            raise WebError(400, 'Unknown cart action.')
        cart = read_cart(request)
        if item_id in cart['i']:
            quantity = cart['i'][item_id] + {'inc': 1, 'dec': -1, 'remove': -MAX_QUANTITY}[action]
            if quantity < 1:
                del cart['i'][item_id]
            else:
                cart['i'][item_id] = min(quantity, MAX_QUANTITY)
        return go('/app/cart', request, cart)

    @router.get('/cart')
    def cart_page(request: Request, user: dict = Depends(customer)):
        cart = read_cart(request)
        if not cart['i']:
            return page(request, 'cart.html', cart=None, tab='cart')
        try:
            with db() as conn:
                priced = quoting.cart_lines(conn, cart['r'], cart_items(cart))
        except quoting.RestaurantNotFound:
            return page(request, 'cart.html', cart=None, tab='cart')
        if not priced['lines']:
            return page(request, 'cart.html', cart=None, tab='cart')
        cart, removed = without_sold_out(priced, cart)  # a sold-out dish leaves the cart, with a notice
        if removed:
            priced['lines'] = [line for line in priced['lines'] if line['available']]
        shown = priced if priced['lines'] else None
        prep = None
        if shown:
            uploaded = uploaded_photos(line['item_id'] for line in shown['lines'])
            for line in shown['lines']:
                line['photo'] = dish_photo(line['name'], line['item_id'], uploaded)[0]  # decorative; the name sits beside it
            with db() as conn:
                prep = conn.execute(text('SELECT prep_time_minutes FROM restaurants WHERE id = :i'),
                                    {'i': cart['r']}).scalar()
        again = None
        reordered = request.query_params.get('again', '')
        if shown and reordered:
            with db() as conn:  # only the customer's own order, and only dishes it had that the cart does not
                rows = conn.execute(text(
                    'SELECT oi.item_id, oi.name_snapshot FROM order_items oi JOIN orders o ON o.id = oi.order_id '
                    'WHERE o.id = :o AND o.customer_id = :u ORDER BY oi.name_snapshot'),
                    {'o': reordered, 'u': user['id']}).all()
            if rows:
                again = {'left_out': [name for item_id, name in rows if item_id not in cart['i']]}
        response = page(request, 'cart.html', cart=shown, removed=removed, prep=prep, tab='cart', again=again)
        if removed:
            write_cart(request, response, cart)
        return response

    # --- C08: checkout -----------------------------------------------------------------------------------
    def checkout_context(request, cart, here, tip_raw, user_id, promo_raw=''):
        """Everything the checkout page shows, from one server quote. Returns (context, redirect). A promo code that
        cannot be used is shown with its reason, and the order is priced without it."""
        tip, tip_error = parse_tip(tip_raw, delivery_cfg.max_tip_rwf)
        promo_raw = (promo_raw or '').strip()[:40]
        context = {'tip': tip, 'error': tip_error, 'quote': None, 'here': here, 'tips': web_cfg.tip_presets_rwf,
                   'restaurant_id': cart['r'], 'key': uuid.uuid4().hex, 'promo_typed': promo_raw,
                   'promo_error': None}
        try:
            with db() as conn:
                def priced(code):
                    return quoting.quote(conn, cart['r'], cart_items(cart), here[0], here[1], tip, pricing_cfg,
                                         delivery_cfg, app.state.road_router, promo_code=code or None,
                                         customer_id=user_id, now=now())
                try:
                    context['quote'] = priced(promo_raw)
                except promos.PromoError as exc:
                    context['promo_error'] = str(exc)
                    context['quote'] = priced(None)
                context['restaurant_name'] = conn.execute(
                    text('SELECT name FROM restaurants WHERE id = :i'), {'i': cart['r']}).scalar()
        except quoting.RestaurantNotFound:
            return None, go('/app/cart', request, {'r': None, 'i': {}})
        except delivery.OutOfDeliveryRange:
            context['error'] = 'That spot is too far from this restaurant for delivery. Change your location.'
        except ItemUnavailable:
            context['sold_out'] = True
            context['error'] = SOLD_OUT_MESSAGE
        except BelowMinimumOrder as exc:
            context['error'] = str(exc)
        except ValueError as exc:
            context['error'] = str(exc)
        return context, None

    def checkout_inputs(request):
        cart = read_cart(request)
        if not cart['i']:
            return None, None, go('/app/cart')
        here = read_location(request)
        if here is None:
            return None, None, go('/app/location')
        return cart, here, None

    def wallet_choice(conn, user_id, total):
        """What the checkout and paying pages need to offer the wallet: the balance, whether a PIN exists, and
        whether the balance covers `total` (None when there is no total to compare with yet)."""
        if not wallet_cfg.enabled:  # "coming soon": nothing to look up, nothing can be offered
            return {'enabled': False, 'balance': 0, 'has_pin': False, 'enough': False, 'usable': False}
        balance, has_pin = wallet.balance(conn, user_id), wallet.has_pin(conn, user_id)
        enough = total is not None and balance >= total
        return {'enabled': True, 'balance': balance, 'has_pin': has_pin, 'enough': enough, 'usable': has_pin and enough}

    def checkout_wallet(user_id, context):
        with db() as conn:
            return wallet_choice(conn, user_id, context['quote']['total_rwf'] if context['quote'] else None)

    @router.get('/checkout')
    def checkout_page(request: Request, tip: str = '0', promo: str = '', user: dict = Depends(customer)):
        cart, here, redirect = checkout_inputs(request)
        if redirect:
            return redirect
        context, redirect = checkout_context(request, cart, here, tip, user['id'], promo)
        if redirect:
            return redirect
        if context.pop('sold_out', False):
            return go('/app/cart')  # the cart page drops the dish and says so
        return page(request, 'checkout.html', phone=user['phone'], tab='cart', wallet=checkout_wallet(user['id'], context),
                    method='momo', pin_length=wallet_cfg.pin_length, **context)

    @router.post('/checkout', dependencies=[Depends(same_origin)])
    def place_order(request: Request, key: str = Form(''), tip: str = Form('0'), landmark: str = Form(''),
                    payer_phone: str = Form(''), method: str = Form('momo'), pin: str = Form(''),
                    promo: str = Form(''), quoted: str | None = Form(None), user: dict = Depends(customer)):
        cart, here, redirect = checkout_inputs(request)
        if redirect:
            with db() as conn:  # a second tap after the cart was cleared: show the order that tap made
                existing = conn.execute(text('SELECT id FROM orders WHERE customer_id = :c AND '
                                             'idempotency_key = :k'), {'c': user['id'], 'k': key}).scalar()
            return go(f'/app/orders/{existing}/pay') if existing else redirect
        tip_value, tip_error = parse_tip(tip, delivery_cfg.max_tip_rwf)

        def refuse(status, message):
            context, again = checkout_context(request, cart, here, tip, user['id'], promo)
            if again:
                return again
            context.pop('sold_out', None)
            context['error'] = message
            return page(request, 'checkout.html', status, phone=user['phone'], tab='cart',
                        landmark=landmark, payer=payer_phone, wallet=checkout_wallet(user['id'], context),
                        method=method, pin_length=wallet_cfg.pin_length, **context)

        if tip_error:
            return refuse(400, tip_error)
        if method not in (('momo', 'wallet') if wallet_cfg.enabled else ('momo',)):
            return refuse(400, 'Choose how to pay.')
        if method == 'wallet':  # the PIN first, in a transaction of its own, so a wrong try is counted
            with db() as conn:
                outcome = wallet.check_pin(conn, user['id'], pin, pin_secret, wallet_cfg, now())
            if outcome == 'unset':
                return refuse(400, 'Create a wallet PIN first.')
            if outcome == 'wrong':
                return refuse(401, 'That PIN is not right.')
            if outcome == 'locked':
                return refuse(429, WALLET_LOCKED)
        address = here[2] + (f': {landmark.strip()}' if landmark.strip() else '')
        if len(address) < 5:  # a short saved name such as "Home" with no landmark: the pin says where it is
            address = f'{address} ({PINNED.lower()})'
        shown = None  # the total the page showed; anything that is not a whole figure counts as a different price
        if quoted is not None:
            shown = int(quoted) if quoted.isascii() and quoted.isdigit() and len(quoted) <= 12 else -1
        try:
            with db() as conn:
                distance, measured_by = quoting.restaurant_distance(conn, cart['r'], here[0], here[1], delivery_cfg,
                                                                    app.state.road_router)
                if method == 'wallet':  # the order and its payment are one transaction: no money, no order
                    order = placement.place_order(
                        conn, user['id'], cart['r'], cart_items(cart), address, distance, tip_value, key, pricing_cfg,
                        dropoff=(here[0], here[1]), min_order_rwf=delivery_cfg.min_order_rwf,
                        max_tip_rwf=delivery_cfg.max_tip_rwf, distance_method=measured_by,
                        promo_code=promo.strip() or None, now=now(), closed=app.state.ordering_closed(),
                        quoted_total_rwf=shown)
                    payments.pay_with_wallet(conn, user['id'], order['id'], now())
                    placed = {'order': order}
                else:
                    placed = payments.place_and_pay(
                        conn, provider, user['id'], cart['r'], cart_items(cart), address, distance, tip_value, key,
                        pricing_cfg, payer_phone, now(), dropoff=(here[0], here[1]),
                        min_order_rwf=delivery_cfg.min_order_rwf, max_tip_rwf=delivery_cfg.max_tip_rwf,
                        distance_method=measured_by, promo_code=promo.strip() or None,
                        closed=app.state.ordering_closed(), quoted_total_rwf=shown)
        except wallet.InsufficientFunds:
            return refuse(409, 'Not enough money in your wallet. Add money, or pay by mobile money.')
        except payments.PaymentStateError as exc:
            return refuse(409, str(exc))
        except promos.PromoError as exc:
            return refuse(409, str(exc))
        except quoting.RestaurantNotFound:
            return go('/app/cart', request, {'r': None, 'i': {}})
        except ItemUnavailable:
            return refuse(409, SOLD_OUT_MESSAGE)
        except (BelowMinimumOrder, delivery.OutOfDeliveryRange) as exc:
            return refuse(422, str(exc))
        except (service_hours.OrderingClosed, PriceChanged) as exc:
            return refuse(409, str(exc))
        except ValueError as exc:
            return refuse(400, str(exc))
        after = '' if method == 'wallet' else '/pay'  # a wallet order is already paid
        return go(f'/app/orders/{placed["order"]["id"]}{after}', request, {'r': None, 'i': {}})

    # --- C09: paying -------------------------------------------------------------------------------------
    def load_order(conn, user, order_id):
        try:
            return order_flow.get_order(conn, user['id'], order_id)
        except order_flow.OrderNotFound:
            raise WebError(404, 'We could not find that order.')

    def last_payment(conn, order_id):
        return conn.execute(text('SELECT id, status, payer_phone FROM payments WHERE order_id = :o '
                                 'ORDER BY seq DESC LIMIT 1'), {'o': order_id}).mappings().first()

    def paying_view(request, user, order_id, status=200, error=None):
        with db() as conn:
            order = load_order(conn, user, order_id)
            choice = wallet_choice(conn, user['id'], order['total_rwf'])
        if order['status'] == 'cancelled' or order['payment_status'] in ('paid', 'refund_pending', 'refunded'):
            return go(f'/app/orders/{order_id}')
        return page(request, 'paying.html', status, order=order, failed=order['payment_status'] in ('failed', 'unpaid'),
                    demo=simulated_payments, tab='orders', wallet=choice, wallet_error=error,
                    pin_length=wallet_cfg.pin_length)

    @router.get('/orders/{order_id}/pay')
    def paying_page(request: Request, order_id: str, user: dict = Depends(customer)):
        return paying_view(request, user, order_id)

    @router.post('/orders/{order_id}/pay-wallet', dependencies=[Depends(same_origin)])
    def pay_from_wallet(request: Request, order_id: str, pin: str = Form(''), user: dict = Depends(customer)):
        with db() as conn:
            load_order(conn, user, order_id)  # somebody else's order is simply not found
        if not wallet_cfg.enabled:  # "coming soon": the mobile money payment is the only way to pay
            return go(f'/app/orders/{order_id}/pay')
        with db() as conn:  # a wrong PIN is counted even though nothing is paid
            outcome = wallet.check_pin(conn, user['id'], pin, pin_secret, wallet_cfg, now())
        if outcome == 'unset':
            return go('/app/more/wallet/verify?next=pin')
        if outcome == 'wrong':
            return paying_view(request, user, order_id, 401, 'That PIN is not right.')
        if outcome == 'locked':
            return paying_view(request, user, order_id, 429, WALLET_LOCKED)
        try:
            with db() as conn:  # one transaction: end a mobile money attempt still waiting, then pay
                waiting = conn.execute(text("SELECT id FROM payments WHERE order_id = :o AND status = 'pending'"),
                                       {'o': order_id}).scalar()
                if waiting:  # timed out, not failed, so a late mobile money success is caught and flagged for refund
                    payments.apply_outcome(conn, waiting, 'timed_out', now())
                payments.pay_with_wallet(conn, user['id'], order_id, now())
        except wallet.InsufficientFunds:  # rolled back: the mobile money attempt is still waiting
            return paying_view(request, user, order_id, 409,
                               'Not enough money in your wallet. Add money, or approve the mobile money payment.')
        except payments.PaymentStateError as exc:
            return paying_view(request, user, order_id, 409, str(exc))
        return go(f'/app/orders/{order_id}')

    @router.post('/orders/{order_id}/pay', dependencies=[Depends(same_origin)])
    def pay_again(order_id: str, user: dict = Depends(customer)):
        with db() as conn:
            load_order(conn, user, order_id)
            previous = last_payment(conn, order_id)
            try:
                payments.start_payment(conn, provider, user['id'], order_id,
                                       previous['payer_phone'] if previous else user['phone'], now())
            except payments.PaymentStateError as exc:
                raise WebError(409, str(exc))
        return go(f'/app/orders/{order_id}/pay')

    if simulated_payments:
        @router.post('/orders/{order_id}/demo-approve', dependencies=[Depends(same_origin)])
        def demo_approve(order_id: str, user: dict = Depends(customer)):
            with db() as conn:
                load_order(conn, user, order_id)
                pending = conn.execute(text("SELECT id FROM payments WHERE order_id = :o AND status = 'pending'"),
                                       {'o': order_id}).scalar()
                if pending:
                    payments.apply_outcome(conn, pending, 'succeeded', now())
            return go(f'/app/orders/{order_id}')

    # --- C10, C11: tracking ------------------------------------------------------------------------------
    def tracking(request, order, status=200, error=None):
        step = STEP_OF.get(order['status'], 0)
        steps = []
        for number, label in enumerate(STEPS, 1):
            state = 'done' if number < step or order['status'] == 'delivered' else ('now' if number == step else 'todo')
            steps.append({'label': label, 'state': state})
        with db() as conn:
            stars = dish_details.order_review_of(conn, order['id']) if order['status'] == 'delivered' else None
            pins = (courier_tracking.order_map(conn, order['id'], now(), show_courier=False)['pins']
                    if order['status'] not in FINISHED else [])
        return page(request, 'tracking.html', status, order=order, steps=steps, error=error, tab='orders', stars=stars,
                    label=STATUS_LABEL[order['status']], refresh=order['status'] not in FINISHED,
                    short=order['id'][:8], can_cancel=order['status'] == 'placed', map=bool(pins),
                    map_note=MAP_ON_THE_WAY if order['status'] == 'picked_up' else MAP_WAITING)

    @router.get('/orders/{order_id}')
    def tracking_page(request: Request, order_id: str, user: dict = Depends(customer)):
        with db() as conn:
            order = load_order(conn, user, order_id)
        if order['status'] != 'cancelled' and order['payment_status'] in ('unpaid', 'pending', 'failed'):
            return go(f'/app/orders/{order_id}/pay')
        return tracking(request, order)

    def location_feed(data):
        """A map's JSON: never cached, because it is where someone is right now."""
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})

    @router.get('/orders/{order_id}/courier-position')
    def courier_position_for_customer(order_id: str, user: dict = Depends(customer)):
        with db() as conn:
            order = load_order(conn, user, order_id)
            data = courier_tracking.order_map(conn, order_id, now(), show_courier=order['status'] == 'picked_up',
                                              label='Your courier')
        return location_feed(data)

    @router.post('/orders/{order_id}/review', dependencies=[Depends(same_origin)])
    def review(request: Request, order_id: str, stars: str = Form(''), user: dict = Depends(customer)):
        raw = stars.strip()
        value = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 3 else None
        with db() as conn:
            order = load_order(conn, user, order_id)
        try:
            with db() as conn:
                dish_details.review_order(conn, user['id'], order_id, value if value is not None else 0)
        except ValueError:
            return tracking(request, order, 400, 'Choose 1 to 5 stars.')
        except dish_details.OrderNotReviewable:
            raise WebError(404, 'We could not find that order.')
        except dish_details.AlreadyReviewed:
            return tracking(request, order, 409, 'You already rated this order.')
        return go(f'/app/orders/{order_id}')

    @router.post('/orders/{order_id}/reorder', dependencies=[Depends(same_origin)])
    def order_again(request: Request, order_id: str, user: dict = Depends(customer)):
        try:
            with db() as conn:
                found = reorder.again(conn, user['id'], order_id)
        except reorder.OrderNotFound:
            raise WebError(404, 'We could not find that order.')
        except reorder.NotFinished:
            raise WebError(409, 'This order is still on its way. You can order it again once it has arrived.')
        except reorder.NothingAvailable:
            with db() as conn:
                order = load_order(conn, user, order_id)
            return tracking(request, order, 409, 'None of the dishes from this order are on sale right now.')
        cart = {'r': found['restaurant_id'],
                'i': {item['item_id']: min(item['quantity'], MAX_QUANTITY) for item in found['items']}}
        return go(f'/app/cart?again={quote(order_id, safe="")}', request, cart)

    @router.post('/orders/{order_id}/cancel', dependencies=[Depends(same_origin)])
    def cancel(request: Request, order_id: str, user: dict = Depends(customer)):
        try:
            with db() as conn:
                load_order(conn, user, order_id)
                order_flow.move_order(conn, user['id'], order_id, 'cancelled')
        except (InvalidTransition, RoleNotAllowed):
            with db() as conn:
                order = load_order(conn, user, order_id)
            why = {'cancelled': 'This order is already cancelled.',
                   'delivered': 'This order was already delivered, so it can no longer be cancelled.'}.get(
                order['status'], 'This order is already being prepared, so it can no longer be cancelled.')
            return tracking(request, order, 409, why)
        return go(f'/app/orders/{order_id}')

    # --- C12: orders -------------------------------------------------------------------------------------
    @router.get('/orders')
    def orders_page(request: Request, view: str = 'all', user: dict = Depends(customer)):
        with db() as conn:
            rows = order_flow.list_customer_orders(conn, user['id'])
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        for r in rows:
            r['short'] = r['id'][:8]
            r['when'] = (r['created_at'] + offset).strftime('%d %b, %H:%M')
            r['photo'] = stand_in_photo(r['restaurant_name'])  # decorative, like the home page's cards
        active = [r for r in rows if r['status'] not in FINISHED]
        past = [r for r in rows if r['status'] in FINISHED]
        view = view if view in ('all', 'active', 'past') else 'all'
        return page(request, 'orders.html', active=active if view != 'past' else [],
                    past=past if view != 'active' else [], counts={'all': len(rows), 'active': len(active),
                                                                   'past': len(past)},
                    view=view, labels=STATUS_LABEL, tab='orders', nav_live=len(active))

    # --- C13: more (was account) ------------------------------------------------------------------------------------
    def set_session(request, response, token):
        response.set_cookie(session_cookie, token, httponly=True, samesite='lax',
                            secure=request.url.scheme == 'https', max_age=app.state.auth.cfg.session_ttl_seconds)

    more.mount(router, app, page=page, go=go, db=db, now=now, customer=customer, same_origin=same_origin,
               set_session=set_session, provider=provider, wallet_cfg=wallet_cfg, payments_cfg=payments_cfg,
               simulated_payments=simulated_payments, web_cfg=web_cfg,
               web_error=lambda status, message: WebError(status, message), web_redirect=lambda to: WebRedirect(to),
               read_location=read_location, forget=signed_out,
               write_location=write_location)  # the hub and Personal info (app/web/more.py)

    # --- restaurant board: R01 orders, R02 menu, R03 payouts, plus location ------------------------
    BOARD = {'New': ('placed',), 'Preparing': ('accepted', 'preparing'), 'Ready': ('ready', 'picked_up')}
    BOARD_DONE = 6  # the Completed column shows the newest few delivered orders

    def shop(request, **context):
        """Context every restaurant page shares: the header's name, the active tab, and how many new orders wait."""
        user = context.pop('user')
        with db() as conn:
            owned = restaurants.list_owned(conn, user['id'])
            waiting = conn.execute(text(
                "SELECT COUNT(*) FROM orders o JOIN restaurants r ON r.id = o.restaurant_id "
                "WHERE r.owner_id = :u AND o.status = 'placed' AND o.payment_status = 'paid'"), {'u': user['id']}).scalar()
        return dict(context, shop=', '.join(r['name'] for r in owned) or 'Your restaurant', owned=owned,
                    new_orders=waiting)

    @router.get('/restaurant/dashboard')
    def restaurant_dashboard(request: Request, user: dict = Depends(restaurant)):
        with db() as conn:
            summary = earnings.restaurant_summary(conn, user['id'], now(), web_cfg.utc_offset_minutes)
            report = earnings.restaurant_earnings(conn, user['id'], limit=1)
            rows = order_flow.list_restaurant_orders(conn, user['id'])
            prompt = stats.on_time(conn, now(), operations_cfg.late_order_minutes, owner_id=user['id'])
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        recent = sorted(rows, key=lambda r: (r['created_at'], r['id']), reverse=True)[:6]
        uploaded = uploaded_photos(r['items'][0].get('item_id') for r in recent if r['items'])
        for row in recent:
            order_row_fields(row, offset, uploaded)
        today = local_now().date()
        return page(request, 'restaurant_dashboard.html', summary=summary, report=report, recent=recent, prompt=prompt,
                    late_minutes=operations_cfg.late_order_minutes,
                    labels=BOARD_STATUS_LABEL, rating=dish_details.rating_text(summary['rating_tenths']),
                    sales=charts.line(charts.days(summary['sales_by_day'], today)),
                    volume=charts.bars(charts.days(summary['orders_by_day'], today)),
                    rtab='dashboard', **shop(request, user=user))

    def order_row_fields(row, offset, uploaded=None):
        """The fields one order row shows, the same on the dashboard and the board."""
        row['short'] = row['id'][:8]
        row['count'] = sum(i['quantity'] for i in row['items'])
        row['title'] = order_title(row['items'])
        row['stamp'] = (row['created_at'] + offset).strftime('%d %b, %H:%M')
        first = row['items'][0] if row['items'] else None
        row['photo'] = dish_photo(first['name'], first.get('item_id'), uploaded)[0] if first else None  # one dish, one photo

    def render_board(request, user, error=None, status=200):
        with db() as conn:
            rows = order_flow.list_restaurant_orders(conn, user['id'])
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        uploaded = uploaded_photos(r['items'][0].get('item_id') for r in rows if r['items'])
        for row in rows:
            order_row_fields(row, offset, uploaded)
            row['when'] = (row['created_at'] + offset).strftime('%H:%M')
        columns = {name: [r for r in rows if r['status'] in states] for name, states in BOARD.items()}
        done = sorted((r for r in rows if r['status'] == 'delivered'), key=lambda r: (r['created_at'], r['id']),
                      reverse=True)[:BOARD_DONE]
        return page(request, 'restaurant_orders.html', status, columns=columns,
                    any_orders=any(columns.values()) or bool(done),
                    done=done, rtab='orders', refresh=True, error=error, **shop(request, user=user))

    @router.get('/restaurant/orders')
    def board_page(request: Request, user: dict = Depends(restaurant)):
        return render_board(request, user)

    def board_move(action, target):
        @router.post(f'/restaurant/orders/{{order_id}}/{action}', dependencies=[Depends(same_origin)])
        def move(request: Request, order_id: str, user: dict = Depends(restaurant)):
            try:
                with db() as conn:
                    order_flow.move_order(conn, user['id'], order_id, target)
                    if target == 'ready':
                        order_flow.tell_couriers(conn, order_id, now(), operations_cfg.offer_radius_m)
            except order_flow.OrderNotFound:
                raise WebError(404, 'We could not find that order.')
            except (InvalidTransition, RoleNotAllowed):
                return render_board(request, user, 'That order cannot move that way right now.', 409)
            return go('/app/restaurant/orders')

    for action, target in (('accept', 'accepted'), ('reject', 'cancelled'), ('preparing', 'preparing'),
                           ('ready', 'ready')):
        board_move(action, target)

    def owned_order(user, order_id):
        try:
            with db() as conn:
                return order_flow.get_order(conn, user['id'], order_id)
        except order_flow.OrderNotFound:
            raise WebError(404, 'We could not find that order.')

    @router.get('/restaurant/orders/{order_id}/courier-position')
    def courier_position_for_restaurant(order_id: str, user: dict = Depends(restaurant)):
        owned_order(user, order_id)
        with db() as conn:
            data = courier_tracking.order_map(conn, order_id, now(), show_courier=True, show_dropoff=False)
        return location_feed(data)  # the kitchen follows its courier, never the customer's door

    @router.get('/restaurant/orders/{order_id}/courier')
    def restaurant_courier_page(request: Request, order_id: str, user: dict = Depends(restaurant)):
        order = owned_order(user, order_id)
        return page(request, 'restaurant_courier.html', order=order, short=order_id[:8], rtab='orders',
                    **shop(request, user=user))

    def menu_page_response(request, user, status=200, error=None, adding=None, add_error=None):
        with db() as conn:
            dishes = menu.list_owner_menu(conn, user['id'])
        groups = {}
        for dish in dishes:
            groups.setdefault((dish['restaurant_id'], dish['restaurant_name']), []).append(dish)
        with db() as conn:
            written, prep = dish_details.owner_details(conn, user['id'])
            categories = dish_details.owner_categories(conn, user['id'])
        uploaded = uploaded_photos(d['id'] for d in dishes)
        photos = {d['id']: dish_photo(d['name'], d['id'], uploaded)[0] for d in dishes}
        return page(request, 'restaurant_menu.html', status, groups=groups, rules=menu_cfg, error=error, written=written, prep=prep,
                    photos=photos, uploaded=uploaded, photo_limit=documents.size_label(menu_cfg.photo_max_bytes), counts={'all': len(dishes), 'available': sum(1 for d in dishes if d['available'])},
                    categories=categories, adding=adding or {}, add_error=add_error,
                    rtab='menu', **shop(request, user=user))

    @router.get('/restaurant/menu')
    def restaurant_menu_page(request: Request, user: dict = Depends(restaurant)):
        return menu_page_response(request, user)

    @router.post('/restaurant/menu/new', dependencies=[Depends(same_origin)])
    def add_dish(request: Request, restaurant_id: str = Form(''), name: str = Form(''), price: str = Form(''),
                 category: str = Form(''), description: str = Form(''), ingredients: str = Form(''),
                 user: dict = Depends(restaurant)):
        typed = {'restaurant_id': restaurant_id, 'name': name, 'price': price, 'category': category,
                 'description': description, 'ingredients': ingredients}
        try:
            if not (price.isascii() and price.isdigit()) or len(price) > 12:
                raise ValueError('Enter the price as a whole number of RWF, for example 4500.')
            with db() as conn:
                menu.add_item(conn, user['id'], restaurant_id, menu_cfg, name, int(price), category, description,
                              ingredients)
        except restaurants.RestaurantNotYours:
            raise WebError(404, 'We could not find that restaurant.')
        except ValueError as exc:
            return menu_page_response(request, user, 400, adding=typed, add_error=str(exc))
        return go(f'/app/restaurant/menu#menu-{restaurant_id}')

    @router.post('/restaurant/menu/{item_id}', dependencies=[Depends(same_origin)])
    def edit_dish(request: Request, item_id: str, price: str | None = Form(None), available: str | None = Form(None),
                  user: dict = Depends(restaurant)):
        try:
            new_price = None
            if price in (None, '') and available in (None, ''):
                raise ValueError('Enter a price in RWF.')
            if price not in (None, ''):
                if not (price.isascii() and price.isdigit()) or len(price) > 12:
                    raise ValueError('Enter the price as a whole number of RWF, for example 4500.')
                new_price = int(price)
            if available in (None, ''):
                flag = None
            elif available in ('true', 'false'):
                flag = available == 'true'
            else:
                raise ValueError('Availability must be on or off.')
            with db() as conn:
                menu.update_item(conn, user['id'], item_id, menu_cfg, new_price, flag)
        except menu.MenuItemNotFound:
            raise WebError(404, 'We could not find that dish.')
        except ValueError as exc:
            return menu_page_response(request, user, 400, str(exc))
        return go('/app/restaurant/menu')

    @router.post('/restaurant/menu/{item_id}/photo', dependencies=[Depends(same_origin)])
    async def upload_dish_photo(request: Request, item_id: str, photo: UploadFile | None = File(None),
                                user: dict = Depends(restaurant)):
        data = await photo.read(menu_cfg.photo_max_bytes + 1) if photo is not None and photo.filename else None
        try:
            with db() as conn:
                dish_photos.set_photo(conn, user['id'], item_id, data, now(), menu_cfg.photo_max_bytes,
                                      scanner=app.state.scanner, max_side=menu_cfg.photo_max_side_px,
                                      quality=menu_cfg.photo_quality)
        except menu.MenuItemNotFound:
            raise WebError(404, 'We could not find that dish.')
        except documents.UploadTooLarge as exc:
            return menu_page_response(request, user, 413, str(exc))
        except documents.UnsupportedType as exc:
            return menu_page_response(request, user, 415, str(exc))
        except documents.VirusFound as exc:
            return menu_page_response(request, user, 422, str(exc))
        except documents.ScanFailed as exc:
            return menu_page_response(request, user, 503, str(exc))
        except documents.UploadError as exc:
            return menu_page_response(request, user, 400, str(exc))
        return go(f'/app/restaurant/menu#dish-{item_id}')

    @router.post('/restaurant/menu/{item_id}/photo/remove', dependencies=[Depends(same_origin)])
    def remove_dish_photo(item_id: str, user: dict = Depends(restaurant)):
        try:
            with db() as conn:
                dish_photos.remove_photo(conn, user['id'], item_id)
        except menu.MenuItemNotFound:
            raise WebError(404, 'We could not find that dish.')
        return go(f'/app/restaurant/menu#dish-{item_id}')

    @router.post('/restaurant/menu/{item_id}/details', dependencies=[Depends(same_origin)])
    def edit_dish_details(request: Request, item_id: str, description: str = Form(''), ingredients: str = Form(''),
                          category: str | None = Form(None), user: dict = Depends(restaurant)):
        try:
            with db() as conn:
                dish_details.update_details(conn, user['id'], item_id, description, ingredients, category)
        except dish_details.DishNotFound:
            raise WebError(404, 'We could not find that dish.')
        except ValueError as exc:
            return menu_page_response(request, user, 400, str(exc))
        return go('/app/restaurant/menu')

    @router.post('/restaurant/{restaurant_id}/prep-time', dependencies=[Depends(same_origin)])
    def edit_prep_time(request: Request, restaurant_id: str, minutes: str = Form(''), user: dict = Depends(restaurant)):
        raw = minutes.strip()
        try:
            if not (raw.isascii() and raw.isdigit()) or len(raw) > 4:
                raise ValueError('Enter the prep time as a whole number of minutes, from 5 to 180.')
            with db() as conn:
                dish_details.set_prep_time(conn, user['id'], restaurant_id, int(raw))
        except dish_details.DishNotFound:
            raise WebError(404, 'We could not find that restaurant.')
        except ValueError as exc:
            return menu_page_response(request, user, 400, str(exc))
        return go('/app/restaurant/menu')

    @router.get('/restaurant/notifications')
    def restaurant_inbox(request: Request, user: dict = Depends(restaurant)):
        return inbox(request, user, rtab='notifications', **shop(request, user=user))

    @router.get('/restaurant/reviews')
    def restaurant_reviews_page(request: Request, user: dict = Depends(restaurant)):
        context = shop(request, user=user)
        with db() as conn:
            rows = reviews.owner_reviews(conn, user['id'])
            rated = reviews.summaries(conn, [r['id'] for r in context['owned']], app.state.reviews)
        return page(request, 'restaurant_reviews.html', rows=stamp(rows, '%d %b %Y'), summaries=rated,
                    min_shown=app.state.reviews.min_ratings_shown, rtab='reviews', **context)

    @router.get('/restaurant/payouts')
    def payouts_page(request: Request, user: dict = Depends(restaurant)):
        with db() as conn:
            report = earnings.restaurant_earnings(conn, user['id'])
            statement = payouts.restaurant_statement(conn, user['id'])
        stamp_payouts(statement['payouts'])
        for row in report['orders']:  # Kigali dates, like the payouts above
            row['created_at'] += timedelta(minutes=web_cfg.utc_offset_minutes)
        return page(request, 'restaurant_payouts.html', report=report, statement=statement, labels=PAYOUT_LABEL,
                    rtab='payouts', **shop(request, user=user))

    def stamp_payouts(rows):
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        for row in rows:
            row['when'] = (row['created_at'] + offset).strftime('%d %b %Y')

    def location_response(request, user, status=200, error=None):
        return page(request, 'restaurant_location.html', status, areas=web_cfg.areas, error=error, rtab='location',
                    **shop(request, user=user))

    @router.get('/restaurant/location')
    def restaurant_location_page(request: Request, user: dict = Depends(restaurant)):
        return location_response(request, user)

    @router.post('/restaurant/location', dependencies=[Depends(same_origin)])
    def set_restaurant_location(request: Request, restaurant_id: str = Form(''), area: str | None = Form(None),
                                lat: str | None = Form(None), lng: str | None = Form(None),
                                user: dict = Depends(restaurant)):
        try:
            point, _ = choose_point(web_cfg.areas, area, lat, lng)
            with db() as conn:
                restaurants.set_location(conn, user['id'], restaurant_id, point[0], point[1])
        except restaurants.RestaurantNotYours:
            raise WebError(404, 'We could not find that restaurant.')
        except ValueError as exc:
            return location_response(request, user, 400, str(exc))
        return go('/app/restaurant/location')

    # --- restaurant sign-up: the owner applies, an admin decides ---------------------------------------------
    def restaurant_apply_response(request, user, status=200, error=None, form=None):
        with db() as conn:
            application = onboarding.get_application(conn, user['id'])
        return page(request, 'restaurant_apply.html', status, application=application, error=error,
                    form=form or {}, areas=web_cfg.areas)

    @router.get('/restaurant/apply')
    def restaurant_apply_page(request: Request, user: dict = Depends(customer)):
        return restaurant_apply_response(request, user)

    @router.post('/restaurant/apply', dependencies=[Depends(same_origin)])
    def restaurant_apply(request: Request, restaurant_name: str = Form(''), owner_name: str = Form(''),
                         payout_phone: str = Form(''), area: str = Form(''), lat: str | None = Form(None),
                         lng: str | None = Form(None), user: dict = Depends(customer)):
        form = {'restaurant_name': restaurant_name, 'owner_name': owner_name, 'payout_phone': payout_phone,
                'area': area}
        try:
            if area == 'here' and not (lat and lng):
                raise ValueError('We could not get your location. Allow location on this phone, or choose your area.')
            point, _ = choose_point(web_cfg.areas, None if area == 'here' else area, lat, lng)
            with db() as conn:
                onboarding.submit_application(conn, user['id'], restaurant_name, owner_name, point[0], point[1],
                                              payout_phone, now())
        except onboarding.ApplicationStateError as exc:
            return restaurant_apply_response(request, user, 409, str(exc), form)
        except ValueError as exc:
            return restaurant_apply_response(request, user, 400, str(exc), form)
        return go('/app/restaurant/apply')

    # --- courier screens: K01 sign-up, K02/K03 offers, K04/K05 steps, K06 earnings, K07 profile ------
    def apply_response(request, user, status=200, error=None, form=None):
        with db() as conn:
            application = kyc.get_application(conn, user['id'])
        return page(request, 'courier_apply.html', status, application=application, error=error, form=form or {},
                    vehicles=VEHICLE_LABEL, max_size=documents.size_label(documents_cfg.max_bytes))

    @router.get('/courier/apply')
    def courier_apply_page(request: Request, user: dict = Depends(applicant)):
        return apply_response(request, user)

    async def read_photo(upload):
        """The bytes of an uploaded form file, or None if the visitor left that box empty."""
        if upload is None or not upload.filename:
            return None
        return await upload.read(documents_cfg.max_bytes + 1)  # one byte over is enough to know it is too big

    @router.post('/courier/apply', dependencies=[Depends(same_origin)])
    async def courier_apply(request: Request, full_name: str = Form(''), vehicle: str = Form(''),
                            payout_phone: str = Form(''), doc_id: UploadFile | None = File(None),
                            doc_selfie: UploadFile | None = File(None), doc_licence: UploadFile | None = File(None),
                            user: dict = Depends(customer)):
        form = {'full_name': full_name, 'vehicle': vehicle, 'payout_phone': payout_phone}
        try:
            if vehicle not in kyc.VEHICLES:
                raise ValueError('Choose how you will deliver.')
            needed = ['id', 'selfie'] + (['licence'] if vehicle == 'motorbike' else [])
            sent = {'id': await read_photo(doc_id), 'selfie': await read_photo(doc_selfie),
                    'licence': await read_photo(doc_licence)}
            with db() as conn:
                refs = {}
                for kind in needed:
                    if sent[kind] is None:
                        raise ValueError(f'Add a photo of your {PHOTO_NAME[kind]}.')
                    try:  # stored in the same transaction as the application, so a refusal keeps nothing
                        refs[kind] = documents.store_upload(conn, documents_cfg, user['id'], kind, sent[kind],
                                                            now(), scanner=app.state.scanner)['ref']
                    except documents.UploadError as exc:
                        raise type(exc)(f'{DOCUMENT_LABEL[kind]}: {exc}') from None
                kyc.submit_application(conn, user['id'], full_name, vehicle, payout_phone, refs, now(),
                                       require_uploads=True)
        except documents.UploadTooLarge as exc:
            return apply_response(request, user, 413, str(exc), form)
        except documents.UnsupportedType as exc:
            return apply_response(request, user, 415, str(exc), form)
        except documents.VirusFound as exc:
            return apply_response(request, user, 422, str(exc), form)
        except documents.ScanFailed as exc:
            return apply_response(request, user, 503, str(exc), form)
        except kyc.KycStateError as exc:
            return apply_response(request, user, 409, str(exc), form)
        except ValueError as exc:
            return apply_response(request, user, 400, str(exc), form)
        return go('/app/courier/apply')

    def render_offers(request, user, status=200, error=None):
        suspended = False
        try:
            with db() as conn:
                try:
                    offers = kyc.list_offers(conn, user['id'], now(), operations_cfg.offer_radius_m,
                                             operations_cfg.no_courier_minutes)
                except PermissionError:  # suspended: no new orders, but the one in hand still has to arrive
                    offers, suspended = [], True
                    if not order_flow.list_courier_orders(conn, user['id']):
                        raise
                located = conn.execute(text('SELECT 1 FROM courier_positions WHERE courier_id = :c AND '
                                            'recorded_at >= :t'), {'c': user['id'], 't': now() - timedelta(
                                                seconds=kyc.OFFER_POSITION_SECONDS)}).first() is not None
                current = order_flow.list_courier_orders(conn, user['id'])
        except PermissionError:
            raise WebError(403, 'Your courier account is suspended, so you cannot take orders right now.')
        for row in offers:
            row['short'] = row['order_id'][:8]
            row['earn_rwf'] = row['courier_pay_rwf'] + row['tip_rwf']
        for row in current:
            row['short'] = row['id'][:8]
        with db() as conn:
            online = conn.execute(text('SELECT online FROM couriers WHERE user_id = :i'), {'i': user['id']}).scalar()
            name = conn.execute(text('SELECT full_name FROM couriers WHERE user_id = :i'), {'i': user['id']}).scalar()
            report = earnings.courier_earnings(conn, user['id'], now(), web_cfg.utc_offset_minutes)
        today = local_now().date()
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        done_today = sum(1 for d in report['deliveries'] if (d['delivered_at'] + offset).date() == today)
        hour = local_now().hour
        return page(request, 'courier_offers.html', status, offers=offers, current=current, error=error,
                    suspended=suspended,
                    located=located, radius_m=operations_cfg.offer_radius_m,
                    widen_minutes=operations_cfg.no_courier_minutes,
                    online=online, ctab='offers', first=first_name(name), done_today=done_today,
                    today_rwf=report['today_rwf'],
                    greeting='Good morning' if hour < 12 else 'Good afternoon' if hour < 18 else 'Good evening')

    def courier_online_now(user):
        with db() as conn:
            return conn.execute(text('SELECT online FROM couriers WHERE user_id = :i'), {'i': user['id']}).scalar()

    @router.post('/courier/online', dependencies=[Depends(same_origin)])
    def courier_online(request: Request, online: str = Form(''), user: dict = Depends(courier)):
        if online not in ('on', 'off'):
            return render_offers(request, user, 400, 'Choose online or offline.')
        try:
            with db() as conn:
                availability.set_online(conn, user['id'], online == 'on', now())
        except PermissionError:
            raise WebError(403, 'Your courier account is suspended, so you cannot go online right now.')
        return go('/app/courier/offers')

    @router.get('/courier/offers')
    def courier_offers_page(request: Request, user: dict = Depends(courier)):
        return render_offers(request, user)

    @router.post('/courier/offers/{order_id}/accept', dependencies=[Depends(same_origin)])
    def courier_accept(request: Request, order_id: str, user: dict = Depends(courier)):
        try:
            with db() as conn:
                claim_order(conn, user['id'], order_id, now(), operations_cfg.offer_radius_m,
                            operations_cfg.no_courier_minutes)
        except CourierBusy as exc:
            return render_offers(request, user, 409, f'{exc}.')
        except CourierOffline:
            return render_offers(request, user, 409, 'You are offline. Go online to take an order.')
        except NotOffered:
            return render_offers(request, user, 409, 'That order is not offered to you yet. It goes to couriers near the restaurant first.')
        except ClaimUnavailable:
            return render_offers(request, user, 409, 'That order was already taken by another courier.')
        except PermissionError:
            raise WebError(403, 'Your courier account is suspended, so you cannot take orders right now.')
        return go(f'/app/courier/orders/{order_id}')

    def on_apple_device(request):
        # iPadOS reports itself as a Mac, so Macintosh counts too; a Mac opens Apple Maps just as well
        agent = request.headers.get('user-agent', '')
        return any(word in agent for word in ('iPhone', 'iPad', 'iPod', 'Macintosh'))

    def on_computer(request):
        agent = request.headers.get('user-agent', '')
        return 'Windows NT' in agent or 'X11;' in agent  # Android says "Linux; Android", so it is not caught

    def render_delivery(request, user, order_id, status=200, error=None):
        try:
            with db() as conn:
                order = order_flow.get_order(conn, user['id'], order_id)
        except order_flow.OrderNotFound:
            raise WebError(404, 'We could not find that delivery.')
        order['short'] = order['id'][:8]
        order['earn_rwf'] = order['courier_pay_rwf'] + order['tip_rwf']
        request.state.dialer = order['status'] == 'picked_up'  # the page with the Call button (see api.py)
        return page(request, 'courier_order.html', status, order=order, error=error, ctab='offers',
                    online=courier_online_now(user), apple_maps=on_apple_device(request), desktop=on_computer(request))

    @router.get('/courier/orders/{order_id}/map')
    def courier_order_map(order_id: str, user: dict = Depends(courier)):
        """Where the order goes, for the courier carrying it: the customer's spot only between pickup and delivery."""
        try:
            with db() as conn:
                order = order_flow.get_order(conn, user['id'], order_id)
                carrying = order['status'] == 'picked_up'
                data = courier_tracking.order_map(conn, order_id, now(), show_courier=carrying,
                                                  label='Your position', show_dropoff=carrying)
        except order_flow.OrderNotFound:
            raise WebError(404, 'We could not find that delivery.')
        if not carrying:
            data['pins'] = []
        return location_feed(data)

    @router.get('/courier/orders/{order_id}')
    def courier_order_page(request: Request, order_id: str, user: dict = Depends(courier)):
        return render_delivery(request, user, order_id)

    def courier_move(action, target):
        @router.post(f'/courier/orders/{{order_id}}/{action}', dependencies=[Depends(same_origin)])
        def move(request: Request, order_id: str, code: str = Form(''), user: dict = Depends(courier)):
            refused = None
            try:
                with db() as conn:  # a refused code is caught inside, so the wrong try is kept
                    try:
                        order_flow.move_order(conn, user['id'], order_id, target, code=code,
                                              require_code=app.state.handover_codes)
                    except handover.CodeRefused as exc:
                        refused = exc
            except order_flow.OrderNotFound:
                raise WebError(404, 'We could not find that delivery.')
            except (InvalidTransition, RoleNotAllowed):
                return render_delivery(request, user, order_id, 409, 'That step is not available right now.')
            if refused:
                return render_delivery(request, user, order_id, 429 if refused.locked else 400, str(refused))
            return go(f'/app/courier/orders/{order_id}')

    courier_move('picked-up', 'picked_up')
    courier_move('delivered', 'delivered')

    @router.post('/courier/orders/{order_id}/call', dependencies=[Depends(same_origin)])
    def courier_call_customer(request: Request, order_id: str, user: dict = Depends(courier)):
        """Logs the call and hands the phone's dialer the number; the delivery page itself never shows it. A POST, so
        a link, a prefetch or another site cannot log a call or read the number."""
        try:
            with db() as conn:
                phone = order_flow.customer_number_for_call(conn, user['id'], order_id)
        except order_flow.OrderNotFound:
            raise WebError(404, 'We could not find that delivery.')
        except order_flow.CallNotAvailable as exc:
            return render_delivery(request, user, order_id, 409, str(exc))
        return RedirectResponse(f'tel:{phone}', status_code=303, headers={'Cache-Control': 'no-store'})

    def whole_or_none(raw):
        return int(raw) if LOCATION_WHOLE.fullmatch(raw) else None

    @router.post('/courier/position', dependencies=[Depends(same_origin)])
    def courier_position(lat: str = Form(''), lng: str = Form(''), accuracy: str = Form(''),
                         user: dict = Depends(courier)):
        """The courier's phone sends where it is, while they are online or on a delivery. JSON back, because a
        script calls this, not a person."""
        if not (LOCATION_NUMBER.fullmatch(lat) and LOCATION_NUMBER.fullmatch(lng)) or (
                accuracy and whole_or_none(accuracy) is None):
            return JSONResponse({'error': 'That is not a valid location.'}, status_code=400)
        try:
            with db() as conn:
                courier_tracking.record_position(conn, user['id'], float(lat), float(lng),
                                                 whole_or_none(accuracy) if accuracy else None, now())
        except ValueError:
            return JSONResponse({'error': 'That is not a valid location.'}, status_code=400)
        except courier_tracking.NotSharing:
            return JSONResponse({'error': 'You are offline, so your location is not shared.'}, status_code=409)
        return JSONResponse({'ok': True}, headers={'Cache-Control': 'no-store'})

    @router.get('/courier/notifications')
    def courier_inbox(request: Request, user: dict = Depends(courier)):
        return inbox(request, user, ctab='offers', back='/app/courier/offers', online=courier_online_now(user))

    @router.get('/courier/earnings')
    def courier_earnings_page(request: Request, user: dict = Depends(courier)):
        offset = web_cfg.utc_offset_minutes
        with db() as conn:
            report = earnings.courier_earnings(conn, user['id'], now(), offset)
            statement = payouts.courier_statement(conn, user['id'], limit=10)
        stamp_payouts(statement['payouts'])
        for row in report['deliveries']:
            row['short'] = row['id'][:8]
            row['when'] = (row['delivered_at'] + timedelta(minutes=offset)).strftime('%d %b, %H:%M')
        return page(request, 'courier_earnings.html', report=report, statement=statement, labels=PAYOUT_LABEL,
                    ctab='earnings', online=courier_online_now(user),
                    week=charts.bars(charts.days(charts.by_local_day(
                        [(d['delivered_at'], d['earned_rwf']) for d in report['deliveries']], offset), local_now().date())))

    @router.get('/courier/profile')
    def courier_profile_page(request: Request, user: dict = Depends(courier)):
        with db() as conn:
            application = kyc.get_application(conn, user['id'])
        return page(request, 'courier_profile.html', user=user, application=application,
                    vehicle=VEHICLE_LABEL.get(application['vehicle'], application['vehicle']), ctab='profile',
                    online=courier_online_now(user))

    # --- admin: live operations (board A02) ------------------------------------------------------------
    @router.get('/admin/operations')
    def admin_operations(request: Request, user: dict = Depends(admin)):
        with db() as conn:
            report = stats.admin_stats(conn, user['id'], now(), operations_cfg, payments_cfg)
            week = stats.trend(conn, user['id'], now(), web_cfg.utc_offset_minutes)
            top = stats.top_restaurants(conn, user['id'])
            prompt = stats.on_time(conn, now(), operations_cfg.late_order_minutes)
        report['scanner'] = {'state': scanning.status(app.state.scanner)}
        roads = app.state.road_router  # outside the database transaction: the check may wait for the router
        report['roads'] = {'state': 'off' if roads is None else 'ok' if roads.healthy() else 'down',
                           'margin': f'{delivery_cfg.safety_margin_bps / 100:g}%'}
        for row in top:
            row['rating'] = dish_details.rating_text(row['rating_tenths'])
            row['photo'] = stand_in_photo(row['id'])
        today = local_now().date()
        return page(request, 'admin_operations.html', report=report, labels=BOARD_STATUS_LABEL,
                    alerts=ALERT_LABEL, atab='operations', badges=admin_badges(user, report), top=top, prompt=prompt,
                    orders_week=charts.line(charts.days(week['orders'], today)),
                    revenue_week=charts.bars(charts.days(week['revenue'], today)))

    # --- admin: search and one order ----------------------------------------------------------------------
    ORDER_EVENT_LABEL = {**BOARD_STATUS_LABEL, 'courier_assigned': 'Courier assigned',
                         'courier_released': 'Courier let it go', 'customer_called': 'Courier called the customer',
                         'handover_by_admin': 'Completed by an admin without the code'}
    PAYMENT_STATUS_LABEL = {'unpaid': 'Not paid', 'pending': 'Payment pending', 'paid': 'Paid', 'failed': 'Payment failed',
                            'refund_pending': 'Refund due', 'refunded': 'Refunded'}

    @router.get('/admin/search')
    def admin_search_page(request: Request, q: str = '', user: dict = Depends(admin)):
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        try:
            query = admin_search.clean(q)
        except admin_search.SearchError as exc:
            return page(request, 'admin_search.html', 400, q=q[:admin_search.MAX_LENGTH], query='', found=None,
                        error=str(exc), atab='search')
        with db() as conn:
            found = admin_search.search(conn, query)
        for row in found['orders']:
            row['short'] = row['id'][:8]
            row['stamp'] = (row['created_at'] + offset).strftime('%d %b, %H:%M')
        return page(request, 'admin_search.html', q=q, query=query, found=found,
                    total=sum(len(v) for v in found.values()), labels=BOARD_STATUS_LABEL,
                    pay_labels=PAYMENT_STATUS_LABEL, kyc=KYC_TABS, vehicles=VEHICLE_LABEL, atab='search')

    @router.get('/admin/orders/{order_id}')
    def admin_order_page(request: Request, order_id: str, user: dict = Depends(admin)):
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        with db() as conn:
            try:
                order = order_flow.get_order(conn, user['id'], order_id)
            except order_flow.OrderNotFound:
                raise WebError(404, 'We could not find that order.')
            timeline = admin_search.order_timeline(conn, order_id)
            courier = conn.execute(text('SELECT full_name FROM couriers WHERE user_id = :i'),
                                   {'i': order['courier_id']}).scalar() if order['courier_id'] else None
            skipped = conn.execute(text('SELECT pickup_override_reason, delivery_override_reason FROM order_handovers '
                                        'WHERE order_id = :o'), {'o': order_id}).mappings().first()
        for step in timeline:
            step['label'] = ORDER_EVENT_LABEL.get(step['event'], step['event'].replace('_', ' ').capitalize())
            step['stamp'] = (step['created_at'] + offset).strftime('%d %b, %H:%M')
        split = {'restaurant_rwf': order['subtotal_rwf'] - order['commission_rwf'],
                 'courier_rwf': order['courier_pay_rwf'] + order['tip_rwf']}
        return page(request, 'admin_order.html', order=order, short=order['id'][:8], timeline=timeline,
                    courier=courier, split=split, skipped=skipped, labels=BOARD_STATUS_LABEL, pay_labels=PAYMENT_STATUS_LABEL,
                    stamp=(order['created_at'] + offset).strftime('%d %b %Y, %H:%M'), atab='search')

    @router.post('/admin/orders/{order_id}/handover', dependencies=[Depends(same_origin)])
    def admin_handover(request: Request, order_id: str, reason: str = Form(''), user: dict = Depends(admin)):
        """Complete a pickup or delivery whose code cannot be had."""
        try:
            with db() as conn:
                order_flow.complete_without_code(conn, user['id'], order_id, reason)
        except order_flow.OrderNotFound:
            raise WebError(404, 'We could not find that order.')
        except InvalidTransition as exc:
            raise WebError(409, str(exc))
        except ValueError as exc:
            raise WebError(400, str(exc))
        return go(f'/app/admin/orders/{quote(order_id, safe="")}')

    # --- admin: where the couriers are -------------------------------------------------------------------
    @router.get('/admin/map')
    def admin_map_page(request: Request, user: dict = Depends(admin)):
        return page(request, 'admin_map.html', atab='map')

    @router.get('/admin/map/positions')
    def admin_map_feed(user: dict = Depends(admin)):
        with db() as conn:
            data = courier_tracking.live_map(conn, now())
        return location_feed(data)

    # --- admin: the sign-in trail ----------------------------------------------------------------------
    @router.get('/admin/sign-ins')
    def admin_sign_ins(request: Request, phone: str = '', event: str = '', before_id: str = '', ip: str = '',
                       user: dict = Depends(admin)):
        shown = {'phone': phone.strip(), 'event': event, 'ip': ip.strip()}
        try:
            raw = before_id.strip()
            if raw and not (raw.isascii() and raw.isdigit() and len(raw) <= 18):
                raise ValueError('Use a whole number for the "before" id, or leave it empty.')
            cursor = int(raw) if raw else None
            with db() as conn:
                result = auth_trail.list_auth_events(conn, user['id'], shown['phone'] or None, event or None, cursor, 50,
                                                  shown['ip'] or None)
        except ValueError as exc:
            return page(request, 'admin_sign_ins.html', 400, events=[], older=None, error=str(exc), form=shown,
                        event_labels=AUTH_EVENT_LABEL, atab='sign_ins', kept_days=app.state.retention.auth_events_days)
        for row in result['events']:
            row['when'] = local_time(row['created_at'])
            row['label'] = AUTH_EVENT_LABEL[row['event']]
        older = None
        if result['next_before_id'] is not None:
            older = '/app/admin/sign-ins?' + urlencode({k: v for k, v in
                                                        {**shown, 'before_id': result['next_before_id']}.items() if v})
        return page(request, 'admin_sign_ins.html', events=result['events'], older=older, error=None, form=shown,
                    event_labels=AUTH_EVENT_LABEL, atab='sign_ins', kept_days=app.state.retention.auth_events_days)

    # --- admin: courier verification (board A01) ---------------------------------------------------
    def local_date(moment):
        return (moment + timedelta(minutes=web_cfg.utc_offset_minutes)).strftime('%d %b %Y')

    def local_time(moment):
        return (moment + timedelta(minutes=web_cfg.utc_offset_minutes)).strftime('%d %b %Y %H:%M')

    def applications(user, status=None):
        with db() as conn:
            rows = kyc.list_applications(conn, user['id'], status)
        for row in rows:
            row['vehicle_label'] = VEHICLE_LABEL.get(row['vehicle'], row['vehicle'])
            row['submitted'] = local_date(row['submitted_at'])
            row['docs'] = [(DOCUMENT_LABEL[k], k, row['documents'][k]) for k in ('id', 'selfie', 'licence')
                           if k in row['documents']]
            row['has_typed_refs'] = any(not ref.startswith(documents.REF_PREFIX) for _, _, ref in row['docs'])
        return rows

    # --- admin: restaurants applying to join ----------------------------------------------------------------
    def render_restaurant_queue(request, user, status='pending', code=200, error=None, typed=None):
        with db() as conn:
            rows = onboarding.list_applications(conn, user['id'], status)
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        for row in rows:
            row['submitted'] = (row['submitted_at'] + offset).strftime('%d %b %Y, %H:%M')
            row['area'] = nearest_area(row['lat'], row['lng'])
        cfg = app.state.onboarding
        return page(request, 'admin_restaurants.html', code, rows=rows, current=status, tabs=RESTAURANT_TABS,
                    error=error, typed=typed or {}, suggested=f'{cfg.default_commission_bps / 100:g}',
                    ceiling=f'{cfg.max_commission_bps / 100:g}', atab='restaurants')

    def nearest_area(lat, lng):
        """The listed area nearest a point, to name where an applicant is without a map."""
        if not web_cfg.areas:
            return None
        return min(web_cfg.areas, key=lambda a: (a.lat - lat) ** 2 + (a.lng - lng) ** 2).name

    @router.get('/admin/restaurants')
    def admin_restaurants(request: Request, status: str = 'pending', user: dict = Depends(admin)):
        if status not in RESTAURANT_TABS:
            return render_restaurant_queue(request, user, 'pending', 400, 'That is not a status we know.')
        return render_restaurant_queue(request, user, status)

    @router.post('/admin/restaurants/{user_id}/approve', dependencies=[Depends(same_origin)])
    def admin_approve_restaurant(request: Request, user_id: str, commission: str = Form(''),
                                 user: dict = Depends(admin)):
        try:
            bps = onboarding.parse_percent(commission, app.state.onboarding)
            with db() as conn:
                onboarding.approve(conn, user['id'], user_id, bps, app.state.onboarding, now())
        except onboarding.ApplicationNotFound:
            raise WebError(404, 'We could not find that application.')
        except onboarding.ApplicationStateError as exc:
            return render_restaurant_queue(request, user, 'pending', 409, str(exc))
        except ValueError as exc:
            return render_restaurant_queue(request, user, 'pending', 400, str(exc), {user_id: commission})
        return go('/app/admin/restaurants?status=approved')

    @router.post('/admin/restaurants/{user_id}/reject', dependencies=[Depends(same_origin)])
    def admin_reject_restaurant(request: Request, user_id: str, reason: str = Form(''), user: dict = Depends(admin)):
        try:
            with db() as conn:
                onboarding.reject(conn, user['id'], user_id, reason, now())
        except onboarding.ApplicationNotFound:
            raise WebError(404, 'We could not find that application.')
        except onboarding.ApplicationStateError as exc:
            return render_restaurant_queue(request, user, 'pending', 409, str(exc))
        except ValueError as exc:
            return render_restaurant_queue(request, user, 'pending', 400, str(exc))
        return go('/app/admin/restaurants')

    # --- admin: promo codes ----------------------------------------------------------------------------------
    PROMO_STATES = {'on': 'On', 'scheduled': 'Starts later', 'expired': 'Ended', 'used_up': 'Used up',
                    'off': 'Switched off'}

    def render_promos(request, user, code=200, error=None, typed=None):
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        with db() as conn:
            rows = promos.listed(conn, user['id'], now())
        for p in rows:
            first = (p['starts_at'] + offset).strftime('%d %b')
            last = (p['ends_at'] + offset - timedelta(days=1)).strftime('%d %b %Y')  # ends at the end of that day
            p['dates'] = f'{first} to {last}'
            if p['percent_bps'] is not None:
                p['percent'] = f'{p["percent_bps"] / 100:g}%'
        cfg = app.state.promos
        return page(request, 'admin_promos.html', code, rows=rows, error=error, typed=typed or {},
                    cfg=cfg, max_percent=f'{cfg.max_percent_bps / 100:g}', states=PROMO_STATES,
                    today=(now() + offset).date().isoformat(), atab='promos')

    @router.get('/admin/promos')
    def admin_promos(request: Request, user: dict = Depends(admin)):
        return render_promos(request, user)

    @router.post('/admin/promos', dependencies=[Depends(same_origin)])
    async def admin_create_promo(request: Request, user: dict = Depends(admin)):
        form = await request.form()
        typed = {k: str(form.get(k, ''))[:40] for k in ('code', 'kind', 'amount', 'percent', 'max_discount',
                                                         'min_food', 'starts', 'ends', 'max_uses', 'first_order')}
        try:
            fields_ = promos.parse_form(typed, app.state.promos, web_cfg.utc_offset_minutes)
            with db() as conn:
                promos.create(conn, user['id'], fields_)
        except promos.DuplicateCode as exc:
            return render_promos(request, user, 409, str(exc), typed)
        except ValueError as exc:
            return render_promos(request, user, 400, str(exc), typed)
        return go('/app/admin/promos')

    def switch_promo(promo_id, user, active):
        try:
            with db() as conn:
                promos.set_active(conn, user['id'], promo_id, active)
        except promos.PromoNotFound:
            raise WebError(404, 'We could not find that promo code.')
        return go('/app/admin/promos')

    @router.post('/admin/promos/{promo_id}/on', dependencies=[Depends(same_origin)])
    def admin_promo_on(promo_id: str, user: dict = Depends(admin)):
        return switch_promo(promo_id, user, True)

    @router.post('/admin/promos/{promo_id}/off', dependencies=[Depends(same_origin)])
    def admin_promo_off(promo_id: str, user: dict = Depends(admin)):
        return switch_promo(promo_id, user, False)

    # --- admin: settings (app/settings.py) -------------------------------------------------------------------
    SAVED = {**settings.GROUPS, 'commission': 'Commission', 'commission_same': 'Commission'}

    def render_settings(request, code=200, errors=None, group=None, typed=None, commission_for=None, loaded=None):
        store = app.state.settings
        groups = settings.groups(store)
        for g in groups:  # what the admin typed stays in the form they sent back
            for item in g['items']:
                item['loaded'] = (loaded or {}).get(item['key'], item['value']) if g['key'] == group else item['value']
            if g['key'] == group and typed:
                for item in g['items']:
                    item['value'] = typed.get(item['key'], item['value'])
        with db() as conn:
            shops = settings.restaurants(conn)
            changes = settings.history(conn)
        stamp(changes, '%d %b %Y, %H:%M', 'changed_at')
        saved = request.query_params.get('saved')
        return page(request, 'admin_settings.html', code, groups=groups, errors=errors or [], error_group=group,
                    shops=shops, changes=changes, commission_for=commission_for, typed=typed or {},
                    ceiling=min(app.state.onboarding.max_commission_bps, settings.COMMISSION.hi),
                    saved_group=saved if saved in SAVED else None, atab='settings')

    @router.get('/admin/settings')
    def admin_settings(request: Request, user: dict = Depends(admin)):
        return render_settings(request)

    @router.post('/admin/settings/restaurants/{restaurant_id}/commission', dependencies=[Depends(same_origin)])
    def admin_set_commission(request: Request, restaurant_id: str, commission: str = Form(''), reason: str = Form(''),
                             user: dict = Depends(admin)):
        try:
            with db() as conn:
                changed = settings.set_commission(conn, restaurant_id, commission[:20],
                                                  app.state.onboarding.max_commission_bps, user['id'], reason, now())
        except settings.RestaurantNotFound:
            raise WebError(404, 'We could not find that restaurant.')
        except settings.SettingsError as exc:
            return render_settings(request, 400, exc.messages, 'commission', {'commission': commission[:20],
                                                                              'reason': reason[:400]}, restaurant_id)
        return go(f"/app/admin/settings?saved={'commission' if changed else 'commission_same'}#commissions")

    @router.post('/admin/settings/{group}', dependencies=[Depends(same_origin)])
    async def admin_save_settings(request: Request, group: str, user: dict = Depends(admin)):
        if group not in settings.GROUPS:
            raise WebError(404, 'There is no such group of settings.')
        form = await request.form()
        typed = {s.key: str(form[s.key])[:4000] for s in settings.SETTINGS if s.group == group and s.key in form}
        loaded = {s.key: str(form[f'was:{s.key}'])[:4000] for s in settings.SETTINGS
                  if s.group == group and f'was:{s.key}' in form}
        reason = str(form.get('reason', ''))[:400]
        try:
            with db() as conn:
                settings.save(conn, app.state.settings, group, typed, user['id'], reason, now(), loaded or None)
        except settings.SettingsConflict as exc:
            app.state.settings.invalidate()
            return render_settings(request, 409, exc.messages, group, {**typed, 'reason': reason}, loaded=loaded)
        except settings.SettingsError as exc:
            return render_settings(request, 400, exc.messages, group, {**typed, 'reason': reason}, loaded=loaded)
        app.state.settings.invalidate()  # this site at once; the others within a few seconds
        return go(f'/app/admin/settings?saved={group}#{group}')

    # --- admin: paying restaurants and couriers ---------------------------------------------------------------
    def render_payouts(request, user, code=200, error=None):
        with db() as conn:
            owed = payouts.balances(conn, user['id'])
            latest = payouts.recent(conn, user['id'])
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        for row in latest:
            row['when'] = (row['created_at'] + offset).strftime('%d %b, %H:%M')
        return page(request, 'admin_payouts.html', code, owed=owed, latest=latest, error=error,
                    labels=PAYOUT_LABEL, demo=simulated_payments, atab='payouts')

    # --- admin: refunds (app/refunds.py) ------------------------------------------------------------------
    def render_refunds(request, user, code=200, error=None, typed=None, typed_for=None):
        with db() as conn:
            owed = refunds.due(conn, user['id'])
            latest = refunds.recent(conn, user['id'])
        offset = timedelta(minutes=web_cfg.utc_offset_minutes)
        for row, moment in [(r, 'since') for r in owed] + [(r, 'created_at') for r in latest]:
            row['when'] = (row[moment] + offset).strftime('%d %b, %H:%M')
        return page(request, 'admin_refunds.html', code, owed=owed, latest=latest, error=error, typed=typed or {},
                    typed_for=typed_for, atab='refunds')

    @router.get('/admin/refunds')
    def admin_refunds(request: Request, user: dict = Depends(admin)):
        return render_refunds(request, user)

    @router.post('/admin/refunds/{payment_id}', dependencies=[Depends(same_origin)])
    def admin_record_refund(request: Request, payment_id: str, reason: str = Form(''), reference: str = Form(''),
                            user: dict = Depends(admin)):
        typed = {'reason': reason[:300], 'reference': reference[:100]}
        try:
            with db() as conn:
                refunds.record(conn, user['id'], payment_id, reason, reference, now())
        except refunds.PaymentNotFound:
            raise WebError(404, 'We could not find that payment.')
        except refunds.RefundStateError as exc:
            return render_refunds(request, user, 409, str(exc))
        except ValueError as exc:
            return render_refunds(request, user, 400, str(exc), typed, payment_id)
        return go('/app/admin/refunds')

    # --- admin: review comments ---------------------------------------------------------------------------
    @router.get('/admin/reviews')
    def admin_reviews_page(request: Request, user: dict = Depends(admin)):
        with db() as conn:
            rows = reviews.admin_reviews(conn)
        return page(request, 'admin_reviews.html', rows=stamp(rows, '%d %b %Y'), atab='reviews')

    def moderate(hidden):
        @router.post(f"/admin/reviews/{{order_id}}/{'hide' if hidden else 'show'}", dependencies=[Depends(same_origin)])
        def set_review_hidden(order_id: str, user: dict = Depends(admin)):
            try:
                with db() as conn:
                    reviews.set_hidden(conn, user['id'], order_id, hidden)
            except reviews.ReviewNotFound:
                raise WebError(404, 'We could not find that review.')
            return go('/app/admin/reviews')

    moderate(True)
    moderate(False)

    @router.get('/admin/payouts')
    def admin_payouts(request: Request, user: dict = Depends(admin)):
        return render_payouts(request, user)

    if simulated_payments:  # stands in for the provider's answer, which a real provider sends by itself
        def demo_settle(outcome):
            @router.post(f'/admin/payouts/{{payout_id}}/demo-{outcome}', dependencies=[Depends(same_origin)])
            def settle(payout_id: str, user: dict = Depends(admin)):
                try:
                    with db() as conn:
                        payouts.apply_outcome(conn, payout_id, outcome, now(),
                                              'Marked failed in the demo' if outcome == 'failed' else None)
                except payouts.PayeeNotFound:
                    raise WebError(404, 'We could not find that payout.')
                except payouts.PayoutStateError as exc:
                    raise WebError(409, str(exc))
                return go('/app/admin/payouts')

        demo_settle('paid')
        demo_settle('failed')

    @router.post('/admin/payouts/{kind}/{payee_id}', dependencies=[Depends(same_origin)])
    def admin_pay(request: Request, kind: str, payee_id: str, user: dict = Depends(admin)):
        if kind not in payouts.KINDS:
            raise WebError(404, 'We could not find that page.')
        try:
            with db() as conn:
                sent = payouts.pay(conn, provider, user['id'], kind, payee_id, now())
        except payouts.PayeeNotFound:
            raise WebError(404, f'We could not find that {kind}.')
        except payouts.PayoutStateError as exc:
            return render_payouts(request, user, 409, str(exc))
        if sent['status'] == 'failed':
            return render_payouts(request, user, 502, f'The payout failed: {sent["failure_reason"]}. '
                                                      'The money is still owed; try again later.')
        return go('/app/admin/payouts')

    def render_queue(request, user, status, code=200, error=None):
        return page(request, 'admin_couriers.html', code, rows=applications(user, status), current=status,
                    tabs=KYC_TABS, error=error, atab='couriers')

    @router.get('/admin/couriers')
    def admin_queue(request: Request, status: str = 'pending', user: dict = Depends(admin)):
        if status not in KYC_TABS:
            return render_queue(request, user, 'pending', 400, 'That is not a status we know.')
        return render_queue(request, user, status)

    def find_applicant(user, courier_id):
        match = [r for r in applications(user) if r['user_id'] == courier_id]
        if not match:
            raise WebError(404, 'We could not find that applicant.')
        return match[0]

    def render_applicant(request, user, courier_id, code=200, error=None):
        return page(request, 'admin_courier.html', code, c=find_applicant(user, courier_id), error=error,
                    atab='couriers')

    @router.get('/admin/couriers/{courier_id}')
    def admin_applicant(request: Request, courier_id: str, user: dict = Depends(admin)):
        return render_applicant(request, user, courier_id)

    @router.get('/admin/couriers/{courier_id}/documents/{kind}')
    def admin_document(courier_id: str, kind: str, user: dict = Depends(admin)):
        try:
            with db() as conn:
                found = documents.read_application_document(conn, user['id'], courier_id, kind)
        except documents.UploadError:
            found = None
        if found is None:
            raise WebError(404, 'We could not find that photo.')
        return Response(found['data'], media_type=found['content_type'], headers=documents.SAFE_HEADERS)

    def admin_decision(action, function):
        @router.post(f'/admin/couriers/{{courier_id}}/{action}', dependencies=[Depends(same_origin)])
        def decide(request: Request, courier_id: str, reason: str = Form(''), user: dict = Depends(admin)):
            find_applicant(user, courier_id)  # 404 for someone who never applied
            try:
                with db() as conn:
                    function(conn, user['id'], courier_id, reason, now())
            except kyc.KycStateError as exc:
                return render_applicant(request, user, courier_id, 409, str(exc))
            except ValueError as exc:
                return render_applicant(request, user, courier_id, 400, str(exc))
            return go('/app/admin/couriers')

    for action, function in (('approve', kyc.approve_courier), ('reject', kyc.reject_courier),
                             ('suspend', kyc.suspend_courier), ('reinstate', kyc.reinstate_courier)):
        admin_decision(action, function)

    app.mount('/app/static', RevalidatedStaticFiles(directory=str(HERE / 'static')), name='web-static')
