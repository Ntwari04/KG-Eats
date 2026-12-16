"""Sign-in codes by SMS through Africa's Talking.

A sender object has send(phone, code) (see app/auth.py). This one posts the code to Africa's Talking over HTTPS
with the standard library, so there is no new dependency. The address is fixed in this file, never taken from the
environment, so the settings cannot point the app at another host.

Rules:
- Only a clear "sent" or "queued" answer (status 100, 101 or 102) for every recipient counts as sent. Anything else,
  and any network trouble, raises SmsError. The code is stored in the same transaction as the send, so a failed send
  keeps no code and uses up none of the hourly requests.
- The server log gets one line saying why a send failed ("sms not sent: http-401", "provider-status-403", "network"),
  made only of fixed words and numbers, so a failure can be traced without leaking anything.
- An error carries a fixed message only. It never holds the code, the number, the API key or anything the provider or
  the network said, and it is raised outside the except block so no chained error carries them either.
- The API key goes in a header, never in the address or the body, and is not shown when the sender is printed.

Settings (environment, because they are deployment details and secrets, not business numbers):
    KE_SMS_PROVIDER   africastalking. Unset means the simulated sender: codes are NOT delivered to phones.
    KE_AT_USERNAME    your Africa's Talking username (the sandbox uses "sandbox").
    KE_AT_API_KEY     the API key. Keep it in your own environment: never in the repository, never in chat.
    KE_AT_SENDER_ID   optional alphanumeric sender name, up to 11 characters, if one is approved for your account.
    KE_AT_SANDBOX     on to use Africa's Talking's sandbox (no real SMS is sent). Off by default.
    KE_AT_TIMEOUT     seconds to wait for the provider, 1 to 120 (default 10).
The phone number and the code are sent to Africa's Talking: that is how SMS works, and it is why the provider is
named in the privacy notice before real customers use the app.
"""
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_TIMEOUT = 10
MAX_TIMEOUT = 120
URL = 'https://api.africastalking.com/version1/messaging'
SANDBOX_URL = 'https://api.sandbox.africastalking.com/version1/messaging'
SENT = (100, 101, 102)  # Africa's Talking: processed, sent, queued
_MAX_REPLY = 64 * 1024
_FAILED = 'The code could not be sent.'


class SmsError(Exception):
    """The code could not be sent. The message is fixed on purpose.

    `reason` is for the operator's log only: a fixed word or a number, such as http-401 or provider-status-403.
    It never holds the code, the number, the key or anything the provider or the network said."""

    def __init__(self, message=_FAILED, reason=None):
        super().__init__(message)
        self.reason = reason


class AfricasTalkingSender:
    def __init__(self, username, api_key, sender_id=None, sandbox=False, timeout=DEFAULT_TIMEOUT, opener=None):
        self.username, self._api_key, self.sender_id = username, api_key, sender_id
        self.sandbox, self.timeout = sandbox, timeout
        self._opener = opener or urllib.request.urlopen

    def __repr__(self):
        return f'AfricasTalkingSender(username={self.username!r}, sandbox={self.sandbox})'

    def send(self, phone, code):
        if type(phone) is not str or not re.fullmatch(r'\+[0-9]{8,15}', phone, re.ASCII):
            raise ValueError('The phone number is not valid.')
        if type(code) is not str or not re.fullmatch(r'[0-9]{4,10}', code, re.ASCII):
            raise ValueError('The code is not valid.')
        fields = {'username': self.username, 'to': phone,
                  'message': f'Kigali Eats: your sign-in code is {code}. Do not share it with anyone.'}
        if self.sender_id:
            fields['from'] = self.sender_id
        request = urllib.request.Request(
            SANDBOX_URL if self.sandbox else URL, data=urllib.parse.urlencode(fields).encode(), method='POST',
            headers={'apiKey': self._api_key, 'Accept': 'application/json',
                     'Content-Type': 'application/x-www-form-urlencoded'})
        reason = 'network'
        try:
            with self._opener(request, timeout=self.timeout) as reply:
                status = getattr(reply, 'status', 201)
                if status in (200, 201):
                    reason = _verdict(json.loads(reply.read(_MAX_REPLY).decode('utf-8')))
                else:
                    reason = _http(status)
        except urllib.error.HTTPError as err:
            reason = _http(err.code)
        except ValueError:  # the reply was not valid JSON text
            reason = 'unreadable-reply'
        except Exception:  # noqa: BLE001  any other failure is "not sent"; the details are deliberately dropped
            reason = 'network'
        if reason is not None:
            logging.getLogger('kigali_eats').warning('sms not sent: %s', reason)  # a fixed word or a number only
            raise SmsError(reason=reason)  # outside the except block: no chained error holds the number, code or key


def _http(status):
    return f'http-{status}' if type(status) is int and 100 <= status <= 599 else 'unexpected-reply'


def _verdict(data):
    """None when every recipient was sent or queued, else a short reason made of fixed words and a number."""
    message = data.get('SMSMessageData') if isinstance(data, dict) else None
    recipients = message.get('Recipients') if isinstance(message, dict) else None
    if not isinstance(recipients, list):
        return 'unexpected-reply'
    if not recipients:
        return 'no-recipients'
    for r in recipients:
        code = r.get('statusCode') if isinstance(r, dict) else None
        if type(code) is not int or not 0 <= code <= 9999:
            return 'unexpected-reply'
        if code not in SENT:
            return f'provider-status-{code}'
    return None


_OWN = ('KE_AT_USERNAME', 'KE_AT_API_KEY', 'KE_AT_SENDER_ID', 'KE_AT_SANDBOX', 'KE_AT_TIMEOUT')


def from_env(env):
    """An AfricasTalkingSender from the KE_SMS_PROVIDER and KE_AT_* settings, or None when none are set."""
    provider = env.get('KE_SMS_PROVIDER')
    if provider is None:
        for name in _OWN:
            if name in env:
                raise ValueError(f'{name} is set but KE_SMS_PROVIDER is not: set KE_SMS_PROVIDER=africastalking, '
                                 'or remove it')
        return None
    if provider != 'africastalking':
        raise ValueError('KE_SMS_PROVIDER must be africastalking (or unset, for the simulated sender)')
    for name in ('KE_AT_USERNAME', 'KE_AT_API_KEY'):
        if name not in env:
            raise ValueError(f'KE_SMS_PROVIDER is africastalking, so {name} must be set')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', env['KE_AT_USERNAME'], re.ASCII):
        raise ValueError('KE_AT_USERNAME is not a valid Africa\'s Talking username')
    if not re.fullmatch(r'[\x21-\x7e]{1,200}', env['KE_AT_API_KEY'], re.ASCII):
        raise ValueError('KE_AT_API_KEY must be one word of printable characters, without spaces')
    sender_id = env.get('KE_AT_SENDER_ID')
    if sender_id is not None and not re.fullmatch(r'[A-Za-z0-9]{1,11}', sender_id, re.ASCII):
        raise ValueError('KE_AT_SENDER_ID must be 1 to 11 letters or digits')
    sandbox = env.get('KE_AT_SANDBOX', 'off').strip().lower()
    if sandbox not in ('1', 'on', 'true', 'yes', '0', 'off', 'false', 'no'):
        raise ValueError('KE_AT_SANDBOX must be on or off')
    timeout = DEFAULT_TIMEOUT
    if 'KE_AT_TIMEOUT' in env:
        if not re.fullmatch(r'[1-9][0-9]{0,2}', env['KE_AT_TIMEOUT'], re.ASCII) \
                or int(env['KE_AT_TIMEOUT']) > MAX_TIMEOUT:
            raise ValueError(f'KE_AT_TIMEOUT must be a whole number of seconds from 1 to {MAX_TIMEOUT}')
        timeout = int(env['KE_AT_TIMEOUT'])
    return AfricasTalkingSender(env['KE_AT_USERNAME'], env['KE_AT_API_KEY'], sender_id,
                                sandbox in ('1', 'on', 'true', 'yes'), timeout)
