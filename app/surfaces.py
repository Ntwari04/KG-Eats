"""One site per audience.

Kigali Eats has four kinds of people (customers, restaurants, couriers, admins) and one codebase. A server started with
a *surface* serves only the pages and API routes for that audience, so the admin screens do not exist on the customer's
site and the other way round:

    KE_SURFACE=customer | restaurant | courier | admin      (unset or "all": every screen, as before)

Each surface also keeps its sign-in in its own cookie (ke_session_<surface>). A browser shares cookies between ports on
one host, so without this, signing in on the courier site would sign you out of the admin site next door.

Which paths belong to which site is decided here and nowhere else, by `allows`. The tests walk every route the app has
and fail if one is on no site, or is on a site that cannot sign in the role the route needs.
"""
import re

SITES = ('customer', 'restaurant', 'courier', 'admin')
SURFACES = ('all',) + SITES

# who may sign in where. A new courier or restaurant owner signs up as a customer, then applies on that site.
_SIGN_IN = {'customer': frozenset({'customer'}), 'restaurant': frozenset({'restaurant', 'customer'}),
            'courier': frozenset({'courier', 'customer'}), 'admin': frozenset({'admin'})}
# the admin site only serves accounts that already exist: it never makes a new customer account. The courier and
# restaurant sites do, because that is how someone new applies.
_MAKES_ACCOUNTS = frozenset({'all', 'customer', 'courier', 'restaurant'})

_HOME = {'restaurant': '/app/restaurant/dashboard', 'courier': '/app/courier/offers', 'admin': '/app/admin/operations'}

# on every site: sign in and out, the privacy notice, the app's own files, health, who-am-i, and the docs pages
# (which only exist at all when the operator switched them on)
_SHARED_EXACT = frozenset({'/', '/health', '/me', '/docs', '/redoc', '/openapi.json', '/app/sign-in', '/app/verify',
                           '/app/sign-out', '/app/sign-out-everywhere', '/app/privacy',
                           '/app/sw.js'})  # the service worker that shows phone notifications
# switching phone notifications on and off: on every site with an inbox (the admin site has none)
_INBOX_EXACT = frozenset({'/app/push/subscribe', '/app/push/unsubscribe'})
_SHARED_PREFIX = ('/auth/', '/app/static/', '/app/dish-photos/')  # dish photos sit on public menus
_STAFF = (('/app/admin', 'admin'), ('/admin', 'admin'), ('/app/restaurant', 'restaurant'), ('/restaurant', 'restaurant'),
          ('/app/courier', 'courier'), ('/courier', 'courier'),
          ('/payments', 'admin'))  # the test-only route that forces a payment outcome is an admin tool
_CUSTOMER_API = ('/me/start', '/orders', '/quotes', '/restaurants', '/favourites', '/notifications')
_OWNER_LOCATION = re.compile(r'^/restaurants/[^/]+/location$')


def parse(value):
    if value not in SURFACES:
        raise ValueError('KE_SURFACE must be one of: ' + ', '.join(SURFACES))
    return value


def from_env(env):
    raw = env.get('KE_SURFACE')
    return parse(raw) if raw else 'all'


def session_cookie(surface):
    return 'ke_session' if surface == 'all' else f'ke_session_{surface}'


def sign_in_roles(surface):
    """The roles that may sign in on this site, or None for every role."""
    return None if surface == 'all' else _SIGN_IN[surface]


def creates_accounts(surface):
    return surface in _MAKES_ACCOUNTS


def landing(surface, role):
    if role == 'customer' and surface == 'courier':
        return '/app/courier/apply'
    if role == 'customer' and surface == 'restaurant':
        return '/app/restaurant/apply'
    return _HOME.get(role, '/app/')


def home(surface):
    """The page the error screens' "Go to home" button opens: one this site really has."""
    return _HOME.get(surface, '/app/')


def _under(path, prefix):
    return path == prefix or path.startswith(prefix + '/')


def allows(surface, method, path):
    """Does this site serve this path? A path nobody listed is refused on every site but "all"."""
    if surface == 'all':
        return True
    if path in _SHARED_EXACT or path.startswith(_SHARED_PREFIX):
        return True
    if path in _INBOX_EXACT:
        return surface != 'admin'
    if method == 'PATCH' and _OWNER_LOCATION.match(path):
        return surface == 'restaurant'
    for prefix, site in _STAFF:
        if _under(path, prefix):
            return surface == site
    if _under(path, '/app') or any(_under(path, p) for p in _CUSTOMER_API):
        return surface == 'customer'
    return False
