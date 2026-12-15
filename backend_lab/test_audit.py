"""Audit trail and logging for money and state changes.

The trail: every change to an order's state, a payment, a courier's standing, a dish's price or
availability, or a restaurant's location leaves one event row, in the same transaction as the
change. Event rows cannot be updated or deleted. The log: one JSON line per committed event and
per request, never for a rolled-back change, and never carrying personal data.

The pure checks need no database. The rest need Postgres (see pg_testdb.py).
"""
import io
import json
import logging
import re
import sys
import unittest
import warnings
from datetime import datetime, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import audit  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app import demo, restaurants as restaurant_service, seed
    from app.menu import MenuConfig, update_item
    from app.order_flow import move_order
    from app.orders import InvalidTransition
    from app.placement import place_order
    from app.pricing import load_pricing_config

try:
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        from fastapi.testclient import TestClient
    import jinja2  # noqa: F401
    import multipart  # noqa: F401
    HAVE_WEB = True
except ImportError:
    HAVE_WEB = False

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
EVENT_TABLES = ('order_events', 'payment_events', 'courier_events', 'catalog_events')


class LogCapture:
    """Collects every record a logger sends, as the parsed JSON a real handler would print."""

    def __init__(self, name):
        self.stream, self.name = io.StringIO(), name

    def __enter__(self):
        self.handler = logging.StreamHandler(self.stream)
        self.handler.setFormatter(audit.JsonFormatter())
        self.logger = logging.getLogger(self.name)
        self.old_level = self.logger.level
        self.logger.setLevel(logging.INFO)
        self.logger.addHandler(self.handler)
        return self

    def __exit__(self, *exc):
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.old_level)

    @property
    def lines(self):
        return [json.loads(line) for line in self.stream.getvalue().splitlines() if line.strip()]


class LogFormatTests(unittest.TestCase):
    def test_clean_fields_keeps_only_known_simple_values(self):
        fields = {'kind': 'order', 'event': 'accepted', 'order_id': 'abc', 'actor_id': 'u1', 'old': None, 'new': 1}
        self.assertEqual(audit.clean_fields(fields), fields)

    def test_clean_fields_refuses_personal_looking_keys_and_odd_values(self):
        for label, bad in {'phone': {'phone': '+250788000001'}, 'address': {'address': 'Blue gate'},
                           'token': {'token': 'abc'}, 'code': {'code': '123456'}, 'name': {'name': 'Jean'},
                           'reason text': {'reason': 'Selfie does not match'},
                           'object value': {'event': object()}, 'list value': {'event': ['a']},
                           'float': {'new': 1.5}}.items():
            with self.subTest(label), self.assertRaises(ValueError):
                audit.clean_fields(bad)

    def test_json_formatter_makes_one_parseable_line(self):
        record = logging.LogRecord('kigali_eats.audit', logging.INFO, __file__, 1, 'audit', None, None)
        record.fields = {'kind': 'order', 'event': 'ready'}
        line = audit.JsonFormatter().format(record)
        data = json.loads(line)
        self.assertNotIn('\n', line)
        self.assertEqual((data['level'], data['logger'], data['msg'], data['kind'], data['event']),
                         ('INFO', 'kigali_eats.audit', 'audit', 'order', 'ready'))
        self.assertRegex(data['ts'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d')

    def test_json_formatter_names_an_error_but_never_prints_its_text(self):
        try:
            raise RuntimeError('customer +250788123456 lives at the blue gate')
        except RuntimeError:
            import sys as _sys
            record = logging.LogRecord('kigali_eats.request', logging.ERROR, __file__, 1, 'request', None, _sys.exc_info())
        line = audit.JsonFormatter().format(record)
        self.assertEqual(json.loads(line)['error'], 'RuntimeError')
        self.assertNotIn('250788', line)
        self.assertNotIn('blue gate', line)

    def test_request_ids_from_outside_are_only_kept_when_harmless(self):
        self.assertEqual(audit.request_id('abcd1234-ef56'), 'abcd1234-ef56')
        for bad in (None, '', 'short', 'x' * 65, 'has space in it', 'new\nline-injection', '<script>alert(1)</script>'):
            with self.subTest(bad=bad):
                fresh = audit.request_id(bad)
                self.assertRegex(fresh, r'^[0-9a-f]{32}$')

    def test_configure_logging_is_idempotent(self):
        stream = io.StringIO()
        audit.configure_logging(stream=stream)
        audit.configure_logging(stream=stream)
        logger = logging.getLogger('kigali_eats')
        try:
            self.assertEqual(len([h for h in logger.handlers if getattr(h, 'ke_handler', False)]), 1)
        finally:
            for h in [h for h in logger.handlers if getattr(h, 'ke_handler', False)]:
                logger.removeHandler(h)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class AuditTrailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, poolclass=sa.pool.NullPool)
        audit.install(cls.engine)
        cls.pricing = load_pricing_config()
        cls.n = 0
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('c1','customer','+250788100002'),"
                              "('o1','restaurant','+250788100004'),('o2','restaurant','+250788100005')"))
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps) VALUES "
                              "('r1','o1','Imizi Kitchen',1500)"))
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf,available) "
                              "VALUES ('m1','r1','Isombe',4500,true)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def rows(self, sql, **kw):
        with self.engine.connect() as c:
            return [tuple(r) for r in c.execute(sa.text(sql), kw)]

    def place(self):
        type(self).n += 1
        with self.engine.begin() as c:
            oid = place_order(c, 'c1', 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Blue gate', 1000, 0,
                              f'audit-key-{self.n:04d}', self.pricing)['id']
            # A restaurant only sees an order once it is paid.
            c.execute(sa.text("UPDATE orders SET payment_status = 'paid' WHERE id = :o"), {'o': oid})
            return oid

    # --- append-only -------------------------------------------------------------------------------
    def test_event_rows_can_be_added_but_not_changed_or_deleted(self):
        oid = self.place()
        with self.engine.begin() as c:
            demo.run_demo(c, NOW)  # leaves payment and courier events behind
            update_item(c, 'o1', 'm1', MenuConfig(price_step_rwf=100, min_price_rwf=500), price_rwf=4600)
        for table in EVENT_TABLES:
            self.assertGreater(self.rows(f'SELECT count(*) FROM {table}')[0][0], 0, table)
        for table, update in (('order_events', "SET event = 'x'"), ('payment_events', "SET event = 'x'"),
                              ('courier_events', "SET event = 'x'"), ('catalog_events', "SET event = 'x'")):
            with self.subTest(table=table, action='update'), self.assertRaises(sa.exc.DBAPIError):
                with self.engine.begin() as c:
                    c.execute(sa.text(f'UPDATE {table} {update}'))
        for table in EVENT_TABLES:
            with self.subTest(table=table, action='delete'), self.assertRaises(sa.exc.DBAPIError):
                with self.engine.begin() as c:
                    c.execute(sa.text(f'DELETE FROM {table}'))
            with self.subTest(table=table, action='truncate'), self.assertRaises(sa.exc.DBAPIError):
                with self.engine.begin() as c:
                    c.execute(sa.text(f'TRUNCATE {table} CASCADE'))
        self.assertEqual(self.rows("SELECT event FROM order_events WHERE order_id=:o", o=oid), [('placed',)])
        with self.engine.begin() as c:  # put the price back for the tests that follow
            update_item(c, 'o1', 'm1', MenuConfig(price_step_rwf=100, min_price_rwf=500), price_rwf=4500)

    def test_the_refusal_says_why(self):
        self.place()
        with self.assertRaisesRegex(sa.exc.DBAPIError, 'cannot be changed or deleted'):
            with self.engine.begin() as c:
                c.execute(sa.text("UPDATE order_events SET event = 'x'"))

    # --- every change leaves a row ---------------------------------------------------------------------
    def test_a_price_change_is_recorded_with_who_and_the_old_and_new_price(self):
        cfg = MenuConfig(price_step_rwf=100, min_price_rwf=500)
        with self.engine.begin() as c:
            update_item(c, 'o1', 'm1', cfg, price_rwf=5000)
        rows = self.rows("SELECT actor_id, subject_type, subject_id, event, old_value, new_value FROM catalog_events "
                         "WHERE subject_id = 'm1' AND event = 'price_changed' ORDER BY id DESC LIMIT 1")
        self.assertEqual(rows, [('o1', 'menu_item', 'm1', 'price_changed', '4500', '5000')])
        with self.engine.begin() as c:
            update_item(c, 'o1', 'm1', cfg, price_rwf=4500)

    def test_availability_changes_are_recorded_and_unchanged_values_are_not(self):
        cfg = MenuConfig(price_step_rwf=100, min_price_rwf=500)
        before = self.rows("SELECT count(*) FROM catalog_events")[0][0]
        with self.engine.begin() as c:
            update_item(c, 'o1', 'm1', cfg, price_rwf=4500, available=True)  # nothing actually changes
        self.assertEqual(self.rows("SELECT count(*) FROM catalog_events")[0][0], before)
        with self.engine.begin() as c:
            update_item(c, 'o1', 'm1', cfg, available=False)
        with self.engine.begin() as c:
            update_item(c, 'o1', 'm1', cfg, price_rwf=4600, available=True)  # two changes, two rows
        rows = self.rows("SELECT event, old_value, new_value FROM catalog_events WHERE id > "
                         "(SELECT max(id) - :n FROM catalog_events) ORDER BY id", n=3)
        self.assertEqual(rows, [('availability_changed', 'true', 'false'), ('price_changed', '4500', '4600'),
                                ('availability_changed', 'false', 'true')])
        with self.engine.begin() as c:
            update_item(c, 'o1', 'm1', cfg, price_rwf=4500)

    def test_a_refused_edit_leaves_nothing_behind(self):
        cfg = MenuConfig(price_step_rwf=100, min_price_rwf=500)
        before = self.rows("SELECT count(*) FROM catalog_events")[0][0]
        for owner, kwargs in (('o1', {'price_rwf': 4550}), ('o1', {'price_rwf': 100}), ('o2', {'price_rwf': 5000})):
            with self.subTest(owner=owner, kwargs=kwargs), self.assertRaises(Exception):
                with self.engine.begin() as c:
                    update_item(c, owner, 'm1', cfg, **kwargs)
        self.assertEqual(self.rows("SELECT count(*) FROM catalog_events")[0][0], before)

    def test_moving_a_restaurant_is_recorded_with_where_from_and_to(self):
        with self.engine.begin() as c:
            restaurant_service.set_location(c, 'o1', 'r1', -1.9441, 30.0619)
        with self.engine.begin() as c:
            restaurant_service.set_location(c, 'o1', 'r1', -1.9560, 30.1130)
        with self.engine.begin() as c:
            restaurant_service.set_location(c, 'o1', 'r1', -1.9560, 30.1130)  # same place: nothing to record
        rows = self.rows("SELECT actor_id, old_value, new_value FROM catalog_events "
                         "WHERE subject_type = 'restaurant' AND subject_id = 'r1' ORDER BY id")
        self.assertEqual(rows, [('o1', None, '-1.9441,30.0619'), ('o1', '-1.9441,30.0619', '-1.956,30.113')])
        with self.assertRaises(restaurant_service.RestaurantNotYours):
            with self.engine.begin() as c:
                restaurant_service.set_location(c, 'o2', 'r1', -1.9, 30.0)
        self.assertEqual(len(self.rows("SELECT 1 FROM catalog_events WHERE subject_type = 'restaurant'")), 2)

    def test_a_refused_state_move_leaves_no_event(self):
        oid = self.place()
        with self.assertRaises(InvalidTransition):
            with self.engine.begin() as c:
                move_order(c, 'o1', oid, 'ready')  # skips accept and preparing
        self.assertEqual(self.rows("SELECT event FROM order_events WHERE order_id=:o", o=oid), [('placed',)])

    # --- the trail of a whole order ----------------------------------------------------------------------
    def test_a_delivered_order_has_a_complete_ordered_trail_by_the_right_actors(self):
        with self.engine.begin() as c:
            result = demo.run_demo(c, NOW)
        oid = result['order']['id']
        trail = self.rows("SELECT event, actor_id FROM order_events WHERE order_id=:o ORDER BY id", o=oid)
        self.assertEqual(trail, [('placed', 'demo-customer-1'), ('accepted', 'demo-owner-1'),
                                 ('preparing', 'demo-owner-1'), ('ready', 'demo-owner-1'),
                                 ('courier_assigned', 'demo-courier-1'), ('picked_up', 'demo-courier-1'),
                                 ('delivered', 'demo-courier-1')])
        pay = self.rows("SELECT e.event FROM payment_events e JOIN payments p ON p.id = e.payment_id "
                        "WHERE p.order_id=:o ORDER BY e.id", o=oid)
        self.assertEqual(pay, [('started',), ('succeeded',)])

    def test_the_last_status_event_always_matches_the_order(self):
        with self.engine.begin() as c:
            demo.run_demo(c, NOW)
        rejected, cancelled = self.place(), self.place()
        with self.engine.begin() as c:
            move_order(c, 'o1', rejected, 'accepted')
        with self.engine.begin() as c:
            move_order(c, 'c1', cancelled, 'cancelled')
        statuses = ('placed', 'accepted', 'preparing', 'ready', 'picked_up', 'delivered', 'cancelled')
        orders = self.rows('SELECT id, status FROM orders')
        self.assertGreaterEqual(len(orders), 3)
        for oid, status in orders:
            events = [e for (e,) in self.rows('SELECT event FROM order_events WHERE order_id=:o ORDER BY id', o=oid)]
            last = [e for e in events if e in statuses][-1]
            self.assertEqual(last, status, oid)

    def test_a_courier_decision_is_recorded_with_the_deciding_admin(self):
        with self.engine.begin() as c:
            demo.run_demo(c, NOW)
        rows = self.rows("SELECT event, actor_id FROM courier_events WHERE courier_id = 'demo-courier-1' ORDER BY id")
        self.assertEqual(rows, [('submitted', 'demo-courier-1'), ('approved', 'demo-admin')])

    def test_suspending_a_courier_records_the_release_of_a_job_they_had_not_picked_up(self):
        from app import kyc
        from app.claims import claim_order
        with self.engine.begin() as c:
            demo.run_demo(c, NOW)  # seeds demo-courier-1, demo-r1 and its owner
        with self.engine.begin() as c:
            oid = place_order(c, 'c1', 'demo-r1', [{'item_id': 'demo-r1-m1', 'quantity': 1}], 'Blue gate', 1000, 0,
                              'audit-release-0001', self.pricing)['id']
            c.execute(sa.text("UPDATE orders SET payment_status = 'paid' WHERE id = :o"), {'o': oid})
            for status in ('accepted', 'preparing', 'ready'):
                move_order(c, 'demo-owner-1', oid, status)
            claim_order(c, 'demo-courier-1', oid)
        with LogCapture('kigali_eats.audit') as logs:
            with self.engine.begin() as c:
                kyc.suspend_courier(c, 'demo-admin', 'demo-courier-1', 'Complaints about late orders', NOW)
        trail = self.rows("SELECT event, actor_id FROM order_events WHERE order_id=:o ORDER BY id", o=oid)
        self.assertEqual(trail[-2:], [('courier_assigned', 'demo-courier-1'), ('courier_released', 'demo-admin')])
        self.assertIn(('order', 'courier_released', oid), [(l['kind'], l['event'], l.get('order_id')) for l in logs.lines])
        self.assertIn(('courier', 'suspended', 'demo-courier-1'),
                      [(l['kind'], l['event'], l.get('courier_id')) for l in logs.lines])
        self.assertNotIn('late orders', json.dumps(logs.lines))  # the reason is kept in the table, not the log
        with self.engine.begin() as c:  # leave the demo courier working for the tests that follow
            kyc.reinstate_courier(c, 'demo-admin', 'demo-courier-1', None, NOW)

    # --- log lines follow commits ----------------------------------------------------------------------------
    def test_a_committed_event_logs_one_line_without_personal_data(self):
        with LogCapture('kigali_eats.audit') as logs:
            oid = self.place()
        mine = [l for l in logs.lines if l.get('order_id') == oid]
        self.assertEqual(len(mine), 1)
        self.assertEqual((mine[0]['kind'], mine[0]['event'], mine[0]['actor_id']), ('order', 'placed', 'c1'))
        text = json.dumps(logs.lines)
        for private in ('Blue gate', '+250', '788100002'):
            self.assertNotIn(private, text)

    def test_payment_and_courier_events_are_logged_too_and_the_reason_text_is_not(self):
        url, drop = pg_testdb.create_migrated_database()  # a fresh database, so seeding happens inside this test
        self.addCleanup(drop)
        engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
        self.addCleanup(engine.dispose)
        audit.install(engine)
        with LogCapture('kigali_eats.audit') as logs:
            with engine.begin() as c:
                demo.run_demo(c, NOW)
        pairs = [(l['kind'], l['event']) for l in logs.lines]
        for needed in (('payment', 'started'), ('payment', 'succeeded'), ('courier', 'submitted'),
                       ('courier', 'approved'), ('order', 'delivered')):
            self.assertIn(needed, pairs)
        payment = next(l for l in logs.lines if l['kind'] == 'payment')
        self.assertRegex(payment['payment_id'], r'^[0-9a-f-]{36}$')
        courier = next(l for l in logs.lines if l['event'] == 'approved')
        self.assertEqual((courier['courier_id'], courier['actor_id']), ('demo-courier-1', 'demo-admin'))
        self.assertNotIn('payer', json.dumps(logs.lines))

    def test_a_rolled_back_change_logs_nothing(self):
        oid = self.place()
        with LogCapture('kigali_eats.audit') as logs:
            with self.assertRaises(InvalidTransition):
                with self.engine.begin() as c:
                    move_order(c, 'o1', oid, 'accepted')
                    move_order(c, 'o1', oid, 'delivered')  # refused: the first move rolls back with it
        self.assertEqual(logs.lines, [])
        self.assertEqual(self.rows("SELECT event FROM order_events WHERE order_id=:o", o=oid), [('placed',)])

    def test_a_rolled_back_event_is_not_logged_by_a_later_commit_on_the_same_connection(self):
        pooled = sa.create_engine(self.url, pool_size=1, max_overflow=0)  # one connection, reused every time
        self.addCleanup(pooled.dispose)
        audit.install(pooled)
        oid = self.place()
        with LogCapture('kigali_eats.audit') as logs:
            with self.assertRaises(RuntimeError):
                with pooled.begin() as c:
                    move_order(c, 'o1', oid, 'accepted')
                    raise RuntimeError('give up')
            with pooled.begin() as c:
                c.execute(sa.text('SELECT 1'))
            with pooled.begin() as c:
                move_order(c, 'o1', oid, 'accepted')
        self.assertEqual([(l['event'], l['order_id']) for l in logs.lines], [('accepted', oid)])

    def test_an_engine_that_never_installed_logs_straight_away(self):
        plain = sa.create_engine(self.url, poolclass=sa.pool.NullPool)
        self.addCleanup(plain.dispose)
        oid = self.place()
        with LogCapture('kigali_eats.audit') as logs:
            with plain.begin() as c:
                move_order(c, 'o1', oid, 'accepted')
        self.assertEqual([l['event'] for l in logs.lines], ['accepted'])

    def test_nothing_is_logged_until_the_commit(self):
        oid = self.place()
        with LogCapture('kigali_eats.audit') as logs:
            with self.engine.begin() as c:
                move_order(c, 'o1', oid, 'accepted')
                self.assertEqual(logs.lines, [])
            self.assertEqual([(l['event'], l['order_id']) for l in logs.lines], [('accepted', oid)])

    def test_price_changes_log_the_amounts_but_location_changes_do_not_log_coordinates(self):
        cfg = MenuConfig(price_step_rwf=100, min_price_rwf=500)
        with LogCapture('kigali_eats.audit') as logs:
            with self.engine.begin() as c:
                update_item(c, 'o1', 'm1', cfg, price_rwf=4700)
            with self.engine.begin() as c:
                restaurant_service.set_location(c, 'o1', 'r1', -1.9000, 30.0000)
            with self.engine.begin() as c:
                update_item(c, 'o1', 'm1', cfg, price_rwf=4500)
        prices = [l for l in logs.lines if l['event'] == 'price_changed']
        self.assertEqual([(l['old'], l['new']) for l in prices], [('4500', '4700'), ('4700', '4500')])
        location = next(l for l in logs.lines if l['event'] == 'location_changed')
        self.assertEqual(location['subject_id'], 'r1')
        self.assertNotIn('old', location)
        self.assertNotIn('new', location)
        self.assertNotIn('-1.9', json.dumps(logs.lines))


@unittest.skipUnless(pg_testdb.AVAILABLE and HAVE_WEB, 'needs Postgres and the web packages')
class StartupTests(unittest.TestCase):
    def test_the_production_entry_point_turns_on_json_logging(self):
        import os
        from unittest import mock
        from app import main
        logger = logging.getLogger('kigali_eats')
        before = list(logger.handlers)
        env = {'KE_DATABASE_URL': pg_testdb.SERVER_URL, 'KE_AUTH_SECRET': 'x' * 40}
        try:
            with mock.patch.dict(os.environ, env):
                app = main.create()
            added = [h for h in logger.handlers if h not in before]
            self.assertEqual(len(added), 1)
            self.assertIsInstance(added[0].formatter, audit.JsonFormatter)
            app.state.engine.dispose()
        finally:
            for h in [h for h in logger.handlers if h not in before]:
                logger.removeHandler(h)

    def test_the_production_entry_point_hides_the_api_docs_unless_asked(self):
        import os
        from unittest import mock
        from fastapi.testclient import TestClient
        from app import main
        base = {'KE_DATABASE_URL': pg_testdb.SERVER_URL, 'KE_AUTH_SECRET': 'x' * 40}
        logger = logging.getLogger('kigali_eats')
        before = list(logger.handlers)
        try:
            for value, expected in ((None, 404), ('', 404), ('0', 404), ('yes', 404), ('1', 200)):
                with self.subTest(KE_API_DOCS=value):
                    env = {**base, **({} if value is None else {'KE_API_DOCS': value})}
                    with mock.patch.dict(os.environ, env):
                        if value is None:
                            os.environ.pop('KE_API_DOCS', None)
                        app = main.create()
                    for h in [h for h in logger.handlers if h not in before]:
                        logger.removeHandler(h)  # keep the test's own requests out of the real log
                    with TestClient(app) as client:
                        self.assertEqual(client.get('/openapi.json').status_code, expected)
                        self.assertEqual(client.get('/docs').status_code, expected)
                    app.state.engine.dispose()
        finally:
            for h in [h for h in logger.handlers if h not in before]:
                logger.removeHandler(h)


@unittest.skipUnless(pg_testdb.AVAILABLE and HAVE_WEB, 'needs Postgres and the web packages')
class RequestLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.api import create_app
        from app.auth import AuthConfig, AuthService
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        cls.codes = []

        class Sender:
            def send(self, phone, code):
                cls.codes.append(code)

        cfg = AuthConfig(6, 300, 5, 900, 20, 604_800)
        cls.auth = AuthService(cfg, b's' * 32, Sender())
        cls.app = create_app(cls.engine, cls.auth, lambda: NOW, simulated_payments=True)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            cls.http = TestClient(cls.app, follow_redirects=False)
        with cls.engine.begin() as c:
            seed.seed_demo(c, NOW)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def test_every_request_logs_one_line_and_gets_a_request_id(self):
        with LogCapture('kigali_eats.request') as logs:
            r = self.http.get('/health', headers={'X-Request-ID': 'trace-0001-abcd'})
        self.assertEqual(r.headers['x-request-id'], 'trace-0001-abcd')
        self.assertEqual(len(logs.lines), 1)
        line = logs.lines[0]
        self.assertEqual((line['method'], line['route'], line['status'], line['request_id']),
                         ('GET', '/health', 200, 'trace-0001-abcd'))
        self.assertIs(type(line['duration_ms']), int)

    def test_a_harmful_request_id_is_replaced_and_the_id_is_added_to_every_answer(self):
        r = self.http.get('/health', headers={'X-Request-ID': 'bad id with spaces'})
        self.assertRegex(r.headers['x-request-id'], r'^[0-9a-f]{32}$')
        self.assertIn('x-request-id', self.http.get('/app/sign-in').headers)
        self.assertIn('x-request-id', self.http.get('/no/such/page').headers)

    def test_the_log_names_the_route_not_the_url_and_hides_what_the_visitor_typed(self):
        with LogCapture('kigali_eats.request') as logs:
            self.http.get('/app/orders/some-order-id?secret=hunter2&phone=0788123456', cookies={'ke_session': 'tok-abc'})
            self.http.get('/wp-admin/../../etc/passwd')
        first, second = logs.lines
        self.assertEqual(first['route'], '/app/orders/{order_id}')
        self.assertEqual(second['route'], 'unmatched')
        text = json.dumps(logs.lines)
        for private in ('hunter2', '0788123456', 'tok-abc', 'some-order-id', 'passwd'):
            self.assertNotIn(private, text)

    def test_a_server_error_is_logged_with_its_type_only(self):
        @self.app.get('/boom-test', include_in_schema=False)
        def boom():
            raise RuntimeError('+250788123456 at the blue gate')

        with LogCapture('kigali_eats.request') as logs, warnings.catch_warnings():
            warnings.simplefilter('ignore')
            quiet = TestClient(self.app, follow_redirects=False, raise_server_exceptions=False)
            r = quiet.get('/boom-test')
        self.assertEqual(r.status_code, 500)
        self.assertEqual((logs.lines[0]['status'], logs.lines[0]['error']), (500, 'RuntimeError'))
        self.assertNotIn('250788', json.dumps(logs.lines))

    def test_a_whole_customer_session_logs_no_personal_data(self):
        phone, landmark = '+250788777001', 'Zebra crossing by the red kiosk'
        with LogCapture('kigali_eats') as logs:
            b = TestClient(self.app, follow_redirects=False)
            b.post('/app/sign-in', data={'phone': phone})
            code = self.codes[-1]
            r = b.post('/app/verify', data={'phone': phone, 'code': code})
            token = r.cookies.get('ke_session')
            self.assertTrue(token)
            b.post('/app/location', data={'lat': '-1.9560', 'lng': '30.1130'})
            b.post('/app/cart/add', data={'restaurant_id': 'demo-r1', 'item_id': 'demo-r1-m1'})
            page = b.get('/app/checkout').text
            key = re.search(r'name="key" value="([^"]+)"', page).group(1)
            b.post('/app/checkout', data={'key': key, 'tip': '0', 'landmark': landmark, 'payer_phone': '0788777001'})
        self.assertTrue(logs.lines)
        self.assertTrue(any(l.get('kind') == 'order' and l.get('event') == 'placed' for l in logs.lines))
        text = json.dumps(logs.lines)
        for private in (phone, phone[4:], '0788777001', code, token, landmark, 'red kiosk', '-1.956', '30.113'):
            self.assertNotIn(private, text)


if __name__ == '__main__':
    unittest.main()
