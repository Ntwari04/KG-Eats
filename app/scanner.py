"""Virus scanning of uploaded photos with ClamAV (clamd), over its INSTREAM protocol on TCP.

No library: the protocol is a few lines. The photo is sent in length-prefixed chunks and clamd answers with one
line ending in OK (clean), FOUND (infected) or ERROR. Only a clear OK lets a photo through. A scanner that is down,
slow, confused or answering with an error raises ScanUnavailable, and the upload is refused: an unchecked photo is
never stored. Infected photos raise Infected. Neither error carries the virus name or the file, so nothing the
scanner said can reach a visitor or a log.

Setting (environment, because it is a deployment detail, not a business number):
    KE_CLAMD          host:port of clamd, for example clamav:3310. Unset means no scanning (development).
    KE_CLAMD_TIMEOUT  seconds to wait for clamd, 1 to 120 (default 10), only with KE_CLAMD.
Run clamd with its TCP socket on a private network that only the app can reach: the protocol has no login.
"""
import re
import socket
import struct

DEFAULT_TIMEOUT = 10
MAX_TIMEOUT = 120
PING_TIMEOUT = 2  # a status check never waits as long as a scan may
CHUNK = 64 * 1024
_MAX_REPLY = 1024


class ScanError(Exception):
    """Base of the two ways a scan can refuse a photo."""


class Infected(ScanError):
    """The scanner found a virus."""


class ScanUnavailable(ScanError):
    """No clear verdict: the scanner is down, too slow, or answered with an error."""


class ClamdScanner:
    def __init__(self, host, port, timeout=DEFAULT_TIMEOUT, chunk=CHUNK):
        self.host, self.port, self.timeout, self.chunk = host, port, timeout, chunk

    def scan(self, data):
        """Returns None for a clean file. Raises Infected or ScanUnavailable."""
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError('Only bytes can be scanned')
        view = memoryview(bytes(data))
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as conn:
                conn.settimeout(self.timeout)
                conn.sendall(b'zINSTREAM\0')
                for start in range(0, len(view), self.chunk):
                    part = view[start:start + self.chunk]
                    conn.sendall(struct.pack('>I', len(part)) + part)
                conn.sendall(struct.pack('>I', 0))
                reply = self._read_reply(conn)
        except (OSError, ValueError) as exc:  # refused, unreachable, timed out, reset, or an unknown host
            raise ScanUnavailable(type(exc).__name__) from None
        if reply.endswith(' FOUND'):
            raise Infected('infected')
        if reply.endswith(': OK'):
            return None
        raise ScanUnavailable('unclear reply')

    def ping(self):
        """None if clamd answers PONG. Raises ScanUnavailable otherwise. Used for the admin board's status line."""
        wait = min(self.timeout, PING_TIMEOUT)
        try:
            with socket.create_connection((self.host, self.port), timeout=wait) as conn:
                conn.settimeout(wait)
                conn.sendall(b'zPING\0')
                reply = self._read_reply(conn)
        except (OSError, ValueError) as exc:
            raise ScanUnavailable(type(exc).__name__) from None
        if reply != 'PONG':
            raise ScanUnavailable('unclear reply')

    @staticmethod
    def _read_reply(conn):
        buf = b''
        while b'\0' not in buf:
            part = conn.recv(256)
            if not part:
                break
            buf += part
            if len(buf) > _MAX_REPLY:
                raise ScanUnavailable('reply too long')
        return buf.split(b'\0', 1)[0].decode('ascii', 'replace').strip()


def status(scan):
    """'off' (no scanner configured), 'ok' (it answers) or 'down'. Never raises."""
    if scan is None:
        return 'off'
    try:
        scan.ping()
    except Exception:
        return 'down'
    return 'ok'


def from_env(env):
    """A ClamdScanner from KE_CLAMD / KE_CLAMD_TIMEOUT, or None when KE_CLAMD is not set."""
    raw = env.get('KE_CLAMD')
    if raw is None:
        if 'KE_CLAMD_TIMEOUT' in env:
            raise ValueError('KE_CLAMD_TIMEOUT is set but KE_CLAMD is not: say where clamd is, or remove the timeout')
        return None
    found = re.fullmatch(r'([A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?):([1-9][0-9]{0,4})', raw, re.ASCII)
    if not found or int(found.group(3)) > 65535:
        raise ValueError('KE_CLAMD must be host:port, for example clamav:3310')
    timeout = DEFAULT_TIMEOUT
    if 'KE_CLAMD_TIMEOUT' in env:
        value = env['KE_CLAMD_TIMEOUT']
        if not re.fullmatch(r'[1-9][0-9]{0,2}', value, re.ASCII) or int(value) > MAX_TIMEOUT:
            raise ValueError(f'KE_CLAMD_TIMEOUT must be a whole number of seconds from 1 to {MAX_TIMEOUT}')
        timeout = int(value)
    return ClamdScanner(found.group(1), int(found.group(3)), timeout)
