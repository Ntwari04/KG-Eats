"""The production setup in deploy/ and the Dockerfile: read as text, so these run anywhere without Docker. They pin
the promises docs/deploy.md makes: one payment sweep, no app port on the internet, no demo payments, HTTPS for all
four sites through Caddy, and no secrets in the image or the repository. make_admin.py is tested against Postgres.
"""
import io
import re
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'deploy'))

import pg_testdb  # noqa: E402

DEPLOY = ROOT / 'deploy'
SITES = ('customer', 'restaurant', 'courier', 'admin')


def read(path):
    return (ROOT / path).read_text(encoding='utf-8')


def services(compose):
    """{name: its block of text} for the top-level services in compose.yaml (two-space indented names)."""
    body = compose.split('\nservices:\n', 1)[1].split('\nvolumes:\n', 1)[0]
    parts = re.split(r'(?m)^  ([a-z][a-z-]*):\n', body)
    return dict(zip(parts[1::2], parts[2::2]))


class ComposeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read('deploy/compose.yaml')
        cls.services = services(cls.text)

    def test_there_is_one_container_per_site_each_told_which_site_it_is(self):
        for site in SITES:
            with self.subTest(site):
                self.assertIn(f'KE_SURFACE: {site}\n', self.services[site])

    def test_only_the_admin_site_runs_the_payment_sweep(self):
        for site in SITES:
            with self.subTest(site):
                self.assertEqual('KE_SWEEP_EVERY: "0"' in self.services[site], site != 'admin')

    def test_only_caddy_publishes_ports(self):
        published = [name for name, block in self.services.items() if re.search(r'(?m)^    ports:', block)]
        self.assertEqual(published, ['caddy'])
        self.assertNotRegex(self.text, r'(?m)^\s+ports:.*\n(\s+- "?\d+:8000)', 'an app port is published')

    def test_demo_payments_are_never_switched_on(self):
        for path in ('deploy/compose.yaml', 'Dockerfile'):
            with self.subTest(path):
                self.assertNotIn('KE_SIMULATED_PAYMENTS', read(path))
        env = read('deploy/.env.example')
        self.assertFalse([l for l in env.splitlines() if l.startswith('KE_SIMULATED_PAYMENTS')])

    def test_the_sites_trust_one_proxy_and_know_each_other_and_the_router(self):
        shared = self.text.split('x-site-env: &site-env', 1)[1].split('\nservices:', 1)[0]
        self.assertIn('KE_FORWARDED_HOPS: "1"', shared)
        self.assertIn('KE_ROUTING_URL: http://osrm:5000', shared)
        self.assertIn('KE_COURIER_SITE_URL: https://courier.${DOMAIN', shared)
        self.assertIn('KE_RESTAURANT_SITE_URL: https://restaurant.${DOMAIN', shared)
        for site in SITES:
            self.assertIn('<<: *site-env', self.services[site])

    def test_the_app_image_is_built_once_and_shared_by_every_site(self):
        built = [name for name, block in self.services.items() if re.search(r'(?m)^    build:', block)]
        self.assertEqual(built, ['migrate'])  # several builds of one tag at once collide
        anchor = self.text.split('x-site: &site', 1)[1].split('\nx-site-env', 1)[0]
        self.assertNotIn('build:', anchor)
        self.assertIn('pull_policy: never', anchor)

    def test_the_database_is_migrated_before_any_site_starts(self):
        self.assertIn('"alembic", "upgrade", "head"', self.services['migrate'])
        self.assertIn('migrate:\n      condition: service_completed_successfully', self.text.split('x-site-env')[0])

    def test_the_road_router_is_prepared_from_the_rwanda_map_before_it_serves(self):
        self.assertIn('rwanda-latest.osm.pbf', self.services['osrm-map'])
        self.assertIn('osrm-customize', self.services['osrm-prepare'])
        self.assertIn('osrm-prepare:\n        condition: service_completed_successfully', self.services['osrm'])
        self.assertIn('"--algorithm", "mld"', self.services['osrm'])

    def test_images_are_pinned_where_a_new_release_could_change_prices(self):
        self.assertRegex(self.services['osrm'], r'osrm-backend:v\d+\.\d+\.\d+')  # the router decides every fee

    def test_the_virus_scanner_is_optional(self):
        self.assertIn('profiles: [scan]', self.services['clamav'])


class CaddyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read('deploy/Caddyfile')

    def block(self, host):
        match = re.search(r'(?m)^' + re.escape(host) + r' \{\n(.*?)\n\}', self.text, re.S)
        self.assertIsNotNone(match, host)
        return match.group(1)

    def test_each_address_goes_to_its_own_site(self):
        for host, site in (('{$DOMAIN}', 'customer'), ('restaurant.{$DOMAIN}', 'restaurant'),
                           ('courier.{$DOMAIN}', 'courier'), ('admin.{$DOMAIN}', 'admin')):
            with self.subTest(host):
                self.assertIn(f'reverse_proxy {site}:8000', self.block(host))

    def test_the_admin_site_is_closed_to_addresses_not_on_the_list(self):
        admin = self.block('admin.{$DOMAIN}')
        self.assertIn('not remote_ip {$ADMIN_ALLOWED_IPS}', admin)
        self.assertLess(admin.index('respond @outsider'), admin.index('reverse_proxy'))

    def test_an_uptime_checker_outside_the_list_may_read_only_the_admin_health(self):
        admin = self.block('admin.{$DOMAIN}')
        outsider = re.search(r'@outsider \{\n(.*?)\n\t\}', admin, re.S)
        self.assertIsNotNone(outsider)
        rules = sorted(line.strip() for line in outsider.group(1).splitlines() if line.strip())
        self.assertEqual(rules, ['not path /health', 'not remote_ip {$ADMIN_ALLOWED_IPS}'])  # both must hold to refuse

    def test_uploads_fit_through_the_proxy(self):
        self.assertIn('max_size 27MB', self.text)  # the app's own limits (8 MB a photo) stay the real check


class ImageTests(unittest.TestCase):
    def test_the_image_never_takes_secrets_tests_or_the_design_files(self):
        ignore = [l for l in read('.dockerignore').splitlines() if l and not l.startswith('#')]
        self.assertEqual(ignore[0], '**')  # everything is left out unless named below
        allowed = {l[1:] for l in ignore if l.startswith('!')}
        self.assertNotIn('deploy/.env', allowed)
        self.assertFalse([a for a in allowed if a.startswith(('backend_lab', 'design-mockups', 'frontend', 'docs'))])

    def test_the_container_runs_as_an_ordinary_user_behind_the_proxy(self):
        docker = read('Dockerfile')
        self.assertIn('USER kigali', docker)
        self.assertIn('"--proxy-headers"', docker)
        self.assertIn('"app.main:create"', docker)

    def test_the_secrets_file_is_never_committed(self):
        self.assertIn('deploy/.env', read('.gitignore').splitlines())

    def test_the_example_settings_hold_no_real_secret(self):
        env = dict(l.split('=', 1) for l in read('deploy/.env.example').splitlines() if l and not l.startswith('#'))
        self.assertEqual(env['KE_AUTH_SECRET'], '')
        self.assertIn('PASSWORD', env['KE_DATABASE_URL'])
        self.assertEqual((env['KE_AT_USERNAME'], env['KE_AT_API_KEY']), ('', ''))
        for key in ('DOMAIN', 'ACME_EMAIL', 'ADMIN_ALLOWED_IPS', 'KE_SMS_PROVIDER'):
            self.assertIn(key, env)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class MakeAdminTests(unittest.TestCase):
    def setUp(self):
        import sqlalchemy as sa
        import make_admin
        self.sa, self.make_admin = sa, make_admin
        self.url, drop = pg_testdb.create_migrated_database()
        self.addCleanup(drop)
        self.engine = sa.create_engine(self.url)
        self.addCleanup(self.engine.dispose)

    def run_it(self, *argv, url=None):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.make_admin.main(list(argv), {'KE_DATABASE_URL': url or self.url})
        return out.getvalue()

    def admins(self):
        with self.engine.connect() as c:
            return c.execute(self.sa.text("SELECT phone FROM users WHERE role = 'admin'")).scalars().all()

    def test_it_makes_the_admin_once_and_a_second_run_changes_nothing(self):
        self.assertIn('created', self.run_it('0788 123 456'))
        self.assertIn('exists', self.run_it('0788123456'))
        self.assertEqual(self.admins(), ['+250788123456'])

    def test_a_customer_number_is_not_quietly_promoted(self):
        with self.engine.begin() as c:
            c.execute(self.sa.text("INSERT INTO users (id, role, phone) VALUES ('u1', 'customer', '+250788123456')"))
        with self.assertRaises(SystemExit) as stop:
            self.run_it('0788123456')
        self.assertIn('customer account', str(stop.exception))
        self.assertEqual(self.admins(), [])

    def test_bad_input_stops_with_a_plain_message(self):
        for argv in ((), ('0788123456', 'extra'), ('12345',)):
            with self.subTest(argv), self.assertRaises(SystemExit):
                self.run_it(*argv)

    def test_a_database_that_is_not_fully_migrated_is_refused(self):
        behind, drop = pg_testdb.create_migrated_database('0026')
        self.addCleanup(drop)
        with self.assertRaises(SystemExit) as stop:
            self.run_it('0788123456', url=behind)
        self.assertIn('not up to date', str(stop.exception))

if __name__ == '__main__':
    unittest.main()
