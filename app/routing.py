"""Road distances from an OSRM server (https://project-osrm.org), with the straight line as the fallback.

KE_ROUTING_URL      the OSRM server, such as http://osrm:5000. Unset means no road routing: every distance is the
                    straight line plus delivery.json safety_margin_bps, as before.
KE_ROUTING_TIMEOUT  seconds to wait for an answer (default 2). A slow or failed answer is treated as no answer.

The router only measures; app/delivery.py turns metres into the billed distance and app/quoting.py picks road or
straight line for each restaurant. One request asks for every restaurant at once (OSRM's table service), and answers
are kept for ten minutes, so the quote a customer sees and the order they place a moment later use the same number.
Only coordinates are sent, and only to the server named here (in production, our own container).
"""
import logging
import math
import threading
import time
from urllib.parse import urlsplit

import httpx

ENV_URL, ENV_TIMEOUT = 'KE_ROUTING_URL', 'KE_ROUTING_TIMEOUT'
DEFAULT_TIMEOUT = 2.0
CACHE_SECONDS, CACHE_SIZE = 600, 5000
HEALTH_SECONDS = 60
_HEALTH_POINTS = ((-1.9441, 30.0619), (-1.9536, 30.0928))  # two points in central Kigali, for the health check
log = logging.getLogger('kigali_eats.routing')


def _key(point):
    return round(point[0], 5), round(point[1], 5)  # about a metre: the same pin, give or take a fingertip


class OsrmRouter:
    def __init__(self, base_url, timeout=DEFAULT_TIMEOUT, transport=None, clock=time.monotonic):
        self.base_url = check_url(base_url)
        self.timeout = timeout
        self._client = httpx.Client(timeout=timeout, transport=transport)
        self._clock = clock
        self._cache = {}  # (origin, destination) -> (metres or None, stored at)
        self._lock = threading.Lock()
        self._health = None  # (healthy, checked at)

    def road_metres(self, origins, destination):
        """Road metres from each origin to the destination, as a list in the same order: a whole number, or None
        where OSRM found no road. Returns None (not a list) when the server did not answer properly."""
        destination = _key(destination)
        origins = [_key(o) for o in origins]
        now = self._clock()
        found, missing = {}, []
        with self._lock:
            for o in origins:
                hit = self._cache.get((o, destination))
                if hit is not None and now - hit[1] < CACHE_SECONDS:
                    found[o] = hit[0]
                elif o not in missing:
                    missing.append(o)
        if missing:
            answered = self._table(missing, destination)
            if answered is None:
                return None
            with self._lock:
                if len(self._cache) + len(missing) > CACHE_SIZE:
                    self._cache.clear()
                for o, metres in zip(missing, answered):
                    self._cache[(o, destination)] = (metres, now)
                    found[o] = metres
        return [found[o] for o in origins]

    def _table(self, origins, destination):
        points = list(origins) + [destination]
        coords = ';'.join(f'{lng:.5f},{lat:.5f}' for lat, lng in points)  # OSRM wants longitude first
        sources = ';'.join(str(i) for i in range(len(origins)))
        url = (f'{self.base_url}/table/v1/driving/{coords}'
               f'?sources={sources}&destinations={len(origins)}&annotations=distance')
        try:
            response = self._client.get(url)
            response.raise_for_status()
            body = response.json()
            if body.get('code') != 'Ok':
                raise ValueError(f'OSRM said {body.get("code")!r}')
            rows = body['distances']
            if len(rows) != len(origins):
                raise ValueError('OSRM answered for the wrong number of places')
            out = []
            for row in rows:
                value = row[0]
                if value is None:
                    out.append(None)
                elif type(value) in (int, float) and math.isfinite(value) and value >= 0:
                    out.append(int(value + 0.5))
                else:
                    raise ValueError('OSRM sent a distance that is not a number')
            return out
        except Exception as exc:  # a router outage must never stop ordering: the caller uses the straight line
            log.warning('road routing failed, using the straight line: %s', type(exc).__name__)
            return None

    def healthy(self):
        """Whether the server answers a real question; checked at most once a minute."""
        now = self._clock()
        if self._health is None or now - self._health[1] >= HEALTH_SECONDS:
            answer = self._table([_HEALTH_POINTS[0]], _HEALTH_POINTS[1])
            self._health = (answer is not None and answer[0] is not None, now)
        return self._health[0]


def check_url(url):
    parts = urlsplit(url or '')
    if parts.scheme not in ('http', 'https') or not parts.netloc or parts.query or parts.fragment:
        raise ValueError(f'{ENV_URL} must look like http://osrm:5000')
    return url.rstrip('/')


def from_env(env):
    """An OsrmRouter from KE_ROUTING_URL and KE_ROUTING_TIMEOUT, or None when no URL is set. ValueError if bad."""
    url = (env.get(ENV_URL) or '').strip()
    if not url:
        return None
    raw = (env.get(ENV_TIMEOUT) or '').strip()
    try:
        timeout = float(raw) if raw else DEFAULT_TIMEOUT
    except ValueError:
        timeout = -1
    if not (math.isfinite(timeout) and 0 < timeout <= 30):
        raise ValueError(f'{ENV_TIMEOUT} must be a number of seconds between 0 and 30')
    return OsrmRouter(url, timeout)
