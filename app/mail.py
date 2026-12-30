"""Email through any SMTP server, with the standard library (no new dependency).

A sender object has send(to, subject, body), plain text only. The connection is always encrypted and the server's
certificate is checked. An error carries a fixed message only: never the address, the body, the password or anything
the server said.

Settings (environment, because they are deployment details and secrets):
    KE_SMTP_HOST      the mail server, for example smtp.gmail.com. Unset means email is off.
    KE_EMAIL_FROM     the address the mail is sent from.
    KE_SMTP_USER      optional login, with KE_SMTP_PASSWORD (for Gmail, an app password).
    KE_SMTP_SECURITY  starttls (default) or ssl.
    KE_SMTP_PORT      default 587 for starttls, 465 for ssl.
    KE_ALERT_EMAIL    optional: who gets staff alerts.
Keep the password in your own environment: never in the repository, never in chat.
"""
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage

TIMEOUT = 15
_ADDRESS = re.compile(r'[^@\s<>"\',;]+@[^@\s<>"\',;]+\.[^@\s<>"\',;.]{2,}')
_OWN = ('KE_EMAIL_FROM', 'KE_SMTP_USER', 'KE_SMTP_PASSWORD', 'KE_SMTP_SECURITY', 'KE_SMTP_PORT', 'KE_ALERT_EMAIL')


class MailError(Exception):
    """The email could not be sent. The message is fixed on purpose."""


def is_address(value):
    return type(value) is str and len(value) <= 254 and _ADDRESS.fullmatch(value) is not None


class SmtpSender:
    def __init__(self, host, port, sender, user=None, password=None, security='starttls', factory=None):
        self.host, self.port, self.sender, self.user, self.security = host, port, sender, user, security
        self._password, self._factory = password, factory

    def __repr__(self):
        return f'SmtpSender(host={self.host!r}, port={self.port}, security={self.security!r})'

    def send(self, to, subject, body):
        if not is_address(to):
            raise ValueError('The email address is not valid.')
        message = EmailMessage()
        message['From'], message['To'], message['Subject'] = self.sender, to, subject  # refuses line breaks
        message.set_content(body)
        reason = None
        try:
            context = ssl.create_default_context()
            if self.security == 'ssl':
                connect = self._factory or smtplib.SMTP_SSL
                server = connect(self.host, self.port, timeout=TIMEOUT, context=context)
            else:
                server = (self._factory or smtplib.SMTP)(self.host, self.port, timeout=TIMEOUT)
            with server:
                if self.security != 'ssl':
                    server.starttls(context=context)  # raises if the server cannot: nothing is sent in the clear
                if self.user:
                    server.login(self.user, self._password)
                server.send_message(message)
        except Exception as exc:  # noqa: BLE001  the details can hold the address or the login, so only the kind
            reason = type(exc).__name__
        if reason is not None:
            logging.getLogger('kigali_eats').warning('email not sent: %s', reason)
            raise MailError('The email could not be sent.')


def alert_address(env):
    value = env.get('KE_ALERT_EMAIL')
    if value is not None and not is_address(value):
        raise ValueError('KE_ALERT_EMAIL is not an email address')
    return value


def from_env(env):
    """An SmtpSender from the KE_SMTP_* settings, or None when none are set."""
    host = env.get('KE_SMTP_HOST')
    if host is None:
        for name in _OWN:
            if name in env:
                raise ValueError(f'{name} is set but KE_SMTP_HOST is not: set it, or remove {name}')
        return None
    if not re.fullmatch(r'[A-Za-z0-9.-]{1,253}', host, re.ASCII):
        raise ValueError('KE_SMTP_HOST must be a host name')
    if not is_address(env.get('KE_EMAIL_FROM')):
        raise ValueError('KE_EMAIL_FROM must be the email address the mail is sent from')
    security = env.get('KE_SMTP_SECURITY', 'starttls').strip().lower()
    if security not in ('starttls', 'ssl'):
        raise ValueError('KE_SMTP_SECURITY must be starttls or ssl')
    port = env.get('KE_SMTP_PORT', '465' if security == 'ssl' else '587')
    if not re.fullmatch(r'[1-9][0-9]{0,4}', port, re.ASCII) or int(port) > 65535:
        raise ValueError('KE_SMTP_PORT must be a port number')
    user, password = env.get('KE_SMTP_USER'), env.get('KE_SMTP_PASSWORD')
    if (user is None) != (password is None):
        raise ValueError('Set KE_SMTP_USER and KE_SMTP_PASSWORD together, or neither')
    alert_address(env)
    return SmtpSender(host, int(port), env['KE_EMAIL_FROM'], user, password, security)
