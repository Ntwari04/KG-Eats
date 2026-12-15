"""The network address a request came from, for the sign-in trail.

from_request() decides the address from the direct connection and, behind reverse proxies, from X-Forwarded-For.
Each proxy appends the address it saw, so only entries counted from the RIGHT can be trusted; anything a visitor
puts at the front of the header is ignored. `hops` is how many proxies sit in front of the app (KE_FORWARDED_HOPS,
default 0 = none, and the header is then ignored altogether). An address that cannot be read is None: the address is
a record, never a condition of signing in.

`current` holds the address of the request being served. api.create_app sets it for each request; audit
.record_auth_event reads it. Outside a request (the sweep, a script, a test calling the service) it is None.
"""
import ipaddress
import re
from contextvars import ContextVar

MAX_HOPS = 10
_MAX_HEADER = 2048

current = ContextVar('client_ip', default=None)


def _clean(text):
    """The address written one way, or None if `text` is not exactly one address."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text or '%' in text:  # no interface scopes
        return None
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def from_request(peer, forwarded_for, hops):
    """The client's address, or None. `peer` is the direct connection, `forwarded_for` the X-Forwarded-For header."""
    if hops == 0:
        return _clean(peer)
    if not forwarded_for or len(forwarded_for) > _MAX_HEADER:
        return None
    entries = forwarded_for.split(',')
    if len(entries) < hops:
        return None
    return _clean(entries[-hops])


def hops_from_env(env):
    """KE_FORWARDED_HOPS: how many reverse proxies are in front of the app, 0 to 10 (default 0)."""
    raw = env.get('KE_FORWARDED_HOPS')
    if raw is None:
        return 0
    if not re.fullmatch(r'[0-9]{1,2}', raw, re.ASCII) or str(int(raw)) != raw or int(raw) > MAX_HOPS:
        raise ValueError(f'KE_FORWARDED_HOPS must be a whole number from 0 to {MAX_HOPS}, written plainly')
    return int(raw)
