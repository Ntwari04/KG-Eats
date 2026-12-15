"""Courier photos are scanned for viruses (ClamAV) before they are stored.

app/scanner.py speaks clamd's INSTREAM protocol over TCP. These tests run it against a small fake clamd, so no
ClamAV install is needed. Rules under test:
  - a clean verdict lets the photo through; an infected verdict refuses it (HTTP 422);
  - anything else (the scanner down, slow, confused, or answering with an error) refuses it too, with a different
    message (HTTP 503), because an unchecked photo is never stored ("fail closed");
  - only real photos are sent to the scanner (a script renamed .jpg is refused before it gets there);
  - with KE_CLAMD unset nothing changes (development) and the server says so at start-up;
  - the virus name and the file never reach the visitor or the log.

The protocol tests need no database; the upload tests need Postgres (see pg_testdb.py).
"""
import os
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import scanner  # noqa: E402  (standard library only)

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from datetime import datetime, timezone
    from fastapi.testclient import TestClient
    from app import audit, documents
    from app.api import create_app
    from app.auth import AuthConfig, AuthService

EICAR = b'X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*'
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64


class FakeClamd:
    """A throw-away clamd. `mode` picks how it behaves; `received` holds what each connection sent."""

    def __init__(self, mode='scan'):
        self.mode = mode
        self.ping_reply = b'PONG\0'
        self.pings = 0
        self.received = []
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.stop = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def close(self):
        self.stop = True
        self.sock.close()

    def serve(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        with conn:
            conn.settimeout(5)
            try:
                if self.mode == 'hang':
                    time.sleep(5)
                    return
                if self.mode == 'drop':
                    return
                command = self.command(conn)
                if command == b'zPING\0':
                    self.pings += 1
                    conn.sendall(self.ping_reply)
                    return
                assert command == b'zINSTREAM\0', command
                data = self.stream(conn)
                self.received.append(data)
                if self.mode == 'closed_without_reply':
                    return
                if self.mode == 'scan':
                    reply = b'stream: Eicar-Test-Signature FOUND\0' if EICAR in data else b'stream: OK\0'
                else:
                    reply = {'ok': b'stream: OK\0', 'found': b'stream: Win.Test.OK FOUND\0',
                             'error': b'INSTREAM size limit exceeded. ERROR\0', 'garbage': b'hello\0',
                             'empty': b'\0', 'huge': b'x' * 100_000, 'okfound': b'stream: OK FOUND\0',
                             'errorok': b'stream: Broken: OK ERROR\0',
                             'foundthenerror': b'stream: x FOUND ERROR\0',
                             'longok': b'x' * 2000 + b'stream: OK\0'}[self.mode]
                conn.sendall(reply)
            except OSError:
                pass

    @staticmethod
    def command(conn):
        out = b''
        while not out.endswith(b'\0'):
            part = conn.recv(1)
            if not part:
                raise OSError('closed')
            out += part
        return out

    @staticmethod
    def stream(conn):
        def take(n):
            buf = b''
            while len(buf) < n:
                part = conn.recv(n - len(buf))
                if not part:
                    raise OSError('closed')
                buf += part
            return buf
        out = b''
        while True:
            (n,) = struct.unpack('>I', take(4))
            if n == 0:
                return out
            out += take(n)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeClamd()
        self.addCleanup(self.fake.close)

    def scan(self, data, mode=None, timeout=2.0, port=None, chunk=64 * 1024):
        if mode:
            self.fake.mode = mode
        return scanner.ClamdScanner('127.0.0.1', port or self.fake.port, timeout, chunk).scan(data)

    def test_a_clean_file_passes_and_the_scanner_received_exactly_its_bytes_in_several_chunks(self):
        data = os.urandom(200_000)
        self.assertIsNone(self.scan(data))
        self.assertEqual(self.fake.received, [data])

    def test_a_small_chunk_size_still_delivers_everything(self):
        data = os.urandom(1000)
        self.assertIsNone(self.scan(data, chunk=7))
        self.assertEqual(self.fake.received, [data])

    def test_an_empty_or_bytearray_input_is_fine(self):
        self.assertIsNone(self.scan(b''))
        self.assertIsNone(self.scan(bytearray(PNG)))
        self.assertEqual(self.fake.received, [b'', PNG])

    def test_a_virus_is_refused_and_the_error_does_not_carry_its_name(self):
        with self.assertRaises(scanner.Infected) as caught:
            self.scan(PNG + EICAR)
        self.assertNotIn('Eicar', str(caught.exception))

    def test_a_signature_called_ok_is_still_an_infection(self):
        with self.assertRaises(scanner.Infected):
            self.scan(PNG, mode='found')
        with self.assertRaises(scanner.Infected):
            self.scan(PNG, mode='okfound')

    def test_anything_but_a_clear_verdict_is_unavailable_never_clean(self):
        for mode in ('error', 'garbage', 'empty', 'huge', 'errorok', 'closed_without_reply', 'drop', 'foundthenerror',
                     'longok'):
            with self.subTest(mode), self.assertRaises(scanner.ScanUnavailable):
                self.scan(PNG, mode=mode)

    def test_an_over_long_reply_is_refused_even_when_it_ends_in_ok(self):
        with self.assertRaises(scanner.ScanUnavailable):
            self.scan(PNG, mode='longok')

    def test_a_reply_that_says_found_but_ends_in_an_error_is_not_a_clear_verdict(self):
        with self.assertRaises(scanner.ScanUnavailable):
            self.scan(PNG, mode='foundthenerror')

    def test_a_scanner_that_never_answers_is_given_up_on(self):
        started = time.monotonic()
        with self.assertRaises(scanner.ScanUnavailable):
            self.scan(PNG, mode='hang', timeout=0.4)
        self.assertLess(time.monotonic() - started, 3)

    def test_a_scanner_that_is_not_there_is_unavailable(self):
        free = socket.socket()
        free.bind(('127.0.0.1', 0))
        port = free.getsockname()[1]
        free.close()  # nothing listens here now
        with self.assertRaises(scanner.ScanUnavailable):
            self.scan(PNG, port=port)

    def test_an_unknown_host_is_unavailable(self):
        with self.assertRaises(scanner.ScanUnavailable):
            scanner.ClamdScanner('no-such-host.invalid', 3310, 1.0).scan(PNG)

    def test_the_two_failures_are_different_kinds_and_never_a_clean_pass(self):
        self.assertFalse(issubclass(scanner.Infected, scanner.ScanUnavailable))
        self.assertFalse(issubclass(scanner.ScanUnavailable, scanner.Infected))
        for kind in (scanner.Infected, scanner.ScanUnavailable):
            self.assertTrue(issubclass(kind, scanner.ScanError))

    # --- is it there? -------------------------------------------------------------------------------------
    def ping(self, timeout=2.0, port=None):
        return scanner.ClamdScanner('127.0.0.1', port or self.fake.port, timeout).ping()

    def test_a_scanner_that_answers_pong_is_up(self):
        self.assertIsNone(self.ping())
        self.assertEqual(self.fake.pings, 1)

    def test_anything_but_pong_means_it_is_not_usable(self):
        for reply in (b'NOPE\0', b'\0', b'PONG PONG\0', b'x' * 5000):
            self.fake.ping_reply = reply
            with self.subTest(reply[:10]), self.assertRaises(scanner.ScanUnavailable):
                self.ping()

    def test_a_ping_to_a_scanner_that_is_down_or_silent_fails_quickly(self):
        free = socket.socket()
        free.bind(('127.0.0.1', 0))
        port = free.getsockname()[1]
        free.close()
        with self.assertRaises(scanner.ScanUnavailable):
            self.ping(port=port)
        self.fake.mode = 'hang'
        started = time.monotonic()
        with self.assertRaises(scanner.ScanUnavailable):
            scanner.ClamdScanner('127.0.0.1', self.fake.port, 30).ping()  # a long scan wait must not slow a status check
        self.assertLess(time.monotonic() - started, 4)

    def test_the_status_is_off_ok_or_down_and_never_raises(self):
        self.assertEqual(scanner.status(None), 'off')
        self.assertEqual(scanner.status(scanner.ClamdScanner('127.0.0.1', self.fake.port, 2)), 'ok')
        self.fake.ping_reply = b'NOPE\0'
        self.assertEqual(scanner.status(scanner.ClamdScanner('127.0.0.1', self.fake.port, 2)), 'down')

        class Odd:
            def ping(self):
                raise RuntimeError('anything at all')
        self.assertEqual(scanner.status(Odd()), 'down')

    def test_only_bytes_can_be_scanned(self):
        for bad in (None, 'text', 5):
            with self.subTest(bad), self.assertRaises(TypeError):
                self.scan(bad)


class SettingTests(unittest.TestCase):
    def test_unset_means_no_scanning(self):
        self.assertIsNone(scanner.from_env({}))

    def test_host_and_port_and_the_default_wait(self):
        s = scanner.from_env({'KE_CLAMD': 'clamav:3310'})
        self.assertEqual((s.host, s.port, s.timeout), ('clamav', 3310, 10))

    def test_the_wait_can_be_set(self):
        self.assertEqual(scanner.from_env({'KE_CLAMD': '127.0.0.1:3310', 'KE_CLAMD_TIMEOUT': '30'}).timeout, 30)

    def test_bad_settings_are_refused_and_name_the_setting(self):
        for bad in ('', 'clamav', ':3310', 'clamav:', 'clamav:0', 'clamav:65536', 'clamav:abc', 'cla mav:3310',
                    'clamav:3310:1', 'clamav:03310', ' clamav:3310', 'clamav:3310 ', 'clamav:-1'):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, 'KE_CLAMD'):
                scanner.from_env({'KE_CLAMD': bad})
        for bad in ('', '0', '121', '1.5', 'slow', '-1', ' 5'):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, 'KE_CLAMD_TIMEOUT'):
                scanner.from_env({'KE_CLAMD': 'clamav:3310', 'KE_CLAMD_TIMEOUT': bad})

    def test_a_timeout_without_a_scanner_is_a_mistake_not_a_silent_no_op(self):
        with self.assertRaisesRegex(ValueError, 'KE_CLAMD'):
            scanner.from_env({'KE_CLAMD_TIMEOUT': '5'})


class Recording:
    """A scanner that records what it was asked and answers as told."""

    def __init__(self, outcome=None):
        self.outcome, self.seen = outcome, []

    def scan(self, data):
        self.seen.append(bytes(data))
        if self.outcome:
            raise self.outcome()


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        audit.install(cls.engine)
        cfg = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=3, lockout_seconds=900,
                         max_code_requests_per_hour=50, session_ttl_seconds=604_800)
        cls.svc = AuthService(cfg, b'k' * 32, mock.Mock())
        cls.now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
        cls.docs = documents.load_documents_config()
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('cust','customer','+250788600001'),"
                              "('boss','admin','+250788600090')"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM courier_documents'))
            c.execute(sa.text('DELETE FROM uploaded_files'))

    def stored(self):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT count(*) FROM uploaded_files')).scalar()

    def store(self, data, scan=None):
        with self.engine.begin() as c:
            return documents.store_upload(c, self.docs, 'cust', 'id', data, self.now, scanner=scan)

    # --- the service ----------------------------------------------------------------------------------------
    def test_a_clean_photo_is_scanned_once_and_stored(self):
        scan = Recording()
        self.assertTrue(self.store(PNG, scan)['ref'].startswith('upload:'))
        self.assertEqual(scan.seen, [PNG])
        self.assertEqual(self.stored(), 1)

    def test_an_infected_photo_is_refused_and_nothing_is_kept(self):
        with self.assertRaises(documents.VirusFound):
            self.store(PNG, Recording(scanner.Infected))
        self.assertEqual(self.stored(), 0)

    def test_when_the_scanner_is_down_nothing_is_kept_either(self):
        with self.assertRaises(documents.ScanFailed):
            self.store(PNG, Recording(scanner.ScanUnavailable))
        self.assertEqual(self.stored(), 0)

    def test_files_that_are_not_photos_or_are_too_big_never_reach_the_scanner(self):
        scan = Recording()
        with self.assertRaises(documents.UnsupportedType):
            self.store(b'<script>alert(1)</script>', scan)
        with self.assertRaises(documents.UploadTooLarge):
            self.store(PNG + b'\0' * self.docs.max_bytes, scan)
        self.assertEqual(scan.seen, [])

    def test_a_person_over_their_file_limit_is_refused_before_a_scan_is_spent(self):
        for _ in range(self.docs.max_files_per_user):
            self.store(PNG)
        scan = Recording()
        with self.assertRaises(documents.UploadError):
            self.store(PNG, scan)
        self.assertEqual(scan.seen, [])

    def test_with_no_scanner_uploads_work_as_before(self):
        self.assertTrue(self.store(PNG)['ref'])

    # --- over HTTP ------------------------------------------------------------------------------------------
    def app(self, scan):
        return create_app(self.engine, self.svc, lambda: self.now, scanner=scan)

    def post(self, scan, data=PNG):
        http = TestClient(self.app(scan), follow_redirects=False)
        return http.post('/courier/documents/id', files={'file': ('me.png', data, 'image/png')},
                         headers={'Authorization': f"Bearer {self.svc.create_token('cust', self.now)}"})

    def test_the_api_says_422_for_a_virus_and_503_for_a_scanner_that_is_away(self):
        bad = self.post(Recording(scanner.Infected))
        self.assertEqual(bad.status_code, 422)
        self.assertIn('security check', bad.json()['detail'])
        away = self.post(Recording(scanner.ScanUnavailable))
        self.assertEqual(away.status_code, 503)
        self.assertIn('Try again', away.json()['detail'])
        self.assertEqual(self.post(Recording()).status_code, 201)
        self.assertEqual(self.stored(), 1)

    def test_what_the_visitor_is_told_never_names_the_virus_or_the_scanner(self):
        for outcome in (scanner.Infected, scanner.ScanUnavailable):
            said = self.post(Recording(outcome)).text.lower()
            for word in ('clam', 'eicar', 'virus name', 'signature', 'clamd'):
                self.assertNotIn(word, said)

    def test_a_refusal_is_logged_by_kind_with_the_person_and_nothing_from_the_file(self):
        for outcome, event in ((scanner.Infected, 'upload_infected'), (scanner.ScanUnavailable, 'upload_scan_unavailable')):
            with self.subTest(event), self.assertLogs('kigali_eats', 'WARNING') as logs:
                self.post(Recording(outcome), data=PNG + b'secret-marker')
            fields = [r.fields for r in logs.records if hasattr(r, 'fields')]
            self.assertEqual(fields, [{'kind': 'upload', 'event': event, 'actor_id': 'cust'}])
            self.assertNotIn('secret-marker', repr(logs.records) + repr(fields))
            self.assertNotIn('me.png', repr(logs.records) + repr(fields))

    # --- the browser form -----------------------------------------------------------------------------------
    def apply(self, scan):
        web = TestClient(self.app(scan), follow_redirects=False)
        web.cookies.set('ke_session', self.svc.create_token('cust', self.now))
        files = {k: (f'{k}.png', PNG, 'image/png') for k in ('doc_id', 'doc_selfie')}
        return web.post('/app/courier/apply', files=files,
                        data={'full_name': 'Test Rider', 'vehicle': 'bicycle', 'payout_phone': '0788600001'},
                        headers={'Origin': 'http://testserver'})

    def test_the_apply_form_says_what_went_wrong_and_keeps_nothing(self):
        bad = self.apply(Recording(scanner.Infected))
        self.assertEqual(bad.status_code, 422, bad.text[:300])
        self.assertIn('security check', bad.text)
        away = self.apply(Recording(scanner.ScanUnavailable))
        self.assertEqual(away.status_code, 503)
        self.assertIn('Try again', away.text)
        self.assertEqual(self.stored(), 0)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text('SELECT count(*) FROM couriers')).scalar(), 0)

    def test_the_apply_form_works_when_the_scan_is_clean(self):
        scan = Recording()
        self.assertEqual(self.apply(scan).status_code, 303)
        self.assertEqual(len(scan.seen), 2)  # the ID and the selfie

    # --- the admin board --------------------------------------------------------------------------------------
    class Up:
        host, port = 'clamav.internal', 3310

        def ping(self):
            return None

    class Down(Up):
        def ping(self):
            raise scanner.ScanUnavailable('refused')

    def board(self, scan):
        web = TestClient(self.app(scan), follow_redirects=False)
        web.cookies.set('ke_session', self.svc.create_token('boss', self.now))
        return web.get('/app/admin/operations').text

    def line(self, page):
        start = page.index('data-scanner')
        return page[page.rindex('<', 0, start):page.index('</p>', start)]

    def test_the_board_says_the_scan_is_on_calmly(self):
        line = self.line(self.board(self.Up()))
        self.assertIn('data-scanner="ok"', line)
        self.assertIn('Photo virus scan: on', line)
        self.assertNotIn('class="error"', line)

    def test_the_board_warns_when_the_scanner_cannot_be_reached_and_says_what_that_means(self):
        line = self.line(self.board(self.Down()))
        self.assertIn('data-scanner="down"', line)
        self.assertIn('class="error"', line)
        self.assertIn('role="alert"', line)
        self.assertIn('uploads are being refused', line)

    def test_the_board_says_plainly_when_scanning_is_off(self):
        line = self.line(self.board(None))
        self.assertIn('data-scanner="off"', line)
        self.assertIn('stored without being scanned', line)
        self.assertNotIn('role="alert"', line)

    def test_the_board_never_shows_where_the_scanner_is(self):
        for scan in (self.Up(), self.Down()):
            page = self.board(scan)
            self.assertNotIn('clamav.internal', page)
            self.assertNotIn('3310', page)

    def test_the_api_reports_the_scanner_to_admins(self):
        admin = {'Authorization': f"Bearer {self.svc.create_token('boss', self.now)}"}
        for scan, state in ((self.Up(), 'ok'), (self.Down(), 'down'), (None, 'off')):
            body = TestClient(self.app(scan)).get('/admin/stats', headers=admin).json()
            self.assertEqual(body['scanner'], {'state': state})

    # --- the server -----------------------------------------------------------------------------------------
    def test_the_server_builds_its_scanner_from_the_environment(self):
        from app import main
        base = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_SWEEP_EVERY': 'off'}
        with mock.patch.dict(os.environ, {**base, 'KE_CLAMD': 'clamav:3310'}):
            app = main.create()
        self.assertEqual((app.state.scanner.host, app.state.scanner.port), ('clamav', 3310))

    def test_without_a_scanner_the_server_says_so_in_its_log(self):
        from app import main
        base = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_SWEEP_EVERY': 'off'}
        env = {k: v for k, v in os.environ.items() if not k.startswith('KE_CLAMD')}
        with mock.patch.dict(os.environ, {**env, **base}, clear=True), self.assertLogs('kigali_eats', 'WARNING') as logs:
            app = main.create()
        self.assertIsNone(app.state.scanner)
        self.assertTrue(any('scanning is OFF' in line for line in logs.output))

    def test_a_bad_scanner_setting_stops_the_server_from_starting(self):
        from app import main
        env = {'KE_DATABASE_URL': self.url, 'KE_AUTH_SECRET': 'k' * 40, 'KE_CLAMD': 'nonsense'}
        with mock.patch.dict(os.environ, env), self.assertRaisesRegex(RuntimeError, 'KE_CLAMD'):
            main.create()


if __name__ == '__main__':
    unittest.main()
