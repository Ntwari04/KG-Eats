"""Road distances (app/routing.py, app/quoting.py measure, migration 0027): the OSRM client, the road margin, the
straight-line fallback, and road-priced orders. Pure checks always run; the rest need Postgres like the page tests.
"""
import json
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app import delivery, quoting, routing  # noqa: E402
from app.delivery import DeliveryConfig  # noqa: E402
from app.pricing import delivery_fee_rwf, load_pricing_config  # noqa: E402
from test_web import AIRPORT, CITY, NEAR, NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app.api import create_app
except ImportError:
    sa = None

CFG = DeliveryConfig(safety_margin_bps=3000, max_delivery_distance_m=8000, min_order_rwf=0, max_tip_rwf=50_000,
                     road_margin_bps=0)


def osrm(handler):
    """An OsrmRouter whose HTTP calls go to handler(request) instead of the network, and a list of what it asked."""
    asked = []

    def respond(request):
        asked.append(request)
        return handler(request)
    clock = {'t': 1000.0}
    router = routing.OsrmRouter('http://osrm:5000/', transport=httpx.MockTransport(respond), clock=lambda: clock['t'])
    return router, asked, clock


def table(*metres):
    return lambda request: httpx.Response(200, json={'code': 'Ok', 'distances': [[m] for m in metres]})


class FakeRoads:
    """Stands in for the router in page tests: road metres by origin, or an outage."""
    def __init__(self):
        self.reset()

    def reset(self, metres=None, down=False):
        self.metres, self.down, self.calls = metres or {}, down, []

    def road_metres(self, origins, destination):
        self.calls.append(list(origins))
        if self.down:
            return None
        return [self.metres.get((round(o[0], 4), round(o[1], 4))) for o in origins]

    def healthy(self):
        return not self.down


class OsrmClientTests(unittest.TestCase):
    def test_one_table_request_asks_every_origin_to_the_destination_longitude_first(self):
        router, asked, _ = osrm(table(1234.4, 5678.6))
        self.assertEqual(router.road_metres([(-1.95, 30.06), (-1.96, 30.07)], (-1.97, 30.08)), [1234, 5679])
        [request] = asked
        url = urlsplit(str(request.url))
        self.assertEqual(url.path, '/table/v1/driving/30.06000,-1.95000;30.07000,-1.96000;30.08000,-1.97000')
        self.assertEqual(parse_qs(url.query), {'sources': ['0;1'], 'destinations': ['2'], 'annotations': ['distance']})

    def test_answers_are_kept_for_ten_minutes_so_the_quote_and_the_order_agree(self):
        router, asked, clock = osrm(table(2000))
        here, there = (-1.95, 30.06), (-1.97, 30.08)
        self.assertEqual(router.road_metres([here], there), [2000])
        clock['t'] += 599
        self.assertEqual(router.road_metres([here], there), [2000])
        self.assertEqual(len(asked), 1)
        clock['t'] += 2
        router.road_metres([here], there)
        self.assertEqual(len(asked), 2)

    def test_only_the_origins_not_yet_known_are_asked_about(self):
        router, asked, _ = osrm(table(3000))
        router._cache.clear()
        router.road_metres([(-1.95, 30.06)], (-1.97, 30.08))
        router._client._transport = httpx.MockTransport(lambda r: (asked.append(r), table(4000)(r))[1])
        self.assertEqual(router.road_metres([(-1.95, 30.06), (-1.96, 30.07)], (-1.97, 30.08)), [3000, 4000])
        self.assertIn('sources=0&', str(asked[-1].url))
        self.assertEqual(str(asked[-1].url).count(';'), 1)  # one origin and the destination

    def test_no_road_to_one_place_is_none_for_that_place_only(self):
        router, _, _ = osrm(table(None, 2500))
        self.assertEqual(router.road_metres([(-1.95, 30.06), (-1.96, 30.07)], (-1.97, 30.08)), [None, 2500])

    def test_any_bad_answer_is_no_answer_and_is_not_kept(self):
        bad = {
            'server error': lambda r: httpx.Response(500, text='boom'),
            'not json': lambda r: httpx.Response(200, text='<html>'),
            'refused': lambda r: httpx.Response(200, json={'code': 'NoTable', 'message': 'x'}),
            'wrong rows': lambda r: httpx.Response(200, json={'code': 'Ok', 'distances': [[1], [2]]}),
            'negative': lambda r: httpx.Response(200, json={'code': 'Ok', 'distances': [[-5]]}),
            'text': lambda r: httpx.Response(200, json={'code': 'Ok', 'distances': [['far']]}),
            'timeout': lambda r: (_ for _ in ()).throw(httpx.ReadTimeout('slow', request=r)),
            'down': lambda r: (_ for _ in ()).throw(httpx.ConnectError('no route', request=r)),
        }
        for name, handler in bad.items():
            with self.subTest(name), self.assertLogs('kigali_eats.routing', 'WARNING'):
                router, asked, _ = osrm(handler)
                self.assertIsNone(router.road_metres([(-1.95, 30.06)], (-1.97, 30.08)))
                self.assertIsNone(router.road_metres([(-1.95, 30.06)], (-1.97, 30.08)))
                self.assertEqual(len(asked), 2)  # a failure is asked again next time, not remembered

    def test_the_health_check_asks_at_most_once_a_minute(self):
        state = {'ok': True}
        router, asked, clock = osrm(lambda r: table(3500)(r) if state['ok'] else httpx.Response(503))
        self.assertTrue(router.healthy())
        state['ok'] = False
        clock['t'] += 59
        self.assertTrue(router.healthy())
        clock['t'] += 1
        with self.assertLogs('kigali_eats.routing', 'WARNING'):
            self.assertFalse(router.healthy())
        self.assertEqual(len(asked), 2)

    def test_the_router_is_set_up_from_the_environment(self):
        self.assertIsNone(routing.from_env({}))
        self.assertIsNone(routing.from_env({'KE_ROUTING_URL': '  '}))
        router = routing.from_env({'KE_ROUTING_URL': 'http://osrm:5000/', 'KE_ROUTING_TIMEOUT': '1.5'})
        self.assertEqual((router.base_url, router.timeout), ('http://osrm:5000', 1.5))
        self.assertEqual(routing.from_env({'KE_ROUTING_URL': 'https://roads.example'}).timeout, 2.0)
        for env in ({'KE_ROUTING_URL': 'osrm:5000'}, {'KE_ROUTING_URL': 'ftp://osrm'},
                    {'KE_ROUTING_URL': 'http://osrm:5000?x=1'},
                    {'KE_ROUTING_URL': 'http://osrm:5000', 'KE_ROUTING_TIMEOUT': 'soon'},
                    {'KE_ROUTING_URL': 'http://osrm:5000', 'KE_ROUTING_TIMEOUT': '0'},
                    {'KE_ROUTING_URL': 'http://osrm:5000', 'KE_ROUTING_TIMEOUT': '45'},
                    {'KE_ROUTING_URL': 'http://osrm:5000', 'KE_ROUTING_TIMEOUT': 'nan'}):
            with self.subTest(env), self.assertRaises(ValueError):
                routing.from_env(env)


class DistanceRuleTests(unittest.TestCase):
    def test_a_road_distance_gets_the_road_margin_rounded_half_up(self):
        cfg = DeliveryConfig(3000, 8000, 0, 50_000, road_margin_bps=1000)
        self.assertEqual(delivery.billed_road_m(4000, 3000, cfg), 4400)
        self.assertEqual(delivery.billed_road_m(5, 1, cfg), 6)  # 5.5 rounds up
        self.assertEqual(delivery.billed_road_m(4000, 3000, CFG), 4000)

    def test_a_road_is_never_billed_as_shorter_than_the_straight_line(self):
        self.assertEqual(delivery.billed_road_m(980, 1000, CFG), 1000)

    def test_the_road_margin_is_a_whole_number_within_bounds(self):
        for bad in (-1, 1.5, '0', 50_001):
            with self.subTest(bad), self.assertRaises(ValueError):
                DeliveryConfig(3000, 8000, 0, 50_000, road_margin_bps=bad)

    def test_the_shipped_config_names_the_road_margin_and_starts_it_at_nothing(self):
        cfg = delivery.load_delivery_config()
        self.assertEqual((cfg.safety_margin_bps, cfg.road_margin_bps), (3000, 0))
        data = json.loads((ROOT / 'config' / 'delivery.json').read_text(encoding='utf-8'))
        self.assertIn('road_margin_bps', data)

    def test_measure_uses_the_road_and_falls_back_place_by_place(self):
        near, mid, far = (-1.9441, 30.0619), (-1.9500, 30.0700), AIRPORT
        pin = NEAR
        straight = [delivery.haversine_m(*o, *pin) for o in (near, mid, far)]
        roads = FakeRoads()
        roads.reset({(round(near[0], 4), round(near[1], 4)): 2500})
        out = quoting.measure([near, mid, far], *pin, CFG, roads)
        self.assertEqual(out[0], (max(2500, straight[0]), 'road'))
        self.assertEqual(out[1], (delivery.billed_distance_m(straight[1], CFG), 'straight'))  # no road found
        self.assertEqual(out[2], (delivery.billed_distance_m(straight[2], CFG), 'straight'))
        self.assertEqual(roads.calls, [[near, mid]])  # the airport is too far by straight line to be worth asking

    def test_measure_without_a_router_or_during_an_outage_is_the_old_rule(self):
        roads = FakeRoads()
        roads.reset(down=True)
        for router in (None, roads):
            with self.subTest(router=router):
                [(metres, how)] = quoting.measure([CITY], *NEAR, CFG, router)
                self.assertEqual((metres, how), (delivery.billed_distance_m(delivery.haversine_m(*CITY, *NEAR), CFG),
                                                 'straight'))


@unittest.skipUnless(READY, SKIP)
class RoadPricedOrderTests(PageHarness, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.roads = FakeRoads()
        cls.plain_app = cls.app
        cls.app = create_app(cls.engine, cls.auth, lambda: NOW, provider=cls.provider, simulated_payments=True,
                             wallet_cfg=cls.wallet_on, road_router=cls.roads)
        cls.imizi = (round(CITY[0], 4), round(CITY[1], 4))

    def setUp(self):
        self.roads.reset()

    def order(self, oid):
        return self.one('SELECT distance_m, delivery_rwf, courier_pay_rwf, distance_method FROM orders WHERE id = :i',
                        i=oid)

    def test_the_checkout_quote_and_the_placed_order_use_the_road_distance(self):
        self.roads.reset({self.imizi: 3000})
        b = self.browser()
        self.add(b, 'm1')
        fee = delivery_fee_rwf(3000, load_pricing_config())
        page = b.get('/app/checkout')
        self.assertIn(f'{fee:,}', page.text)
        oid = self.placed_order_id(b)
        distance, delivery_rwf, _, how = self.order(oid)
        self.assertEqual((distance, delivery_rwf, how), (3000, fee, 'road'))

    def test_an_outage_still_takes_the_order_priced_by_the_straight_line(self):
        self.roads.reset(down=True)
        oid = self.placed_order_id(self.browser())
        straight = delivery.billed_distance_m(delivery.haversine_m(*CITY, *NEAR), delivery.load_delivery_config())
        self.assertEqual(self.order(oid)[0::3], (straight, 'straight'))

    def test_no_road_to_the_pin_is_priced_by_the_straight_line(self):
        oid = self.placed_order_id(self.browser())  # the fake knows no road from Imizi
        self.assertEqual(self.order(oid)[3], 'straight')

    def test_without_a_router_orders_are_straight_as_before(self):
        self.app, saved = self.plain_app, self.app
        try:
            oid = self.placed_order_id(self.browser())
        finally:
            self.app = saved
        self.assertEqual(self.order(oid)[3], 'straight')
        self.assertEqual(self.roads.calls, [])

    def test_a_restaurant_too_far_by_road_drops_off_the_home_list(self):
        b = self.browser()
        self.roads.reset({self.imizi: 2000})
        self.assertIn('Imizi Kitchen', b.get('/app/').text)
        self.assertEqual(self.roads.calls[-1], [CITY])  # one request; the airport grill is too far to ask about
        self.roads.reset({self.imizi: 9000})
        self.assertNotIn('Imizi Kitchen', b.get('/app/').text)

    def test_the_api_records_a_road_priced_order(self):
        self.roads.reset({self.imizi: 4200})
        token = self.api_token(self.phone())
        body = {'restaurant_id': 'r1', 'items': [{'item_id': 'm1', 'quantity': 1}], 'address': 'Blue gate',
                'lat': NEAR[0], 'lng': NEAR[1], 'tip_rwf': 0, 'payer_phone': '0788123456'}
        quote = self.api(token, 'POST', '/quotes', json={k: v for k, v in body.items()
                                                        if k not in ('address', 'payer_phone')})
        self.assertEqual(quote.status_code, 200, quote.text)
        self.assertEqual(quote.json()['distance_m'], 4200)
        r = client(self.app).post('/orders', json=body, headers={'Authorization': f'Bearer {token}',
                                                                 'Idempotency-Key': 'road-order-1'})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(self.order(r.json()['order']['id'])[0::3], (4200, 'road'))

    def test_the_admin_board_says_whether_road_distances_are_working(self):
        def board(app):
            b = client(app)
            b.cookies.set('ke_session', self.known_token('+250788300001'))
            r = b.get('/app/admin/operations')
            self.assertEqual(r.status_code, 200, r.text)
            return r.text
        self.assertIn('data-roads="ok"', board(self.app))
        self.roads.reset(down=True)
        down = board(self.app)
        self.assertIn('data-roads="down"', down)
        self.assertIn('straight line plus 30%', down)
        self.assertIn('data-roads="off"', board(self.plain_app))

    def test_an_order_says_road_or_straight_and_nothing_else(self):
        oid = self.placed_order_id(self.browser())
        with self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET distance_method = 'guess' WHERE id = :i"), {'i': oid})


if __name__ == '__main__':
    unittest.main()
