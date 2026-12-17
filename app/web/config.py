"""Choices the screens offer, from config/web.json (or $KE_WEB_CONFIG).

areas: named spots a customer can pick when they cannot share their location.
tip_presets_rwf: the tip buttons at checkout (include 0 for no tip).
utc_offset_minutes: how far local time is from UTC, for "today" on the courier earnings screen
(Rwanda is UTC+2 all year, so 120).
support_whatsapp: the company's WhatsApp support number ("" until the company gives one); About us links to it, and
the privacy notice shows it as a way to reach the company.
company_name: who runs the service, as the privacy notice names it.
contact_email: where people write to ask for their data to be corrected or deleted ("" until there is one).
The area coordinates shipped here are rough placeholders for the team to confirm.
"""
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.auth import normalize_phone
from app.delivery import check_point

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / 'config' / 'web.json'
ENV_CONFIG_PATH = 'KE_WEB_CONFIG'


@dataclass(frozen=True)
class Area:
    name: str
    lat: float
    lng: float


@dataclass(frozen=True)
class WebConfig:
    areas: tuple
    tip_presets_rwf: tuple
    utc_offset_minutes: int
    support_whatsapp: str = ''
    company_name: str = 'Kigali Eats'
    contact_email: str = ''


def _area(data):
    if not isinstance(data, dict) or set(data) != {'name', 'lat', 'lng'}:
        raise ValueError('Each area needs exactly name, lat and lng')
    name = data['name']
    if not isinstance(name, str) or not name.strip():
        raise ValueError('Area name must be text')
    lat, lng = check_point(data['lat'], data['lng'])
    return Area(name.strip(), lat, lng)


def load_web_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    keys = {'areas', 'tip_presets_rwf', 'utc_offset_minutes', 'support_whatsapp', 'company_name', 'contact_email'}
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError(f'{path}: keys must be exactly {sorted(keys)}')
    if not isinstance(data['areas'], list) or not data['areas']:
        raise ValueError('Give at least one area')
    areas = tuple(_area(a) for a in data['areas'])
    if len({a.name for a in areas}) != len(areas):
        raise ValueError('Area names must be different')
    tips = data['tip_presets_rwf']
    if (not isinstance(tips, list) or not tips or any(type(t) is not int or t < 0 for t in tips)):
        raise ValueError('tip_presets_rwf must be a list of whole numbers, 0 or more')
    offset = data['utc_offset_minutes']
    if type(offset) is not int or not -720 <= offset <= 840:
        raise ValueError('utc_offset_minutes must be a whole number between -720 and 840')
    support = data['support_whatsapp']
    if not isinstance(support, str):
        raise ValueError('support_whatsapp must be text: a Rwandan mobile number, or "" for none')
    support = normalize_phone(support) if support.strip() else ''
    company = data['company_name']
    if not isinstance(company, str) or not company.strip() or len(company.strip()) > 100 or re.search(r'[<>]', company):
        raise ValueError('company_name must be the company name: 1 to 100 characters of text, without < or >')
    email = data['contact_email']
    if not isinstance(email, str):
        raise ValueError('contact_email must be text: an email address, or "" for none')
    email = email.strip().lower()
    if email and (len(email) > 254 or not re.fullmatch(r'[^@\s"<>]+@[^@\s"<>]+\.[^@\s"<>]+', email)):
        raise ValueError('contact_email must look like name@example.com, or be "" for none')
    return WebConfig(areas, tuple(tips), offset, support, company.strip(), email)
