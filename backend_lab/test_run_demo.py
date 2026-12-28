"""run_demo.py must not touch the database when its port is already taken: starting a second copy used to reset
ke_demo underneath the first copy, which then sent everybody back to the phone-number page."""
import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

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


class HostTests(unittest.TestCase):
    def test_the_demo_stays_on_this_computer_unless_told_otherwise(self):
        self.assertEqual(run_demo.demo_host({}), '127.0.0.1')
        self.assertEqual(run_demo.demo_host({'KE_DEMO_HOST': ' '}), '127.0.0.1')

    def test_a_home_network_address_can_be_chosen(self):
        for host in ('192.168.0.132', '10.0.0.5', '172.20.10.3', '127.0.0.1'):
            self.assertEqual(run_demo.demo_host({'KE_DEMO_HOST': host}), host)

    def test_every_interface_and_public_addresses_are_refused(self):
        for host in ('0.0.0.0', '8.8.8.8', '172.32.0.1', '169.254.1.1', '::', 'my-pc', '192.168.0.132:8020'):
            with self.subTest(host=host), self.assertRaises(SystemExit):
                run_demo.demo_host({'KE_DEMO_HOST': host})

    def test_a_copy_already_on_that_network_address_is_noticed_before_the_reset(self):
        calls = []
        original = (run_demo.port_is_free, run_demo.fresh_database)
        run_demo.port_is_free = lambda port, host='127.0.0.1': host == '127.0.0.1'
        run_demo.fresh_database = lambda server: calls.append('reset') or 'url'
        try:
            with mock.patch.dict('os.environ', {'KE_DEMO_HOST': '192.168.0.132'}), self.assertRaises(SystemExit):
                run_demo.main()
        finally:
            run_demo.port_is_free, run_demo.fresh_database = original
        self.assertEqual(calls, [])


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


AT = {'KE_SMS_PROVIDER': 'africastalking', 'KE_AT_USERNAME': 'sandbox', 'KE_AT_API_KEY': 'atsk_test_0123456789'}


class SmsChoiceTests(unittest.TestCase):
    def test_without_settings_codes_are_printed_in_the_terminal_as_before(self):
        self.assertIsNone(run_demo.sms_sender({}))

    def test_with_settings_the_real_sms_sender_is_used_so_the_sandbox_can_be_tried(self):
        from app import sms
        sender = run_demo.sms_sender(AT)
        self.assertIsInstance(sender, sms.AfricasTalkingSender)
        self.assertEqual(sender.username, 'sandbox')

    def test_the_demo_ignores_forwarded_headers_so_nobody_can_pick_their_own_address(self):
        try:
            import uvicorn  # noqa: F401
        except ImportError:
            self.skipTest('uvicorn is not installed')
        with mock.patch('uvicorn.run') as run:
            run_demo.serve(object(), '127.0.0.1', 8124, 'info')
        self.assertIs(run.call_args.kwargs['proxy_headers'], False)
        self.assertEqual(run.call_args.kwargs['host'], '127.0.0.1')

    def test_a_wrong_setting_stops_the_demo_without_echoing_the_value(self):
        with self.assertRaises(SystemExit) as stopped:
            run_demo.sms_sender({**AT, 'KE_AT_SANDBOX': 'sometimes'})
        self.assertIn('KE_AT_SANDBOX', str(stopped.exception))
        self.assertNotIn('sometimes', str(stopped.exception))

    def test_main_checks_the_sms_settings_before_it_touches_the_database(self):
        calls = []
        original = (run_demo.port_is_free, run_demo.container_password, run_demo.fresh_database)
        run_demo.port_is_free = lambda port: True
        run_demo.container_password = lambda: calls.append('password') or 'x'
        run_demo.fresh_database = lambda server: calls.append('reset') or 'url'
        try:
            with mock.patch.dict('os.environ', {'KE_SMS_PROVIDER': 'twilio'}), self.assertRaises(SystemExit):
                run_demo.main()
        finally:
            run_demo.port_is_free, run_demo.container_password, run_demo.fresh_database = original
        self.assertEqual(calls, [], 'a typo in the SMS settings must not cost you the demo database')


if __name__ == '__main__':
    unittest.main()
