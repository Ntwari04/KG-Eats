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


if __name__ == '__main__':
    unittest.main()
