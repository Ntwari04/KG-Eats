"""run_demo.py must not touch the database when its port is already taken: starting a second copy used to reset
ke_demo underneath the first copy, which then sent everybody back to the phone-number page."""
import socket
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import run_demo  # noqa: E402


class PortCheckTests(unittest.TestCase):
    def test_a_taken_port_is_reported_as_not_free(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            s.listen()
            self.assertFalse(run_demo.port_is_free(s.getsockname()[1]))

    def test_a_free_port_is_reported_as_free(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        self.assertTrue(run_demo.port_is_free(port))

    def test_main_stops_before_touching_the_database_when_the_port_is_taken(self):
        calls = []
        original = (run_demo.port_is_free, run_demo.container_password, run_demo.fresh_database)
        run_demo.port_is_free = lambda port: False
        run_demo.container_password = lambda: calls.append('password') or 'x'
        run_demo.fresh_database = lambda server: calls.append('reset') or 'url'
        try:
            with self.assertRaises(SystemExit) as stopped:
                run_demo.main()
        finally:
            run_demo.port_is_free, run_demo.container_password, run_demo.fresh_database = original
        self.assertEqual(calls, [], 'nothing may run before the port check')
        self.assertIn('already in use', str(stopped.exception))


class RequestLogTests(unittest.TestCase):
    def test_requests_are_logged_by_default_so_a_bounce_back_to_sign_in_can_be_seen(self):
        self.assertEqual(run_demo.log_level({}), 'info')

    def test_the_log_can_be_switched_off_or_left_on_explicitly(self):
        for off in ('0', 'off', 'false', 'no', 'OFF'):
            self.assertEqual(run_demo.log_level({'KE_DEMO_LOG': off}), 'warning', off)
        for on in ('1', 'on', 'true', 'yes'):
            self.assertEqual(run_demo.log_level({'KE_DEMO_LOG': on}), 'info', on)

    def test_a_typo_is_refused_instead_of_guessed(self):
        with self.assertRaises(SystemExit) as stopped:
            run_demo.log_level({'KE_DEMO_LOG': 'maybe'})
        self.assertIn('KE_DEMO_LOG', str(stopped.exception))
        self.assertNotIn('maybe', str(stopped.exception))  # never echo what was typed


if __name__ == '__main__':
    unittest.main()
