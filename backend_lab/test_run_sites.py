"""run_sites.py starts the four sites (customer, restaurant, courier, admin) together, each on its own port, all on the
database in KE_DATABASE_URL. The admin site starts first and alone, because only it may make the first admin account;
the others start once it answers. One Ctrl+C stops them all.

The tests use fake processes: nothing is really started.
"""
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_sites  # noqa: E402

ENV = {'KE_DATABASE_URL': 'postgresql+psycopg://nobody@127.0.0.1:1/none', 'KE_AUTH_SECRET': 'k' * 48}
SITES = ('customer', 'restaurant', 'courier', 'admin')


class FakeProcess:
    def __init__(self, site, cmd, env, lines=()):
        self.site, self.cmd, self.env = site, cmd, env
        self.stdout = iter(lines)
        self.code = None
        self.terminated = False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -15

    def kill(self):
        self.code = -9

    def wait(self, timeout=None):
        return self.code


class Fleet:
    """What main() was given in place of real processes."""
    def __init__(self, ready=True, die_after=None):
        self.spawned, self.ready_ports, self.sleeps = [], [], 0
        self.ready = ready
        self.die_after = die_after  # (site, polls): that process exits after this many sleeps

    def spawn(self, site, cmd, env):
        p = FakeProcess(site, cmd, env)
        self.spawned.append(p)
        return p

    def wait_ready(self, port, proc, timeout):
        self.ready_ports.append(port)
        return self.ready

    def sleep(self, seconds):
        self.sleeps += 1
        if self.die_after and self.sleeps >= self.die_after[1]:
            for p in self.spawned:
                if p.site == self.die_after[0]:
                    p.code = 1
        if self.sleeps > 5:
            raise KeyboardInterrupt  # the person pressed Ctrl+C


class PlanTests(unittest.TestCase):
    def test_each_site_gets_its_own_port_counted_from_the_base(self):
        self.assertEqual(run_sites.ports_for(8010), {'customer': 8010, 'restaurant': 8011, 'courier': 8012, 'admin': 8013})
        self.assertEqual(run_sites.ports_for(9000)['admin'], 9003)

    def test_the_defaults_are_the_safe_choice(self):
        a = run_sites.parse_args([])
        self.assertEqual((a.base_port, a.admin, a.load_demo, a.simulated_payments), (8010, None, False, False))

    def test_the_admin_site_starts_first_and_the_others_after_it(self):
        self.assertEqual(run_sites.START_ORDER[0], 'admin')
        self.assertEqual(sorted(run_sites.START_ORDER), sorted(SITES))

    def test_every_child_runs_its_own_site_on_its_own_port(self):
        a = run_sites.parse_args([])
        for site in SITES:
            cmd = run_sites.child_args(site, run_sites.ports_for(8010)[site], a)
            with self.subTest(site=site):
                self.assertEqual(cmd[cmd.index('--surface') + 1], site)
                self.assertEqual(cmd[cmd.index('--port') + 1], str(run_sites.ports_for(8010)[site]))

    def test_only_the_admin_site_makes_the_admin_and_loads_the_demo_and_runs_the_sweep(self):
        a = run_sites.parse_args(['--admin', '0788123456', '--load-demo'])
        for site in SITES:
            cmd = run_sites.child_args(site, 8000, a)
            with self.subTest(site=site):
                self.assertEqual('--admin' in cmd, site == 'admin')
                self.assertEqual('--load-demo' in cmd, site == 'admin')
                self.assertEqual('--no-sweep' in cmd, site != 'admin')
        self.assertEqual(run_sites.child_args('admin', 1, a)[run_sites.child_args('admin', 1, a).index('--admin') + 1],
                         '0788123456')

    def test_simulated_payments_are_only_for_the_customer_site(self):
        a = run_sites.parse_args(['--simulated-payments'])
        for site in SITES:
            with self.subTest(site=site):
                self.assertEqual('--simulated-payments' in run_sites.child_args(site, 8000, a), site == 'customer')
        off = run_sites.parse_args([])
        self.assertNotIn('--simulated-payments', run_sites.child_args('customer', 8000, off))

    def test_the_sign_in_addresses_are_listed_for_this_computer_only(self):
        urls = run_sites.urls(run_sites.ports_for(8010))
        self.assertEqual(urls['courier'], 'http://127.0.0.1:8012/app/sign-in')
        self.assertTrue(all(u.startswith('http://127.0.0.1:') for u in urls.values()))

    def test_every_line_from_a_site_says_which_site_it_came_from(self):
        line = run_sites.prefixed('courier', 'hello')
        self.assertTrue(line.startswith('[courier]') and line.endswith(' hello'), line)
        self.assertTrue(run_sites.prefixed('admin', 'x').startswith('[admin]'))
        self.assertEqual(len(run_sites.prefixed('customer', 'x').split('x')[0]), len(run_sites.prefixed('admin', 'x').split('x')[0]))


class MainTests(unittest.TestCase):
    def run_main(self, fleet, *argv, env=ENV, busy=()):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()), \
                mock.patch.object(run_sites.run_demo, 'port_is_free', lambda p: p not in busy):
            run_sites.main(list(argv), env, spawn=fleet.spawn, wait_ready=fleet.wait_ready, sleep=fleet.sleep)
        return out.getvalue()

    def stops(self, fleet, *argv, env=ENV, busy=()):
        with self.assertRaises(SystemExit) as caught:
            self.run_main(fleet, *argv, env=env, busy=busy)
        return str(caught.exception)

    def test_it_starts_the_admin_site_first_then_waits_for_it_then_starts_the_rest(self):
        fleet = Fleet()
        self.run_main(fleet, '--admin', '0788123456')
        self.assertEqual([p.site for p in fleet.spawned], ['admin', 'customer', 'restaurant', 'courier'])
        self.assertEqual(fleet.ready_ports[0], 8013)  # it waited for the admin site's port before the others

    def test_the_others_never_start_if_the_admin_site_does_not_come_up(self):
        fleet = Fleet(ready=False)
        message = self.stops(fleet)
        self.assertIn('admin site did not start', message)
        self.assertEqual([p.site for p in fleet.spawned], ['admin'])
        self.assertTrue(fleet.spawned[0].terminated)

    def test_a_busy_port_stops_everything_before_anything_starts(self):
        fleet = Fleet()
        message = self.stops(fleet, busy=(8012,))
        self.assertIn('8012', message)
        self.assertIn('courier', message)
        self.assertEqual(fleet.spawned, [])

    def test_a_missing_database_address_stops_it_before_anything_starts(self):
        fleet = Fleet()
        message = self.stops(fleet, env={'KE_AUTH_SECRET': 'k' * 48})
        self.assertIn('KE_DATABASE_URL', message)
        self.assertEqual(fleet.spawned, [])

    def test_ctrl_c_stops_all_four(self):
        fleet = Fleet()
        self.run_main(fleet)
        self.assertEqual(len(fleet.spawned), 4)
        self.assertTrue(all(p.terminated for p in fleet.spawned))

    def test_if_one_site_dies_the_rest_are_stopped_and_it_says_which(self):
        fleet = Fleet(die_after=('courier', 2))
        out = self.run_main(fleet)
        self.assertIn('courier site stopped', out)
        self.assertTrue(all(p.terminated or p.code is not None for p in fleet.spawned))
        self.assertTrue(all(p.poll() is not None for p in fleet.spawned))

    def test_one_secret_is_shared_by_all_four_sites(self):
        fleet = Fleet()
        out = self.run_main(fleet, env={'KE_DATABASE_URL': ENV['KE_DATABASE_URL']})
        secrets_ = {p.env['KE_AUTH_SECRET'] for p in fleet.spawned}
        self.assertEqual(len(secrets_), 1)
        self.assertGreaterEqual(len(next(iter(secrets_))), 32)
        self.assertIn('signed out', out)  # told once, not four times
        self.assertEqual(out.count('signed out each time'), 1)

    def test_a_given_secret_is_passed_on_and_never_printed(self):
        fleet = Fleet()
        out = self.run_main(fleet)
        self.assertEqual({p.env['KE_AUTH_SECRET'] for p in fleet.spawned}, {'k' * 48})
        self.assertNotIn('k' * 48, out)
        self.assertNotIn('postgresql', out)

    def test_the_customer_site_is_told_where_the_courier_site_is(self):
        fleet = Fleet()
        self.run_main(fleet)
        self.assertEqual({p.env['KE_COURIER_SITE_URL'] for p in fleet.spawned}, {'http://127.0.0.1:8012'})
        fleet = Fleet()
        self.run_main(fleet, env={**ENV, 'KE_COURIER_SITE_URL': 'https://couriers.example'})
        self.assertEqual({p.env['KE_COURIER_SITE_URL'] for p in fleet.spawned}, {'https://couriers.example'})

    def test_the_banner_lists_the_four_addresses(self):
        out = self.run_main(Fleet())
        for site, port in run_sites.ports_for(8010).items():
            self.assertIn(f'http://127.0.0.1:{port}/app/sign-in', out)
            self.assertIn(site, out)

    def test_children_print_straight_away_and_inherit_the_settings(self):
        fleet = Fleet()
        self.run_main(fleet)
        for p in fleet.spawned:
            self.assertEqual(p.env['PYTHONUNBUFFERED'], '1')
            self.assertEqual(p.env['KE_DATABASE_URL'], ENV['KE_DATABASE_URL'])
            self.assertEqual(p.cmd[0], sys.executable)
            self.assertTrue(p.cmd[1].endswith('run_supabase.py'))


class OneCommandTests(unittest.TestCase):
    """start.cmd runs everything with one command: settings from a local .env file, the database brought up to date
    (--migrate), then the four sites."""

    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, self.dir, True)

    def env_file(self, text):
        f = self.dir / '.env'
        f.write_text(text, encoding='utf-8')
        return f

    def run_main(self, fleet, *argv, env=ENV, env_file=None, migrate=None):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()), \
                mock.patch.object(run_sites.run_demo, 'port_is_free', lambda p: True):
            run_sites.main(list(argv), env, spawn=fleet.spawn, wait_ready=fleet.wait_ready, sleep=fleet.sleep,
                           migrate=migrate or (lambda url: self.fail('migrated without --migrate')),
                           env_file=env_file)
        return out.getvalue()

    def test_the_env_file_is_read_with_comments_quotes_and_blank_lines(self):
        f = self.env_file('# my settings\n\nKE_DATABASE_URL="postgresql+psycopg://a:p%40ss@h/db"\n'
                          "KE_AUTH_SECRET='abc'\n  KE_SMS_PROVIDER = africastalking  \nnot a setting\n=empty\n")
        self.assertEqual(run_sites.read_env_file(f), {'KE_DATABASE_URL': 'postgresql+psycopg://a:p%40ss@h/db',
                                                      'KE_AUTH_SECRET': 'abc', 'KE_SMS_PROVIDER': 'africastalking'})

    def test_a_missing_env_file_is_no_settings(self):
        self.assertEqual(run_sites.read_env_file(self.dir / 'nothing.env'), {})

    def test_settings_from_the_env_file_reach_every_site(self):
        f = self.env_file(f"KE_DATABASE_URL={ENV['KE_DATABASE_URL']}\nKE_AUTH_SECRET={'s' * 48}\n")
        fleet = Fleet()
        out = self.run_main(fleet, env={}, env_file=f)
        self.assertEqual(len(fleet.spawned), 4)
        for p in fleet.spawned:
            self.assertEqual(p.env['KE_DATABASE_URL'], ENV['KE_DATABASE_URL'])
            self.assertEqual(p.env['KE_AUTH_SECRET'], 's' * 48)
        self.assertNotIn('s' * 48, out)
        self.assertNotIn('nobody@', out)

    def test_a_setting_in_the_terminal_wins_over_the_env_file(self):
        f = self.env_file('KE_DATABASE_URL=postgresql+psycopg://from-file@h/db\n')
        fleet = Fleet()
        self.run_main(fleet, env=ENV, env_file=f)
        self.assertEqual({p.env['KE_DATABASE_URL'] for p in fleet.spawned}, {ENV['KE_DATABASE_URL']})

    def test_migrate_brings_the_database_up_to_date_before_any_site_starts(self):
        fleet, calls = Fleet(), []

        def migrate(url):
            calls.append((url, len(fleet.spawned)))
        out = self.run_main(fleet, '--migrate', migrate=migrate)
        self.assertEqual(calls, [(ENV['KE_DATABASE_URL'], 0)])
        self.assertEqual(len(fleet.spawned), 4)
        self.assertIn('Database is up to date.', out)

    def test_without_migrate_the_database_is_left_alone(self):
        self.run_main(Fleet())  # the default migrate fails the test if called

    def test_a_failed_migration_starts_nothing_and_never_shows_the_password(self):
        fleet = Fleet()

        def migrate(url):
            raise RuntimeError('connection to server failed: password authentication failed for user "postgres"')
        with self.assertRaises(SystemExit) as caught:
            self.run_main(fleet, '--migrate', env={**ENV, 'KE_DATABASE_URL': 'postgresql+psycopg://u:hunter2@h/db'},
                          migrate=migrate)
        self.assertEqual(fleet.spawned, [])
        msg = str(caught.exception)
        self.assertIn('could not be brought up to date', msg)
        self.assertIn('password authentication failed', msg)
        self.assertNotIn('hunter2', msg)

    def test_start_cmd_runs_the_sites_with_migrate_and_simulated_payments(self):
        cmd = (Path(run_sites.ROOT) / 'start.cmd').read_text(encoding='utf-8')
        self.assertIn('run_sites.py --migrate --simulated-payments %*', cmd)
        self.assertIn('.venv\\Scripts\\python.exe', cmd)
        self.assertIn('cd /d "%~dp0"', cmd)

    def test_the_env_file_is_never_committed_and_an_example_is(self):
        root = Path(run_sites.ROOT)
        self.assertIn('.env', (root / '.gitignore').read_text(encoding='utf-8').split())
        example = (root / '.env.example').read_text(encoding='utf-8')
        self.assertIn('KE_DATABASE_URL=', example)
        self.assertIn('KE_AUTH_SECRET=', example)


if __name__ == '__main__':
    unittest.main()
