"""A fresh Postgres database must build from the Alembic migrations alone.

Needs a Postgres server. Set KE_TEST_DATABASE_URL to a server URL, for example
postgresql+psycopg://postgres:PASSWORD@127.0.0.1:54330/postgres
The test creates its own throwaway database on that server and drops it after,
so it never touches existing data. Without the variable the tests are skipped.
"""
import os
import unittest
import uuid
from pathlib import Path

try:
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config
except ImportError:  # dependencies not installed
    sa = None

ROOT = Path(__file__).resolve().parent.parent
SERVER_URL = os.environ.get('KE_TEST_DATABASE_URL')

EXPECTED_TABLES = {'uploaded_files', 'users', 'restaurants', 'menu_items', 'orders', 'order_items', 'order_events',
                   'catalog_events', 'order_handovers'}


@unittest.skipUnless(sa is not None, 'sqlalchemy/alembic not installed')
@unittest.skipUnless(SERVER_URL, 'KE_TEST_DATABASE_URL not set')
class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = sa.engine.make_url(SERVER_URL)
        cls.dbname = 'ke_test_' + uuid.uuid4().hex[:12]
        admin = sa.create_engine(server, isolation_level='AUTOCOMMIT')
        with admin.connect() as c:
            c.execute(sa.text(f'CREATE DATABASE {cls.dbname}'))
        admin.dispose()
        cls.url = server.set(database=cls.dbname).render_as_string(hide_password=False)
        cls.admin_url = server

    @classmethod
    def tearDownClass(cls):
        admin = sa.create_engine(cls.admin_url, isolation_level='AUTOCOMMIT')
        with admin.connect() as c:
            c.execute(sa.text(f'DROP DATABASE IF EXISTS {cls.dbname} WITH (FORCE)'))
        admin.dispose()

    def config(self):
        cfg = Config(str(ROOT / 'alembic.ini'))
        cfg.set_main_option('script_location', str(ROOT / 'migrations'))
        cfg.set_main_option('sqlalchemy.url', self.url.replace('%', '%%'))
        return cfg

    def engine(self):
        eng = sa.create_engine(self.url, poolclass=sa.pool.NullPool)
        self.addCleanup(eng.dispose)
        return eng

    def table_names(self):
        with self.engine().connect() as c:
            return set(sa.inspect(c).get_table_names())

    def test_1_upgrade_builds_all_tables(self):
        command.upgrade(self.config(), 'head')
        names = self.table_names()
        self.assertTrue(EXPECTED_TABLES <= names, EXPECTED_TABLES - names)

    def test_2_constraints_are_enforced(self):
        eng = self.engine()
        with eng.begin() as c:
            c.execute(sa.text("INSERT INTO users VALUES ('u1','customer'),('o1','restaurant')"))
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','o1','R',1500)"))

        def order(oid, total, status='placed', key='k1'):
            return sa.text(
                "INSERT INTO orders (id,customer_id,restaurant_id,address,subtotal_rwf,"
                "delivery_rwf,commission_rwf,total_rwf,status,idempotency_key,request_hash,"
                "tip_rwf,courier_pay_rwf,platform_take_rwf,distance_m) "
                f"VALUES ('{oid}','u1','r1','a',1000,1500,150,{total},'{status}','{key}','h',"
                "0,1150,500,3000)")

        with eng.begin() as c:
            c.execute(order('ok', 2500))
        for label, stmt in [
            ('total must equal subtotal + delivery', order('bad1', 9999, key='k2')),
            ('unknown status', order('bad2', 2500, status='teleported', key='k3')),
            ('duplicate idempotency key per customer', order('bad3', 2500, key='k1')),
        ]:
            with self.subTest(label), self.assertRaises(sa.exc.IntegrityError):
                with eng.begin() as c:
                    c.execute(stmt)

    def test_3_defaults(self):
        with self.engine().begin() as c:
            row = c.execute(sa.text(
                "SELECT payment_status, created_at FROM orders WHERE id='ok'")).one()
        self.assertEqual(row.payment_status, 'unpaid')
        self.assertIsNotNone(row.created_at)

    def test_4_downgrade_removes_everything(self):
        command.downgrade(self.config(), 'base')
        self.assertEqual(self.table_names() - {'alembic_version'}, set())

    def test_5_upgrade_again_after_downgrade(self):
        command.upgrade(self.config(), 'head')
        names = self.table_names()
        self.assertTrue(EXPECTED_TABLES <= names)

    def test_6_money_snapshot_columns_and_constraints(self):
        eng = self.engine()

        def order(oid, total=2800, tip=300, pay=1150, take=500, key=None, dist=3000):
            return sa.text(
                "INSERT INTO orders (id,customer_id,restaurant_id,address,subtotal_rwf,"
                "delivery_rwf,commission_rwf,total_rwf,status,idempotency_key,request_hash,"
                "tip_rwf,courier_pay_rwf,platform_take_rwf,distance_m) VALUES "
                f"('{oid}','u1','r1','a',1000,1500,150,{total},'placed','{key or oid}','h',"
                f"{tip},{pay},{take},{dist})")

        with eng.begin() as c:  # test 5 rebuilt the schema, so seed our own rows
            c.execute(sa.text("INSERT INTO users VALUES ('u1','customer'),('o1','restaurant')"))
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r1','o1','R',1500)"))
        with eng.begin() as c:  # total = food + delivery + tip; take = commission + delivery - pay
            c.execute(order('tipped'))
        for label, stmt in [
            ('total must include the tip', order('t1', total=2500)),
            ('platform take must reconcile', order('t2', take=999)),
            ('tip cannot be negative', order('t3', total=2400, tip=-100)),
            ('courier pay cannot be negative', order('t4', pay=-1, take=2651)),
            ('distance cannot be negative', order('t5', dist=-1)),
        ]:
            with self.subTest(label), self.assertRaises(sa.exc.IntegrityError):
                with eng.begin() as c:
                    c.execute(stmt)

    # --- row security (Supabase exposes public tables through a REST API; with no policy it sees nothing) ---
    def tables_without_row_security(self):
        with self.engine().connect() as c:
            rows = c.execute(sa.text(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relrowsecurity ORDER BY 1"))
            return [r[0] for r in rows]

    def test_7_every_table_has_row_security_so_the_public_api_sees_nothing(self):
        # A new migration that adds a table must also lock it: add `ENABLE ROW LEVEL SECURITY` for it.
        self.assertEqual(self.tables_without_row_security(), [])
        eng = self.engine()
        with eng.begin() as c:
            self.assertGreaterEqual(c.execute(sa.text('SELECT count(*) FROM users')).scalar(), 1)  # the owner still reads
            c.execute(sa.text('DROP ROLE IF EXISTS ke_rls_probe'))
            c.execute(sa.text('CREATE ROLE ke_rls_probe NOLOGIN NOBYPASSRLS'))  # like the API's anon role
            c.execute(sa.text('GRANT SELECT ON users TO ke_rls_probe'))
        try:
            with eng.begin() as c:
                c.execute(sa.text('SET LOCAL ROLE ke_rls_probe'))
                self.assertEqual(c.execute(sa.text('SELECT count(*) FROM users')).scalar(), 0)
        finally:
            with eng.begin() as c:
                c.execute(sa.text('DROP OWNED BY ke_rls_probe'))
                c.execute(sa.text('DROP ROLE ke_rls_probe'))

    def test_8_downgrade_unlocks_and_upgrade_locks_again(self):
        command.downgrade(self.config(), '0020')
        self.assertNotEqual(self.tables_without_row_security(), [])
        command.upgrade(self.config(), 'head')
        self.assertEqual(self.tables_without_row_security(), [])


@unittest.skipUnless(sa is not None, 'sqlalchemy/alembic not installed')
@unittest.skipUnless(SERVER_URL, 'KE_TEST_DATABASE_URL not set')
class CourierRenameMigrationTests(unittest.TestCase):
    """0003 renames the driver role to courier, keeping existing data."""

    def setUp(self):
        import pg_testdb
        self.url, drop = pg_testdb.create_migrated_database('0002')
        self.addCleanup(drop)
        self.cfg = pg_testdb.alembic_config(self.url)
        self.eng = sa.create_engine(self.url, poolclass=sa.pool.NullPool)
        self.addCleanup(self.eng.dispose)
        with self.eng.begin() as c:
            c.execute(sa.text("INSERT INTO users VALUES ('c','customer'),('o','restaurant'),"
                              "('d','driver')"))
            c.execute(sa.text("INSERT INTO restaurants VALUES ('r','o','R',1500)"))
            c.execute(sa.text(
                "INSERT INTO orders (id,customer_id,restaurant_id,driver_id,address,subtotal_rwf,"
                "delivery_rwf,commission_rwf,total_rwf,status,idempotency_key,request_hash,"
                "tip_rwf,courier_pay_rwf,platform_take_rwf,distance_m) VALUES "
                "('x','c','r','d','a',1000,1500,150,2500,'ready','k','h',0,1150,500,3000)"))
            c.execute(sa.text("INSERT INTO order_events (order_id,actor_id,event) "
                              "VALUES ('x','d','driver_assigned')"))

    def scalar(self, sql):
        with self.eng.connect() as c:
            return c.execute(sa.text(sql)).scalar()

    def test_upgrade_converts_existing_rows_and_names(self):
        command.upgrade(self.cfg, '0003')
        self.assertEqual(self.scalar("SELECT role FROM users WHERE id='d'"), 'courier')
        self.assertEqual(self.scalar("SELECT courier_id FROM orders WHERE id='x'"), 'd')
        self.assertEqual(self.scalar("SELECT event FROM order_events WHERE order_id='x'"),
                         'courier_assigned')
        columns = {col['name'] for col in sa.inspect(self.eng).get_columns('orders')}
        self.assertIn('courier_id', columns)
        self.assertNotIn('driver_id', columns)

    def test_role_check_accepts_courier_and_rejects_driver(self):
        command.upgrade(self.cfg, '0003')
        with self.eng.begin() as c:
            c.execute(sa.text("INSERT INTO users VALUES ('d2','courier')"))
        with self.assertRaises(sa.exc.IntegrityError), self.eng.begin() as c:
            c.execute(sa.text("INSERT INTO users VALUES ('d3','driver')"))

    def test_downgrade_restores_driver_names(self):
        command.upgrade(self.cfg, '0003')
        command.downgrade(self.cfg, '0002')
        self.assertEqual(self.scalar("SELECT role FROM users WHERE id='d'"), 'driver')
        self.assertEqual(self.scalar("SELECT driver_id FROM orders WHERE id='x'"), 'd')
        self.assertEqual(self.scalar("SELECT event FROM order_events WHERE order_id='x'"),
                         'driver_assigned')


if __name__ == '__main__':
    unittest.main()
