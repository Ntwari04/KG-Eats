"""Sign-in codes by SMS through Africa's Talking (app/sms.py).

The sender talks HTTPS with the standard library only, so these tests hand it a fake HTTP layer and no network is
touched. Rules under test:
  - the request goes to Africa's Talking's own address (sandbox address only when asked), with the API key in a
    header, never in the address or the body;
  - only a clear "sent or queued" answer for the number counts as sent. Anything else (refused, empty, garbled,
    timed out, network down) raises SmsError, so the code is not kept and the visitor is told to try again;
  - nothing the provider or the network said, and no code, phone number or key, appears in an error;
  - the settings come from the environment, are checked at start-up, and a typo is refused instead of guessed;
  - with no provider set, the simulated sender is used and the server says so.

The sender and settings tests need no database; the sign-in route tests need Postgres (see pg_testdb.py).
"""
import io
import json
import os
import socket
import sys
import urllib.error
import unittest
from pathlib import Path
from unittest import mock

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import sms  # noqa: E402  (standard library only)

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from datetime import datetime, timezone
    from fastapi.testclient import TestClient
    from app import audit
    from app.api import create_app
    from app.auth import AuthConfig, AuthService

PHONE = '+250788123456'
CODE = '482915'
KEY = 'atsk_live_0123456789abcdef'


class FakeResponse:
    def __init__(self, body, status=201):
        self.body, self.status = body if isinstance(body, bytes) else json.dumps(body).encode(), status

    def read(self, *_):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def answer(*codes, status=201):
    recipients = [{'number': PHONE, 'statusCode': code, 'status': 'Success' if code in (100, 101, 102) else 'Failed',
                   'cost': 'RWF 12.0000'} for code in codes]
    return FakeResponse({'SMSMessageData': {'Message': 'Sent to 1/1', 'Recipients': recipients}}, status)


class Wire:
    """A fake urllib opener: records the request and replies with what it was given (or raises it)."""

    def __init__(self, reply):
        self.reply, self.requests, self.timeouts = reply, [], []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        self.timeouts.append(timeout)
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


def sender(reply, **kw):
    wire = Wire(reply)
    return sms.AfricasTalkingSender(kw.pop('username', 'kigali'), kw.pop('api_key', KEY), opener=wire, **kw), wire


class SenderTests(unittest.TestCase):
    def test_a_code_is_posted_to_africas_talking_with_the_key_in_a_header(self):
        s, wire = sender(answer(101))
        s.send(PHONE, CODE)
        (req,) = wire.requests
        self.assertEqual(req.full_url, 'https://api.africastalking.com/version1/messaging')
        self.assertEqual(req.get_method(), 'POST')
        self.assertEqual(req.get_header('Apikey'), KEY)
        self.assertEqual(req.get_header('Accept'), 'application/json')
        self.assertEqual(req.get_header('Content-type'), 'application/x-www-form-urlencoded')
        body = req.data.decode()
        self.assertIn('username=kigali', body)
        self.assertIn('to=%2B250788123456', body)
        self.assertIn(CODE, body)
        self.assertNotIn(KEY, req.full_url + body)  # the key travels in the header only
        self.assertNotIn('from=', body)

    def test_the_sandbox_has_its_own_address_and_a_sender_name_is_sent_only_when_set(self):
        s, wire = sender(answer(101), sandbox=True, sender_id='KigaliEats')
        s.send(PHONE, CODE)
        self.assertEqual(wire.requests[0].full_url, 'https://api.sandbox.africastalking.com/version1/messaging')
        self.assertIn('from=KigaliEats', wire.requests[0].data.decode())

    def test_the_message_tells_people_not_to_share_the_code(self):
        s, wire = sender(answer(101))
        s.send(PHONE, CODE)
        message = wire.requests[0].data.decode()
        self.assertIn('Kigali', message)
        self.assertIn('share', message)

    def test_sent_and_queued_answers_count_as_sent(self):
        for code in (100, 101, 102):
            with self.subTest(code):
                s, _ = sender(answer(code))
                s.send(PHONE, CODE)  # no error

    def test_every_other_answer_is_a_failure_and_says_nothing_about_why(self):
        for codes in ((401,), (403,), (405,), (406,), (500,), (101, 403), ()):
            with self.subTest(codes):
                s, _ = sender(answer(*codes))
                with self.assertRaises(sms.SmsError) as err:
                    s.send(PHONE, CODE)
                self.assertNotIn('Failed', str(err.exception))
                self.assertNotIn('RWF', str(err.exception))

    def test_a_good_looking_body_with_a_bad_http_status_is_still_a_failure(self):
        for status in (400, 401, 500, 503, 202):
            with self.subTest(status):
                s, _ = sender(answer(101, status=status))
                with self.assertRaises(sms.SmsError):
                    s.send(PHONE, CODE)

    def test_a_garbled_or_missing_answer_is_a_failure(self):
        for reply in (FakeResponse(b'<html>gateway</html>'), FakeResponse(b''), FakeResponse({'nope': 1}),
                      FakeResponse({'SMSMessageData': 'x'}), FakeResponse([1, 2]), FakeResponse(b'\xff\xfe'),
                      FakeResponse({'SMSMessageData': {'Recipients': [{'statusCode': '101'}]}}),
                      FakeResponse({'SMSMessageData': {'Recipients': [{'statusCode': True}]}})):
            with self.subTest(reply.body[:30]):
                s, _ = sender(reply)
                with self.assertRaises(sms.SmsError):
                    s.send(PHONE, CODE)

    def test_network_trouble_and_http_errors_are_failures(self):
        for problem in (urllib.error.URLError('down'), socket.timeout('slow'), TimeoutError(), ConnectionResetError(),
                        urllib.error.HTTPError('https://x', 401, 'no', {}, io.BytesIO(b'')), OSError('boom')):
            with self.subTest(type(problem).__name__):
                s, _ = sender(problem)
                with self.assertRaises(sms.SmsError):
                    s.send(PHONE, CODE)

    def test_an_error_never_contains_the_code_the_number_the_key_or_the_providers_words(self):
        for reply in (urllib.error.URLError(f'{PHONE} {CODE} {KEY}'), answer(403), FakeResponse(f'{CODE} {KEY}'.encode())):
            s, _ = sender(reply)
            with self.assertRaises(sms.SmsError) as err:
                s.send(PHONE, CODE)
            text = repr(err.exception) + str(err.exception)
            for secret in (CODE, PHONE, KEY, '250788'):
                self.assertNotIn(secret, text)
            self.assertIsNone(err.exception.__cause__)  # no chained error carrying the details either

    def test_a_slow_provider_is_not_waited_for_forever(self):
        s, wire = sender(answer(101), timeout=7)
        s.send(PHONE, CODE)
        self.assertEqual(wire.timeouts, [7])
        s2, wire2 = sender(answer(101))
        s2.send(PHONE, CODE)
        self.assertEqual(wire2.timeouts, [sms.DEFAULT_TIMEOUT])

    def reason_logged(self, reply):
        s, _ = sender(reply)
        with self.assertLogs('kigali_eats', 'WARNING') as logged, self.assertRaises(sms.SmsError):
            s.send(PHONE, CODE)
        (line,) = logged.output
        for secret in (CODE, PHONE, KEY, '250788', 'Failed', 'RWF', 'gateway'):
            self.assertNotIn(secret, line)  # only fixed words and numbers
        return line

    def test_a_failed_send_logs_a_short_safe_reason_so_the_cause_can_be_found(self):
        cases = [
            (urllib.error.HTTPError('https://x', 401, 'no', {}, io.BytesIO(b'bad key ' + KEY.encode())), 'http-401'),
            (urllib.error.HTTPError('https://x', 503, 'down', {}, io.BytesIO(b'')), 'http-503'),
            (answer(101, status=500), 'http-500'),
            (answer(403), 'provider-status-403'),
            (answer(101, 405), 'provider-status-405'),
            (answer(), 'no-recipients'),
            (FakeResponse(b'<html>gateway</html>'), 'unreadable-reply'),
            (FakeResponse({'nope': 1}), 'unexpected-reply'),
            (urllib.error.URLError(f'{PHONE} {CODE}'), 'network'),
            (socket.timeout('slow'), 'network'),
            (answer(10000), 'unexpected-reply'),  # a number outside the provider's range is not trusted into the log
            (answer(10 ** 40), 'unexpected-reply'),
            (urllib.error.HTTPError('https://x', 700, 'odd', {}, io.BytesIO(b'')), 'unexpected-reply'),
            (answer(101, status=99999), 'unexpected-reply'),
        ]
        for reply, reason in cases:
            with self.subTest(reason):
                self.assertTrue(self.reason_logged(reply).endswith(f'sms not sent: {reason}'), reason)

    def test_the_reason_is_also_on_the_error_object_but_never_in_what_the_visitor_sees(self):
        s, _ = sender(answer(403))
        with self.assertLogs('kigali_eats', 'WARNING'), self.assertRaises(sms.SmsError) as err:
            s.send(PHONE, CODE)
        self.assertEqual(err.exception.reason, 'provider-status-403')
        self.assertEqual(str(err.exception), 'The code could not be sent.')

    def test_a_good_send_logs_nothing(self):
        s, _ = sender(answer(101))
        with self.assertNoLogs('kigali_eats', 'WARNING'):
            s.send(PHONE, CODE)

    def test_the_key_is_not_shown_when_the_sender_is_printed(self):
        s, _ = sender(answer(101))
        self.assertNotIn(KEY, repr(s) + str(s))

    def test_the_number_and_code_are_checked_before_anything_is_sent(self):
        s, wire = sender(answer(101))
        for phone, code in (('0788123456', CODE), ('+250788123456\n', CODE), (PHONE, ''), (PHONE, 'abc'),
                            (PHONE, CODE + '&to=%2B1'), (None, CODE), (PHONE, None)):
            with self.subTest((phone, code)), self.assertRaises(ValueError):
                s.send(phone, code)
        self.assertEqual(wire.requests, [])


class SettingsTests(unittest.TestCase):
    BASE = {'KE_SMS_PROVIDER': 'africastalking', 'KE_AT_USERNAME': 'kigali', 'KE_AT_API_KEY': KEY}

    def test_nothing_set_means_the_simulated_sender(self):
        self.assertIsNone(sms.from_env({}))

    def test_a_complete_setting_builds_the_sender(self):
        s = sms.from_env(self.BASE)
        self.assertIsInstance(s, sms.AfricasTalkingSender)
        self.assertFalse(s.sandbox)
        self.assertIsNone(s.sender_id)

    def test_optional_settings(self):
        s = sms.from_env({**self.BASE, 'KE_AT_SENDER_ID': 'KigaliEats', 'KE_AT_SANDBOX': 'on', 'KE_AT_TIMEOUT': '15'})
        self.assertTrue(s.sandbox)
        self.assertEqual((s.sender_id, s.timeout), ('KigaliEats', 15))
        self.assertFalse(sms.from_env({**self.BASE, 'KE_AT_SANDBOX': 'off'}).sandbox)

    def test_missing_pieces_are_named(self):
        for missing in ('KE_AT_USERNAME', 'KE_AT_API_KEY'):
            env = {k: v for k, v in self.BASE.items() if k != missing}
            with self.subTest(missing), self.assertRaises(ValueError) as err:
                sms.from_env(env)
            self.assertIn(missing, str(err.exception))

    def test_provider_settings_without_a_provider_are_refused_not_ignored(self):
        for name in ('KE_AT_USERNAME', 'KE_AT_API_KEY', 'KE_AT_SENDER_ID', 'KE_AT_SANDBOX', 'KE_AT_TIMEOUT'):
            with self.subTest(name), self.assertRaises(ValueError) as err:
                sms.from_env({name: 'x'})
            self.assertIn('KE_SMS_PROVIDER', str(err.exception))

    def test_a_typo_or_odd_value_is_refused_and_never_echoed(self):
        bad = [{'KE_SMS_PROVIDER': 'africas-talking'}, {'KE_SMS_PROVIDER': 'twilio'},
               {**self.BASE, 'KE_AT_USERNAME': 'ki gali'}, {**self.BASE, 'KE_AT_USERNAME': 'x' * 65},
               {**self.BASE, 'KE_AT_API_KEY': 'has space'}, {**self.BASE, 'KE_AT_API_KEY': ''},
               {**self.BASE, 'KE_AT_SENDER_ID': 'WayTooLongName'}, {**self.BASE, 'KE_AT_SENDER_ID': 'a b'},
               {**self.BASE, 'KE_AT_SANDBOX': 'maybe'}, {**self.BASE, 'KE_AT_TIMEOUT': '0'},
               {**self.BASE, 'KE_AT_TIMEOUT': '121'}, {**self.BASE, 'KE_AT_TIMEOUT': 'ten'}]
        for env in bad:
            with self.subTest(env), self.assertRaises(ValueError) as err:
                sms.from_env(env)
            for value in env.values():
                if len(value) > 3:
                    self.assertNotIn(value, str(err.exception))


class FailingSender:
    def send(self, phone, code):
        raise sms.SmsError('The code could not be sent.')


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class SignInRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        audit.install(cls.engine)
        cls.cfg = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=3, lockout_seconds=900,
                             max_code_requests_per_hour=50, session_ttl_seconds=604_800)
        cls.now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM auth_codes'))

    def client(self, sender):
        svc = AuthService(self.cfg, b'k' * 32, sender)
        return TestClient(create_app(self.engine, svc, lambda: self.now), follow_redirects=False)

    def codes_kept(self):
        with self.engine.begin() as c:
            return c.execute(sa.text('SELECT count(*) FROM auth_codes')).scalar()

    def test_a_failed_send_tells_the_visitor_to_try_again_and_keeps_no_code(self):
        page = self.client(FailingSender()).post('/app/sign-in', data={'phone': '0788123456'})
        self.assertEqual(page.status_code, 503)
        self.assertIn('could not be sent', page.text)
        self.assertIn('0788123456', page.text)  # the number they typed stays in the form
        self.assertEqual(self.codes_kept(), 0)  # so a failed send never uses up one of the hourly requests

    def test_the_api_answers_503_in_the_same_case(self):
        reply = self.client(FailingSender()).post('/auth/request-code', json={'phone': '0788123456'})
        self.assertEqual(reply.status_code, 503)
        self.assertEqual(reply.json(), {'detail': 'The code could not be sent.'})
        self.assertEqual(self.codes_kept(), 0)

    def test_a_working_sender_still_gets_the_code_to_the_code_page(self):
        sender = mock.Mock()
        page = self.client(sender).post('/app/sign-in', data={'phone': '0788123456'})
        self.assertEqual(page.status_code, 200)
        sender.send.assert_called_once()
        self.assertEqual(self.codes_kept(), 1)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class StartUpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()

    @classmethod
    def tearDownClass(cls):
        cls.drop()

    def build(self, **extra):
        from app import main
        env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'x' * 40, 'KE_SWEEP_EVERY': 'off', **extra}
        with mock.patch.dict('os.environ', env, clear=False):
            for name in ('KE_SMS_PROVIDER', 'KE_AT_USERNAME', 'KE_AT_API_KEY', 'KE_AT_SENDER_ID', 'KE_AT_SANDBOX',
                         'KE_AT_TIMEOUT'):
                if name not in extra:
                    os.environ.pop(name, None)
            return main.create()

    def test_the_provider_sender_is_used_when_the_settings_are_there(self):
        app = self.build(KE_SMS_PROVIDER='africastalking', KE_AT_USERNAME='kigali', KE_AT_API_KEY=KEY)
        self.assertIsInstance(app.state.auth.sender, sms.AfricasTalkingSender)
        app.state.engine.dispose() if hasattr(app.state, 'engine') else None

    def test_without_settings_the_simulated_sender_is_used_and_the_server_says_codes_are_not_delivered(self):
        from app.auth import SimulatedCodeSender
        with self.assertLogs('kigali_eats', 'WARNING') as logged:
            app = self.build()
        self.assertIsInstance(app.state.auth.sender, SimulatedCodeSender)
        self.assertTrue(any('SIMULATED SMS' in line for line in logged.output))

    def test_a_wrong_setting_stops_the_server_from_starting_without_echoing_it(self):
        with self.assertRaises(RuntimeError) as err:
            self.build(KE_SMS_PROVIDER='africas-talking')
        self.assertNotIn('africas-talking', str(err.exception))
        self.assertIn('KE_SMS_PROVIDER', str(err.exception))

    def test_the_settings_are_listed_in_the_servers_header(self):
        self.assertIn('KE_SMS_PROVIDER', (ROOT / 'app' / 'main.py').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
