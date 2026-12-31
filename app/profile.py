"""A customer's own details: name, email, date of birth, gender and phone number.

Every field except the phone number is optional. `clean_details` judges a form and returns the cleaned values and
one message per bad field; none of the messages repeat what was typed. Saving a profile never changes the phone
number: that is a separate step that first proves the person holds the new number (see change_phone).
"""
import re
import unicodedata
from datetime import date

from sqlalchemy.exc import IntegrityError

from app import audit
from app.auth import normalize_phone, text

GENDERS = {'female': 'Female', 'male': 'Male', 'other': 'Other', 'prefer_not_to_say': 'Prefer not to say'}
MIN_AGE, MAX_AGE = 13, 120
NAME_MAX, EMAIL_MAX = 60, 120
_EMAIL = re.compile(r'''^[^@\s<>"']+@[^@\s<>"']+\.[^@\s<>"'.]{2,}$''')
_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')

MESSAGES = {
    'full_name': f'Use 2 to {NAME_MAX} letters. Spaces, hyphens, apostrophes and full stops are fine.',
    'email': 'Enter an email address like name@example.com.',
    'date_of_birth': f'Enter a real date of birth. You must be at least {MIN_AGE}.',
    'gender': 'Choose one of the answers.',
    'phone': 'Enter a Rwandan mobile number, for example 0788 123 456.',
}


class PhoneTaken(Exception):
    """Another account already uses that number."""


def _text(raw):
    """The trimmed text of a form field, '' when it is missing, or None when it is not text at all."""
    if raw is None:
        return ''
    return raw.strip() if isinstance(raw, str) else None


def _name(raw):
    value = _text(raw)
    if value is None or any(unicodedata.category(ch).startswith('C') for ch in value):
        return None, False
    value = ' '.join(value.split())
    if not value:
        return None, True
    letters = sum(ch.isalpha() for ch in value)
    if len(value) > NAME_MAX or letters < 2 or not all(ch.isalpha() or ch in " '-." for ch in value):
        return None, False
    return value, True


def _email(raw):
    value = _text(raw)
    if value is None:
        return None, False
    if not value:
        return None, True
    if len(value) > EMAIL_MAX or not _EMAIL.match(value):
        return None, False
    if any(unicodedata.category(ch).startswith('C') for ch in value):  # control or invisible formatting characters (spaces are refused by the pattern)
        return None, False
    if any(not label for label in value.rsplit('@', 1)[1].split('.')):  # a@b..com, a@.b.com, a@b.com.
        return None, False
    return value.lower(), True


def _birth_date(raw, today):
    value = _text(raw)
    if value is None:
        return None, False
    if not value:
        return None, True
    if not _DATE.match(value):
        return None, False
    try:
        born = date.fromisoformat(value)
    except ValueError:
        return None, False
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    if born > today or not MIN_AGE <= age <= MAX_AGE:
        return None, False
    return born, True


def _gender(raw):
    value = _text(raw)
    if value is None:
        return None, False
    if not value:
        return None, True
    return (value, True) if value in GENDERS else (None, False)


def _phone(raw):
    value = _text(raw)
    if not value:
        return None, False
    try:
        return normalize_phone(value), True
    except ValueError:
        return None, False


def clean_details(raw, today):
    """({field: cleaned value}, {field: message}) for a submitted form. `today` is a date, from the app's clock."""
    values, errors = {}, {}
    for field, (value, ok) in (('full_name', _name(raw.get('full_name'))), ('email', _email(raw.get('email'))),
                               ('date_of_birth', _birth_date(raw.get('date_of_birth'), today)),
                               ('gender', _gender(raw.get('gender'))), ('phone', _phone(raw.get('phone')))):
        values[field] = value
        if not ok:
            errors[field] = MESSAGES[field]
    return values, errors


def date_text(born):
    """date(1995, 3, 14) -> '14 Mar 1995'."""
    return f'{born.day} {born:%b} {born.year}'


def load(conn, user_id):
    row = conn.execute(text('SELECT full_name, email, email_verified_at, date_of_birth, gender, phone, whatsapp_phone, language '
                            'FROM users WHERE id = :i'), {'i': user_id}).mappings().first()
    return dict(row) if row else None


def save(conn, user_id, values, now):
    """Store the name, email, date of birth and gender (never the phone number) and leave a trail entry."""
    phone = conn.execute(text('UPDATE users SET full_name = :n, email = :e, date_of_birth = :d, gender = :g, '
                              'email_verified_at = CASE WHEN lower(email) = lower(:e) THEN email_verified_at END '
                              'WHERE id = :i RETURNING phone'),
                         {'n': values['full_name'], 'e': values['email'], 'd': values['date_of_birth'],
                          'g': values['gender'], 'i': user_id}).scalar()
    if phone is not None:
        audit.record_auth_event(conn, 'profile_updated', phone, user_id, now)


def change_phone(conn, user_id, new_phone, now):
    """Move the account to a number the person has just proven they hold. Every session ends (the generation goes
    up); the caller issues a fresh one for this browser. Returns the new generation. Raises PhoneTaken."""
    try:
        with conn.begin_nested():
            generation = conn.execute(text('UPDATE users SET phone = :p, session_generation = session_generation + 1 '
                                           'WHERE id = :i RETURNING session_generation'),
                                      {'p': new_phone, 'i': user_id}).scalar()
    except IntegrityError as exc:
        raise PhoneTaken(new_phone) from exc
    conn.execute(text('DELETE FROM push_subscriptions WHERE user_id = :u'), {'u': user_id})  # every other session ended
    conn.execute(text('DELETE FROM device_tokens WHERE user_id = :u'), {'u': user_id})
    audit.record_auth_event(conn, 'phone_changed', new_phone, user_id, now)
    return generation
