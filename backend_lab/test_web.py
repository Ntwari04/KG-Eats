"""Customer web screens (Phase 4): server-rendered pages under /app.

Boards: design-mockups/C01-C13. The pages show server numbers only; the cart
keeps item ids and quantities, never prices. Pure checks (formatting, config,
CSS design rules, no money arithmetic in templates) always run; page tests need
Postgres, fastapi, httpx, jinja2 and python-multipart.
"""
import json
import re
import sys
import tempfile
import unittest
import warnings
import dataclasses
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import pg_testdb
from test_documents import JPEG, PNG

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import wallet as wallet_service  # noqa: E402
from app.web import format as fmt  # noqa: E402
from app.reviews import ReviewsConfig  # noqa: E402
from app.web.config import WebConfig, load_web_config  # noqa: E402

WEB = ROOT / 'app' / 'web'
STYLE = (WEB / 'static' / 'style.css')
# The brand palette (CLAUDE.md) and the few shades derived from it, all declared once in style.css's :root.
BRAND = {'--indigo': '#5145E5', '--lime': '#C6F36B', '--cloud': '#F8F8FC', '--ink': '#191927', '--white': '#FFFFFF',
         '--success': '#16A36A', '--warning': '#F3A712', '--error': '#E05252', '--muted': '#77778A', '--border': '#E8E8F0'}
SHADES = {'--indigo-strong': '#4338CA', '--indigo-soft': '#EEEDFD', '--indigo-on-dark': '#A59FF5', '--indigo-deep': '#2E2580',
          '--lime-strong': '#B5E655', '--ink-2': '#24243A', '--muted-ink': '#6A6A7E', '--on-dark-muted': '#A9A9BD',
          '--success-ink': '#0E7A4F', '--success-soft': '#E7F6EF', '--warning-ink': '#8A5A00', '--warning-soft': '#FEF4E1',
          '--error-ink': '#C53D3D', '--error-soft': '#FDEDED'}
PALETTE = set(BRAND.values()) | set(SHADES.values())


def contrast(a, b):
    """WCAG contrast ratio of two #RRGGBB colours."""
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)

try:
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        from fastapi.testclient import TestClient
    import jinja2  # noqa: F401
    import multipart  # noqa: F401
    HAVE_WEB = True
except ImportError:
    HAVE_WEB = False
READY = pg_testdb.AVAILABLE and HAVE_WEB
SKIP = 'needs fastapi, httpx, jinja2, python-multipart, sqlalchemy/alembic and KE_TEST_DATABASE_URL'

if READY:
    import sqlalchemy as sa
    from app import discovery, earnings, kyc, menu as menu_service, order_flow, quoting, restaurants as restaurant_service
    from app.api import create_app
    from app.web import routes as web_routes
    from app.auth import AuthConfig, AuthService
    from app.delivery import DeliveryConfig
    from app.payments.provider import SimulatedProvider
    from app.placement import place_order
    from app.pricing import load_pricing_config

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
CITY = (-1.9441, 30.0619)
AIRPORT = (-1.9686, 30.1395)
NEAR = (CITY[0] + 0.009, CITY[1])


# --- pure checks -----------------------------------------------------------------------------
class FormatTests(unittest.TestCase):
    def test_money_is_formatted_not_calculated(self):
        self.assertEqual(fmt.rwf(0), '0 RWF')
        self.assertEqual(fmt.rwf(500), '500 RWF')
        self.assertEqual(fmt.rwf(11_900), '11,900 RWF')
        self.assertEqual(fmt.rwf(1_234_567), '1,234,567 RWF')

    def test_money_must_be_a_whole_number(self):
        for bad in (1.5, '500', None, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                fmt.rwf(bad)

    def test_distance(self):
        self.assertEqual(fmt.km(0), '0.0 km')
        self.assertEqual(fmt.km(500), '0.5 km')
        self.assertEqual(fmt.km(1_250), '1.2 km')
        self.assertEqual(fmt.km(3_000), '3.0 km')
        self.assertEqual(fmt.km(12_999), '12.9 km')
        with self.assertRaises(ValueError):
            fmt.km(-1)


class WebConfigTests(unittest.TestCase):
    GOOD = {'areas': [{'name': 'Kimironko', 'lat': -1.949, 'lng': 30.126}], 'tip_presets_rwf': [0, 500, 1000],
            'utc_offset_minutes': 120, 'support_whatsapp': '', 'company_name': 'Acme Foods Ltd', 'contact_email': ''}

    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'web.json'
            path.write_text(json.dumps(data))
            return load_web_config(path)

    def test_shipped_file_is_valid(self):
        cfg = load_web_config()
        self.assertIsInstance(cfg, WebConfig)
        self.assertGreaterEqual(len(cfg.areas), 3)
        self.assertEqual(cfg.tip_presets_rwf[0], 0)
        self.assertEqual(cfg.utc_offset_minutes, 120)  # Rwanda is UTC+2 all year

    def test_shipped_file_names_the_company_and_its_contact_details(self):
        cfg = load_web_config()
        self.assertEqual(cfg.company_name, 'KATU-LINK-LTD')
        self.assertEqual(cfg.contact_email, 'ntwarienock1@gmail.com')
        self.assertEqual(cfg.support_whatsapp, '+250780865915')  # the same number: contact and WhatsApp support

    def test_company_and_email_are_read_and_tidied(self):
        cfg = self.load({**self.GOOD, 'company_name': '  KATU-LINK-LTD ', 'contact_email': ' Help@Acme.rw '})
        self.assertEqual((cfg.company_name, cfg.contact_email), ('KATU-LINK-LTD', 'help@acme.rw'))
        self.assertEqual(self.load(self.GOOD).contact_email, '')  # blank means none yet

    def test_a_config_built_in_code_has_sensible_defaults(self):
        cfg = WebConfig((), (0,), 120)
        self.assertEqual((cfg.company_name, cfg.contact_email), ('Kigali Eats', ''))

    def test_loader(self):
        cfg = self.load(self.GOOD)
        self.assertEqual((cfg.areas[0].name, cfg.tip_presets_rwf, cfg.utc_offset_minutes),
                         ('Kimironko', (0, 500, 1000), 120))

    def test_rejects_bad_files(self):
        area = self.GOOD['areas'][0]
        cases = {'missing key': {'areas': self.GOOD['areas'], 'tip_presets_rwf': [0]},
                 'unknown key': {**self.GOOD, 'x': 1},
                 'text offset': {**self.GOOD, 'utc_offset_minutes': '120'},
                 'float offset': {**self.GOOD, 'utc_offset_minutes': 120.5},
                 'bool offset': {**self.GOOD, 'utc_offset_minutes': True},
                 'offset too far east': {**self.GOOD, 'utc_offset_minutes': 841},
                 'offset too far west': {**self.GOOD, 'utc_offset_minutes': -721},
                 'no areas': {**self.GOOD, 'areas': []},
                 'bad latitude': {**self.GOOD, 'areas': [{**area, 'lat': 95}]},
                 'bad longitude': {**self.GOOD, 'areas': [{**area, 'lng': 181}]},
                 'blank name': {**self.GOOD, 'areas': [{**area, 'name': ' '}]},
                 'extra area key': {**self.GOOD, 'areas': [{**area, 'zone': 1}]},
                 'duplicate names': {**self.GOOD, 'areas': [area, area]},
                 'negative tip': {**self.GOOD, 'tip_presets_rwf': [0, -5]},
                 'float tip': {**self.GOOD, 'tip_presets_rwf': [0, 5.5]},
                 'bool tip': {**self.GOOD, 'tip_presets_rwf': [True]},
                 'no tips': {**self.GOOD, 'tip_presets_rwf': []},
                 'no company key': {k: v for k, v in self.GOOD.items() if k != 'company_name'},
                 'no email key': {k: v for k, v in self.GOOD.items() if k != 'contact_email'},
                 'blank company': {**self.GOOD, 'company_name': '  '},
                 'number company': {**self.GOOD, 'company_name': 5},
                 'long company': {**self.GOOD, 'company_name': 'x' * 101},
                 'markup company': {**self.GOOD, 'company_name': 'A<b>'},
                 'number email': {**self.GOOD, 'contact_email': 5},
                 'null email': {**self.GOOD, 'contact_email': None},
                 'no at sign': {**self.GOOD, 'contact_email': 'help.acme.rw'},
                 'no dot': {**self.GOOD, 'contact_email': 'help@acme'},
                 'two at signs': {**self.GOOD, 'contact_email': 'a@b@acme.rw'},
                 'space in email': {**self.GOOD, 'contact_email': 'he lp@acme.rw'},
                 'quote in email': {**self.GOOD, 'contact_email': 'he"lp@acme.rw'},
                 'long email': {**self.GOOD, 'contact_email': 'a' * 250 + '@acme.rw'}}
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.load(data)


class DesignRuleTests(unittest.TestCase):
    """The indigo and lime design system (CLAUDE.md, docs/design-system.md): tokens, contrast, 44 px targets,
    hover/focus/disabled states, the floating bottom bars and the dashboard sidebar."""

    def setUp(self):
        self.css = STYLE.read_text(encoding='utf-8')

    # --- helpers ------------------------------------------------------------------------------------------------
    def stripped(self):
        return re.sub(r'/\*.*?\*/', '', self.css, flags=re.S)

    def rules(self):
        return re.findall(r'([^{}]+)\{([^{}]*)\}', self.stripped())

    def rule(self, selector):
        for sel, body in self.rules():
            if selector in [x.strip() for x in sel.split(',')]:
                return body
        self.fail(f'no rule for {selector}')

    def tokens(self):
        root = re.search(r':root\s*\{([^}]*)\}', self.stripped()).group(1)
        return {name: value.strip() for name, value in re.findall(r'(--[\w-]+):\s*([^;]+);', root)}

    def colour(self, name):
        return self.tokens()[name].upper()

    def media_blocks(self, wanted):
        """The inside of every @media block whose condition contains `wanted`, braces matched properly."""
        css, found, i = self.stripped(), [], 0
        while True:
            i = css.find('@media', i)
            if i < 0:
                return found
            open_at = css.index('{', i)
            depth, j = 1, open_at + 1
            while depth:
                depth += {'{': 1, '}': -1}.get(css[j], 0)
                j += 1
            if wanted in css[i:open_at]:
                found.append(css[open_at + 1:j - 1])
            i = j

    def outside_media(self, wanted):
        css = self.stripped()
        for block in self.media_blocks(wanted):
            css = css.replace(block, '')
        return css

    # --- palette ------------------------------------------------------------------------------------------------
    def test_the_brand_palette_is_declared_once_as_tokens(self):
        tokens = self.tokens()
        for name, value in BRAND.items():
            self.assertEqual(tokens.get(name, '').upper(), value, name)
        self.assertRegex(tokens['--font'], r"^'Plus Jakarta Sans'")

    def test_hex_colours_live_only_in_the_tokens(self):
        root = re.search(r':root\s*\{[^}]*\}', self.stripped()).group(0)
        outside = re.sub(r'url\("data:[^"]*"\)', '', self.stripped().replace(root, ''))  # drawings may name their own colours
        self.assertEqual(re.findall(r'#[0-9A-Fa-f]{3,8}\b', outside), [], 'components use var(--token), never raw hex')
        used = {c.upper() for c in re.findall(r'#[0-9A-Fa-f]{3,8}\b', root)}
        self.assertEqual(used - PALETTE, set(), 'colour outside the design system')

    def test_the_old_orange_design_is_gone_everywhere(self):
        for path in sorted(STYLE.parent.parent.rglob('*')):
            if path.suffix in ('.html', '.css', '.js'):
                text = path.read_text(encoding='utf-8')
                for old in ('F4511E', '171717', '9A3B1F', '0A4D2E', 'Bricolage'):
                    self.assertNotIn(old.upper(), text.upper(), f'{path.name}: {old}')

    def test_templates_only_draw_with_palette_colours(self):
        for path in (WEB / 'templates').glob('*.html'):
            used = {c.upper() for c in re.findall(r'#[0-9A-Fa-f]{6}\b', path.read_text(encoding='utf-8'))}
            self.assertEqual(used - PALETTE, set(), path.name)

    def test_every_text_pairing_meets_wcag_aa(self):
        c = self.colour
        pairs = {  # (text, background): what each pairing is used for
            ('--white', '--indigo'): 'primary buttons, the active sidebar item',
            ('--indigo', '--white'): 'links, prices, the current tab',
            ('--indigo', '--cloud'): 'links on the page background',
            ('--indigo', '--indigo-soft'): 'the chosen chip, status pills',
            ('--ink', '--lime'): 'lime buttons and the online badge',
            ('--lime', '--ink'): 'figures on dark panels',
            ('--ink', '--white'): 'body text',
            ('--muted-ink', '--white'): 'small secondary text',
            ('--muted-ink', '--cloud'): 'small secondary text on the page',
            ('--on-dark-muted', '--ink'): 'secondary text in the sidebar and dark headers',
            ('--on-dark-muted', '--ink-2'): 'secondary text on raised dark cards',
            ('--indigo-on-dark', '--ink'): 'accents on dark surfaces',
            ('--error-ink', '--white'): 'error messages',
            ('--error-ink', '--error-soft'): 'the cancelled pill',
            ('--success-ink', '--success-soft'): 'the delivered pill',
            ('--warning-ink', '--warning-soft'): 'the new-order pill',
        }
        for (fg, bg), use in pairs.items():
            with self.subTest(use):
                self.assertGreaterEqual(contrast(c(fg), c(bg)), 4.5, f'{fg} on {bg}')

    def test_faint_brand_colours_are_never_small_text(self):
        # muted #77778A is 4.4:1 on white, error 3.8:1, success 3.2:1, warning 2:1, lime 1.2:1: icons, dots and fills only
        for selector, body in self.rules():
            for faint in ('--muted', '--error', '--success', '--warning'):
                if re.search(rf'(?<![-\w])color:\s*var\({faint}\)', body):
                    self.assertRegex(selector, r'placeholder|icon|svg|chevron|dot|star|::before|::after', selector)
            if re.search(r'(?<![-\w])color:\s*var\(--lime\)', body) and not re.search(r'background:\s*var\(--ink', body):
                self.assertRegex(selector, r'on-dark|dark|side|hero|head|balance|stat|earn|icon|svg|dot', selector)  # lime text sits on ink only

    def test_error_colours_only_on_error_rules(self):
        for selector, body in self.rules():
            if re.search(r'var\(--error', body):
                self.assertRegex(selector.lower(), r'error|danger|destructive|cancel|reject|alert', selector)

    # --- type, size, shape --------------------------------------------------------------------------------------
    def test_body_text_is_compact_and_headings_are_not_too_heavy(self):
        self.assertRegex(self.rule('body'), r'font:\s*400 14px/1\.5 var\(--font\)')
        self.assertRegex(self.stripped(), r'h1, h2, h3\s*\{[^}]*font-weight:\s*700')
        self.assertRegex(self.stripped(), r'(?:^|\})\s*h1\s*\{[^}]*font-size:\s*2[2-4]px')  # page titles 22-24
        self.assertRegex(self.stripped(), r'(?:^|\})\s*h3\s*\{[^}]*font-size:\s*1[6-8]px')  # section headings 16-18
        self.assertNotRegex(self.stripped(), r'font-weight:\s*800;|font:\s*800 ')  # 700 at most (the font file covers 400-800)
        self.assertRegex(self.rule('.caption'), r'font-size:\s*1[12]px')  # supporting labels 11-12

    def test_every_button_like_control_is_44px_on_touch_and_compact_only_with_a_mouse(self):
        fine = ' '.join(self.media_blocks('pointer: fine'))
        self.assertTrue(fine, 'a (pointer: fine) block makes controls compact for a mouse')
        found = {}
        for selector, body in re.findall(r'([^{}]+)\{([^{}]*)\}', self.outside_media('pointer: fine')):
            m = re.search(r'min-height:\s*(\d+)px', body)
            for s in (x.strip() for x in selector.split(',')):
                if m:
                    found[s] = max(found.get(s, 0), int(m.group(1)))
        for needed in ('button', '.btn', '.chip', 'input', 'select', '.nav a', '.link', '.side-link', '.seg a'):
            self.assertGreaterEqual(found.get(needed, 0), 44, f'{needed} must have min-height >= 44px on touch')
        for selector, height in found.items():
            if re.search(r'button|btn|chip|input|select|link|nav|seg', selector):
                self.assertGreaterEqual(height, 44, selector)
        for selector, body in re.findall(r'([^{}]+)\{([^{}]*)\}', fine):
            m = re.search(r'min-height:\s*(\d+)px', body)
            if m:
                self.assertGreaterEqual(int(m.group(1)), 36, selector)  # compact, never cramped
        self.assertRegex(fine, r'\.btn\s*\{\s*min-height:\s*4[0-4]px')  # primary 40-44
        self.assertRegex(fine, r'\.btn-secondary[^{]*\{\s*min-height:\s*(3[89]|4[0-2])px')  # secondary 38-42
        self.assertRegex(fine, r'\.side-link[^{]*\{\s*min-height:\s*(3[89]|4[0-2])px')  # sidebar rows 38-42

    def test_buttons_are_indigo_with_a_12px_radius_and_lime_and_quiet_variants(self):
        btn = self.rule('.btn')
        self.assertRegex(btn, r'background:\s*var\(--indigo\)')
        self.assertRegex(btn, r'color:\s*var\(--white\)')
        self.assertRegex(btn, r'border-radius:\s*var\(--r-md\)')
        self.assertEqual(self.tokens()['--r-md'], '12px')  # buttons 10-12
        self.assertRegex(btn, r'min-height:\s*44px')
        lime = self.rule('.btn-lime')
        self.assertRegex(lime, r'background:\s*var\(--lime\)')
        self.assertRegex(lime, r'color:\s*var\(--ink\)')  # never white on lime
        second = self.rule('.btn-secondary')
        self.assertRegex(second, r'background:\s*var\(--glass-strong\)')
        self.assertRegex(second, r'color:\s*var\(--ink\)')
        self.assertRegex(self.rule('.btn-destructive'), r'color:\s*var\(--error-ink\)')
        for round_one in ('.btn-add', '.btn-step'):
            body = self.rule(round_one)
            self.assertRegex(body, r'border-radius:\s*50%')
            self.assertRegex(body, r'width:\s*44px')
            self.assertRegex(body, r'min-height:\s*44px')  # as tall as wide, or .btn's 48px makes an oval

    def test_cards_are_light_glass_with_one_radius_and_a_soft_shadow(self):
        card = self.rule('.card')
        self.assertRegex(card, r'border-radius:\s*var\(--r-lg\)')
        self.assertEqual(self.tokens()['--r-lg'], '16px')  # cards 14-16
        self.assertRegex(card, r'box-shadow:\s*var\(--shadow-1\)')
        self.assertRegex(card, r'background:\s*var\(--glass\)')
        self.assertRegex(card, r'border:\s*1px solid var\(--glass-border\)')
        self.assertRegex(card, r'padding:\s*1[2-6]px')
        tokens = self.tokens()
        for name in ('--glass', '--glass-strong'):  # white at 78-90 %
            alpha = float(re.search(r'rgba\(255, 255, 255, (\.\d+)\)', tokens[name]).group(1))
            self.assertTrue(.78 <= alpha <= .9, name)
        self.assertRegex(tokens['--glass-blur'], r'blur\(1[2-8]px\)')
        self.assertRegex(tokens['--page'], r'var\(--cloud\)$')  # a faint wash over Soft Cloud
        self.assertRegex(self.rule('.screen'), r'background:\s*var\(--page\)')

    def test_status_pills_pair_a_soft_fill_with_a_readable_ink(self):
        for state, (fill, ink) in {'placed': ('--warning-soft', '--warning-ink'), 'live': ('--indigo-soft', '--indigo'),
                                   'delivered': ('--success-soft', '--success-ink'),
                                   'cancelled': ('--error-soft', '--error-ink')}.items():
            body = self.rule(f'.pill-{state}')
            self.assertRegex(body, rf'background:\s*var\({fill}\)', state)
            self.assertRegex(body, rf'color:\s*var\({ink}\)', state)

    # --- navigation -----------------------------------------------------------------------------------------------
    def test_the_customer_bar_floats_above_the_page_and_respects_the_safe_area(self):
        bar = self.rule('.nav')
        self.assertRegex(bar, r'position:\s*fixed')
        self.assertRegex(bar, r'env\(safe-area-inset-bottom')
        self.assertGreaterEqual(int(re.search(r'border-radius:\s*(\d+)px', bar).group(1)), 20)
        self.assertRegex(bar, r'backdrop-filter:\s*var\(--glass-blur\)')
        self.assertRegex(bar, r'background:\s*var\(--glass-strong\)')
        self.assertRegex(bar, r'box-shadow:\s*var\(--shadow-2\)')
        link = self.rule('.nav a')
        self.assertRegex(link, r'flex-direction:\s*column')
        self.assertEqual(int(re.search(r'min-height:\s*(\d+)px', link).group(1)), 56)  # a thumb's target, not taller
        self.assertRegex(link, r'font-size:\s*1[12]px')  # small labels
        icon = self.rule('.nav-icon')
        self.assertRegex(icon, r'width:\s*20px')
        self.assertRegex(icon, r'height:\s*20px')
        self.assertRegex(self.rule('.nav a[aria-current="page"]'), r'color:\s*var\(--indigo\)')
        self.assertRegex(self.rule('.nav a[aria-current="page"] .nav-pip'), r'background:\s*var\(--indigo-soft\)')
        base = (WEB / 'templates' / 'base.html').read_text(encoding='utf-8')
        self.assertIn('viewport-fit=cover', base)  # or env(safe-area-inset-*) is always 0

    def test_the_cart_is_an_indigo_circle_inside_the_bar_with_a_lime_count(self):
        cart = self.rule('.nav-cart-bubble')
        self.assertRegex(cart, r'border-radius:\s*50%')
        self.assertRegex(cart, r'background:\s*var\(--indigo\)')
        self.assertEqual(int(re.search(r'width:\s*(\d+)px', cart).group(1)), 40)  # no oversized floating button
        self.assertNotRegex(cart, r'margin(-top)?:\s*-\d\d')  # it sits in the bar instead of rising above it
        badge = self.rule('.nav-badge')
        self.assertRegex(badge, r'background:\s*var\(--lime\)')
        self.assertRegex(badge, r'color:\s*var\(--ink\)')

    def test_the_courier_bar_is_the_same_glass_with_a_soft_indigo_pill_on_the_current_tab(self):
        base = (WEB / 'templates' / 'base.html').read_text(encoding='utf-8')
        self.assertIn('<nav class="nav nav-dark" aria-label="Courier">', base)  # the shared glass bar, not a dark one
        on = self.rule('.nav-dark a[aria-current="page"]')
        self.assertRegex(on, r'background:\s*var\(--indigo-soft\)')
        self.assertRegex(on, r'color:\s*var\(--indigo\)')
        online = self.rule('.nav-dark .nav-dot.on')  # the online dot stays easy to spot
        self.assertRegex(online, r'background:\s*var\(--success\)')
        self.assertRegex(online, r'var\(--lime\)')

    def test_the_dashboard_sidebar_is_light_glass_collapses_and_shows_tips_when_collapsed(self):
        side = self.rule('.side')
        self.assertRegex(side, r'background:\s*var\(--glass\)')
        self.assertRegex(side, r'backdrop-filter:\s*var\(--glass-blur\)')
        self.assertRegex(side, r'color:\s*var\(--ink\)')
        on = self.rule('.side-link[aria-current="page"]')
        self.assertRegex(on, r'background:\s*var\(--indigo-soft\)')
        self.assertRegex(on, r'color:\s*var\(--indigo\)')
        self.assertRegex(self.rule('.shell'), r'grid-template-columns:\s*2(2[5-9]|3\d|40)px')  # 225-240 open
        self.assertRegex(self.rule('.shell.is-collapsed'), r'grid-template-columns:\s*(6[6-9]|7[0-2])px')  # 66-72 shut
        self.assertRegex(self.rule('.shell.is-collapsed .side-label'), r'visually|clip|width:\s*1px')
        self.assertIn('.shell.is-collapsed .side-link:focus-visible::after', self.stripped())  # the tip on keyboard focus too
        self.assertRegex(self.rule('.shell'), r'transition:\s*grid-template-columns')  # a smooth open and close
        self.assertRegex(self.rule('.side-badge'), r'background:\s*var\(--lime\)')

    # --- states and motion ------------------------------------------------------------------------------------------
    def test_interaction_states_exist(self):
        for state in (':hover', ':focus-visible', ':disabled', ':active', 'prefers-reduced-motion'):
            self.assertIn(state, self.css, state)
        self.assertRegex(self.rule('button:focus-visible'), r'outline:\s*3px solid var\(--indigo\)')
        self.assertRegex(self.rule('.on-dark :focus-visible'), r'outline-color:\s*var\(--lime\)')  # indigo is 2.8:1 on ink
        self.assertRegex(self.rule('.star:has(input:focus-visible)'), r'outline:\s*3px solid var\(--indigo\)')
        self.assertRegex(self.css, r'disabled[^}]*opacity:\s*\.45')

    def test_hover_effects_only_apply_where_a_pointer_can_hover(self):
        self.assertTrue(self.media_blocks('hover: hover'))
        self.assertNotIn(':hover', self.outside_media('hover: hover'))

    def test_disabled_buttons_do_not_react_to_hover_or_press(self):
        for selector, _ in self.rules():
            for part in (x.strip() for x in selector.split(',')):
                if re.search(r':hover|:active', part) and re.search(r'button|\.btn', part):
                    self.assertIn(':not(:disabled)', part, part)

    def test_links_get_an_underline_on_hover_and_a_press_state(self):
        self.assertRegex(self.rule('.link:hover'), r'text-decoration:\s*underline')
        self.assertIn(':active', ' '.join(sel for sel, _ in self.rules() if '.link' in sel))

    def test_table_rows_highlight_under_the_pointer(self):
        self.assertRegex(self.rule('.table tbody tr:hover'), r'background:\s*var\(--cloud\)')

    def test_link_cards_lift_on_hover_and_sink_when_pressed(self):
        self.assertRegex(self.rule('.card[href]:hover'), r'box-shadow')
        lifts = ' '.join(self.media_blocks('prefers-reduced-motion: no-preference'))
        self.assertRegex(lifts, r'\.card\[href\]:hover[^{]*\{[^}]*translateY\(-2px\)')
        self.assertRegex(lifts, r'\.card\[href\]:active[^{]*\{[^}]*scale\(')

    def test_nothing_moves_for_people_who_ask_for_less_motion(self):
        outside = self.outside_media('prefers-reduced-motion: no-preference')
        for selector, body in re.findall(r'([^{}]+)\{([^{}]*)\}', outside):
            if re.search(r':hover|:active|aria-current', selector):
                self.assertNotIn('transform', body, selector)
            self.assertNotRegex(body, r'(?<![-\w])animation:', selector)  # keyframes run only when motion is welcome
        self.assertRegex(self.css, r'prefers-reduced-motion:\s*reduce[^}]*transition:\s*none')

    def test_transitions_only_animate_cheap_properties(self):
        for body in re.findall(r'transition:([^;}]*)', self.stripped()):
            for prop in re.findall(r'(?:^|,)\s*([a-z-]+)', body):
                self.assertNotIn(prop, ('width', 'height', 'top', 'left', 'margin', 'padding', 'all'), body)

    def test_the_skeleton_shimmer_has_a_still_fallback(self):
        self.assertRegex(self.rule('.skeleton'), r'background:\s*var\(--border\)')
        moving = ' '.join(self.media_blocks('prefers-reduced-motion: no-preference'))
        self.assertRegex(moving, r'\.skeleton\s*\{[^}]*animation:')

    # --- pressed-button feedback ------------------------------------------------------------------------------------
    def base_script(self):
        base = (WEB / 'templates' / 'base.html').read_text(encoding='utf-8')
        self.assertEqual(base.count('<script src="/app/static/app.js"></script>'), 1,
                         'base.html loads one small script for every page (a file: inline scripts are not allowed)')
        return (WEB / 'static' / 'app.js').read_text(encoding='utf-8')

    def test_a_submitted_form_marks_the_pressed_button_busy_and_blocks_a_second_tap(self):
        js = self.base_script()
        self.assertIn("addEventListener('submit'", js)
        self.assertIn('e.submitter', js)  # the button that was pressed, not just any button
        self.assertIn('defaultPrevented', js)  # a form that something else stops is left alone
        self.assertRegex(js, r"setAttribute\('aria-busy', 'true'\)")
        # disabling inside the submit event would drop the button's own name and value from what is sent
        self.assertRegex(js, r'setTimeout\(function \(\) \{[^}]*disabled = true')

    def test_the_back_button_does_not_leave_a_button_stuck_busy(self):
        js = self.base_script()
        self.assertIn("addEventListener('pageshow'", js)
        self.assertIn('persisted', js)
        self.assertIn("removeAttribute('aria-busy')", js)

    def test_the_script_is_small_and_touches_no_data(self):
        js = self.base_script()
        self.assertLess(len(js), 1000)
        for word in ('fetch', 'XMLHttpRequest', 'localStorage', 'cookie', 'innerHTML', 'eval', 'RWF'):
            self.assertNotIn(word, js)

    def test_a_busy_button_looks_busy_not_disabled(self):
        body = self.rule('button[aria-busy="true"]')
        self.assertRegex(body, r'cursor:\s*progress')
        self.assertRegex(body, r'opacity:\s*\.7')
        self.assertRegex(self.rule('button[aria-busy="true"]::after'), r"content:\s*'…'")

    def test_the_visually_hidden_helper_still_reaches_screen_readers(self):
        hidden = self.rule('.visually-hidden')
        for needle in ('position: absolute', 'clip', 'width: 1px'):
            self.assertIn(needle, hidden)
        self.assertNotRegex(hidden, r'display:\s*none|visibility:\s*hidden')

    def test_the_tracking_timeline_has_a_connecting_line(self):
        line = self.rule('.step:not(:last-child)::after')
        self.assertRegex(line, r'width:\s*2px')
        self.assertRegex(line, r'position:\s*absolute')
        self.assertRegex(self.rule('.step.done::before'), r'background:\s*var\(--indigo\)')
        self.assertRegex(self.rule('.step.done:not(:last-child)::after'), r'background:\s*var\(--indigo\)')
        self.assertRegex(self.rule('.step.done::before'), r"content:\s*'\\2713'")  # a tick once a step is done

    def test_the_welcome_button_is_a_little_taller_but_not_oversized(self):
        body = self.rule('.btn-pill')
        self.assertIn(int(re.search(r'min-height:\s*(\d+)px', body).group(1)), range(44, 50))

    def test_templates_do_no_money_arithmetic(self):
        for path in (WEB / 'templates').glob('*.html'):
            text = path.read_text(encoding='utf-8')
            for expr in re.findall(r'\{\{(.*?)\}\}', text, flags=re.S):
                if re.search(r'_rwf|total|fee|price|distance', expr):
                    self.assertNotRegex(expr, r'[-+*/%]', f'{path.name}: arithmetic in {{{{{expr.strip()}}}}}')
            self.assertNotRegex(text, r'\{%\s*set\s+[^%]*_rwf[^%]*[-+*/]', path.name)

    def test_templates_have_no_external_scripts_and_only_small_inline_js(self):
        for path in (WEB / 'templates').glob('*.html'):
            text = path.read_text(encoding='utf-8')
            for src in re.findall(r'<script[^>]+src="([^"]*)"', text):  # our own files only, never another site's
                self.assertTrue(src.startswith('/app/static/'), f'{path.name}: {src}')
            for js in re.findall(r'<script>(.*?)</script>', text, flags=re.S):
                self.assertLess(len(js), 1500, path.name)
                self.assertNotIn('RWF', js, path.name)


# --- page tests ------------------------------------------------------------------------------------
class Sender:
    def __init__(self):
        self.sent = []

    def send(self, phone, code):
        self.sent.append((phone, code))

    def last(self, phone):
        return [c for p, c in self.sent if p == phone][-1]


def client(app):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return TestClient(app, follow_redirects=False)


class PageHarness:
    """A migrated database, a running app and signed-in browsers; no tests of its own, so other test files can reuse it."""
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=20)
        cls.cfg = AuthConfig(code_length=6, code_ttl_seconds=300, max_attempts=5, lockout_seconds=900,
                             max_code_requests_per_hour=5, session_ttl_seconds=604_800)
        cls.sender = Sender()
        cls.auth = AuthService(cls.cfg, b's' * 32, cls.sender)
        cls.provider = SimulatedProvider()
        cls.wallet_on = dataclasses.replace(wallet_service.load_wallet_config(), enabled=True)  # the shipped file has it off
        cls.app = create_app(cls.engine, cls.auth, lambda: NOW, provider=cls.provider, simulated_payments=True,
                             wallet_cfg=cls.wallet_on)
        cls.app.state.handover_codes = False  # test_handover.py covers the codes
        cls.pricing = load_pricing_config()
        cls.delivery = DeliveryConfig(3000, 8000, 0, 50_000)
        cls.n = 0
        with cls.engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO users (id, role, phone) VALUES ('admin-1','admin','+250788300001'),"
                "('owner-1','restaurant','+250788300002')"))
            c.execute(sa.text(
                "INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) VALUES "
                "('r1','owner-1','Imizi Kitchen',1500,:a,:b),('r2','owner-1','Far Away Grill',1500,:c,:d)"),
                {'a': CITY[0], 'b': CITY[1], 'c': AIRPORT[0], 'd': AIRPORT[1]})
            c.execute(sa.text(
                "INSERT INTO menu_items (id,restaurant_id,name,price_rwf,available) VALUES "
                "('m1','r1','Isombe',4500,true),('m2','r1','Fish',8000,false),('m3','r1','Brochettes',6500,true),"
                "('m4','r2','Burger',6500,true)"))
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('owner-2','restaurant','+250788300003')"))
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps) "
                              "VALUES ('r9','owner-2','Other Place',1000)"))
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf,available) "
                              "VALUES ('m9','r9','Other Dish',5000,true)"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    # --- helpers ----------------------------------------------------------------------------
    @classmethod
    def phone(cls):
        cls.n += 1
        return f'+2507884{cls.n:05d}'

    def browser(self, located=True, phone=None):
        """A signed-in customer's browser (own cookie jar), optionally with a pin near Imizi Kitchen."""
        b = client(self.app)
        phone = phone or self.phone()
        b.phone = phone
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual(r.status_code, 303, r.text)
        if located:
            r = b.post('/app/location', data={'lat': str(NEAR[0]), 'lng': str(NEAR[1])})
            self.assertEqual(r.status_code, 303, r.text)
        return b

    def known_token(self, phone):
        """A session token for a user already in the database. Sign-in itself is tested elsewhere, and
        the hourly code limit would block fixtures that sign the same owner in over and over."""
        with self.engine.connect() as c:
            uid = c.execute(sa.text('SELECT id FROM users WHERE phone = :p'), {'p': phone}).scalar()
        return self.auth.create_token(uid, NOW) if uid else None

    def api_token(self, phone):
        token = self.known_token(phone)
        if token:
            return token
        api = client(self.app)
        api.post('/auth/request-code', json={'phone': phone})
        return api.post('/auth/verify', json={'phone': phone, 'code': self.sender.last(phone)}).json()['token']

    def api(self, token, method, path, **kw):
        return client(self.app).request(method, path, headers={'Authorization': f'Bearer {token}'}, **kw)

    def add(self, b, item, restaurant='r1'):
        return b.post('/app/cart/add', data={'restaurant_id': restaurant, 'item_id': item})

    def place(self, b, tip='0', landmark='Blue gate near the pharmacy', **extra):
        page = b.get(f'/app/checkout?tip={tip}')
        self.assertEqual(page.status_code, 200, page.text)
        key = re.search(r'name="key" value="([^"]+)"', page.text).group(1)
        data = {'key': key, 'tip': tip, 'landmark': landmark, 'payer_phone': '0788123456', **extra}
        return b.post('/app/checkout', data=data), key

    def placed_order_id(self, b, **kw):
        self.add(b, 'm1')
        r, _ = self.place(b, **kw)
        self.assertEqual(r.status_code, 303, r.text)
        return re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)

    def pay(self, b, oid):
        r = b.post(f'/app/orders/{oid}/demo-approve')
        self.assertEqual(r.status_code, 303, r.text)

    def one(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(sa.text(sql), kw).one()

    def courier_token(self, located=True):
        phone = self.phone()
        token = self.api_token(phone)
        uid = self.api(token, 'GET', '/me').json()['id']
        docs = {}
        for kind in ('id', 'licence', 'selfie'):
            up = self.api(token, 'POST', f'/courier/documents/{kind}', files={'file': (f'{kind}.png', PNG, 'image/png')})
            self.assertEqual(up.status_code, 201, up.text)
            docs[kind] = up.json()['ref']
        r = self.api(token, 'POST', '/courier/kyc', json={
            'full_name': 'Jean Claude', 'vehicle': 'motorbike', 'payout_phone': '0788123456', 'documents': docs})
        self.assertEqual(r.status_code, 201, r.text)
        admin = self.api_token('+250788300001')
        self.assertEqual(self.api(admin, 'POST', f'/admin/couriers/{uid}/approve', json={}).status_code, 200)
        self.assertEqual(self.api(token, 'PATCH', '/courier/online', json={'online': True}).status_code, 200)
        if located:
            self.share_position(token)
        return token

    def share_position(self, token, where=CITY):
        """The courier's phone reports it is at the restaurant, so offers there count as near (as the courier page
        does on its own once online)."""
        r = self.api(token, 'POST', '/courier/position', json={'lat': where[0], 'lng': where[1]})
        self.assertEqual(r.status_code, 200, r.text)


@unittest.skipUnless(READY, SKIP)
class PageTests(PageHarness, unittest.TestCase):
    # --- guards -----------------------------------------------------------------------------
    WEB_PUBLIC = {('GET', '/app/welcome'), ('GET', '/app/sign-in'), ('POST', '/app/sign-in'), ('POST', '/app/verify'),
                  ('GET', '/app/sign-in/email'), ('POST', '/app/sign-in/email'),  # sign-in by email, off without a mail server
                  ('GET', '/app/privacy'), ('GET', '/app/dish-photos/{photo_id}'),  # a photo on a public menu
                  ('POST', '/app/sign-out'), ('POST', '/app/sign-out-everywhere'),
                  ('GET', '/app/sw.js'),  # the service worker file: code only, no data
                  ('GET', '/app/courier/manifest.webmanifest'),  # browsers fetch these two without cookies
                  ('GET', '/app/restaurant/manifest.webmanifest')}

    @staticmethod
    def expected_roles(method, path):
        if path == '/app/restaurant/apply':  # sign-up: a customer applies to add a restaurant
            return {'customer'}
        if path.startswith('/app/push/'):  # phone notifications: everyone with an inbox (not admins)
            return {'customer', 'restaurant', 'courier'}
        if path.startswith('/app/restaurant/'):
            return {'restaurant'}
        if path == '/app/courier/apply':  # sign-up: customers apply; approved couriers read their status
            return {'customer'} if method == 'POST' else {'customer', 'courier'}
        if path.startswith('/app/courier/'):
            return {'courier'}
        if path.startswith('/app/admin/'):
            return {'admin'}
        return {'customer'}

    def test_every_web_route_is_public_on_purpose_or_has_the_right_single_guard(self):
        seen = set()
        for route in self.app.routes:
            if not route.path.startswith('/app') or not hasattr(route, 'methods'):
                continue
            for method in route.methods - {'HEAD', 'OPTIONS'}:
                seen.add((method, route.path))
                guards = [d.call for d in route.dependant.dependencies if hasattr(d.call, 'allowed_roles')]
                if (method, route.path) in self.WEB_PUBLIC:
                    self.assertEqual(guards, [], f'{method} {route.path} is public but has a guard')
                else:
                    self.assertEqual(len(guards), 1, f'{method} {route.path} needs exactly one guard')
                    expected = self.expected_roles(method, route.path)
                    self.assertEqual(set(guards[0].allowed_roles), expected, f'{method} {route.path}')
                if method == 'POST':
                    calls = [d.call.__name__ for d in route.dependant.dependencies]
                    self.assertIn('same_origin', calls, f'POST {route.path} must check the origin')
        self.assertTrue(self.WEB_PUBLIC <= seen)
        self.assertGreaterEqual(len(seen), 45)

    def test_every_page_sends_a_signed_out_visitor_to_sign_in(self):
        anon = client(self.app)
        for path in ('/app/', '/app/location', '/app/restaurants/r1', '/app/cart', '/app/checkout',
                     '/app/orders', '/app/orders/x', '/app/orders/x/pay', '/app/account', '/app/more'):
            with self.subTest(path=path):
                r = anon.get(path)
                self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))
        for path in ('/app/cart/add', '/app/cart/update', '/app/checkout', '/app/orders/x/cancel',
                     '/app/orders/x/demo-approve', '/app/sign-out', '/app/location'):
            with self.subTest(path=path):
                r = anon.post(path, data={})
                self.assertIn(r.status_code, (303, 403))
                if r.status_code == 303:
                    self.assertEqual(r.headers['location'], '/app/sign-in')

    def test_a_tampered_or_garbage_session_cookie_is_signed_out(self):
        b = self.browser()
        token = b.cookies.get('ke_session')
        for bad in ('nonsense', token[:-3] + 'xyz', ''):
            other = client(self.app)
            other.cookies.set('ke_session', bad)
            self.assertEqual(other.get('/app/').headers.get('location'), '/app/sign-in', bad)

    def test_only_customers_get_the_customer_screens(self):
        owner = self.owner_browser()
        r = owner.get('/app/')
        self.assertEqual(r.status_code, 403)
        self.assertIn('customer', r.text.lower())

    def test_posts_from_another_site_are_refused(self):
        b = self.browser()
        r = b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm1'},
                   headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        r = b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm1'},
                   headers={'Origin': 'http://testserver'})
        self.assertEqual(r.status_code, 303)

    # --- C01, C02: sign-in -----------------------------------------------------------------------
    def test_welcome_page_has_phone_field_and_the_other_doors(self):
        r = client(self.app).get('/app/sign-in')
        self.assertEqual(r.status_code, 200)
        for needle in ('Kigali Eats', 'Phone number', 'Continue', 'Deliver with us'):
            self.assertIn(needle, r.text)
        self.assertIn('href="/app/courier/apply"', r.text)  # a real door: the courier application
        self.assertIn('href="/app/restaurant/apply"', r.text)  # and the restaurant application

    # --- the privacy notice (the sign-in page used to promise one that did not exist) ----------------------------
    def test_the_sign_in_page_links_to_the_privacy_notice_and_does_not_promise_terms_that_do_not_exist(self):
        r = client(self.app).get('/app/sign-in')
        self.assertRegex(r.text, r'<a class="link" href="/app/privacy">[^<]*[Pp]rivacy notice[^<]*</a>')
        self.assertNotIn('accept the terms', r.text)

    def test_the_privacy_notice_is_public_and_says_what_is_collected_and_who_receives_it(self):
        r = client(self.app).get('/app/privacy')  # no sign-in needed: people read it before they sign in
        self.assertEqual(r.status_code, 200)
        self.assertRegex(r.text, r'<h1[^>]*>Privacy notice</h1>')
        for needle in ('phone number', 'delivery', "Africa's Talking", 'mobile money', 'ID', 'selfie',
                       'Sign-in records', 'No third-party', 'ke_session', 'ke_cart', 'ke_loc', 'PIN',
                       'ke_stepup', 'ke_lang', 'OpenStreetMap', 'Esri', 'wallet', 'date of birth', 'WhatsApp'):
            self.assertIn(needle, r.text, needle)
        self.assertRegex(r.text, r'(?i)no advertising')  # the app really has no ads or trackers

    def test_the_privacy_notice_is_marked_as_a_draft_that_must_be_checked_before_real_customers(self):
        text = client(self.app).get('/app/privacy').text
        self.assertRegex(text, r'class="notice"[^>]*role="note"')
        self.assertRegex(text, r'(?i)draft')
        self.assertRegex(text, r'(?i)lawyer|legal')

    def privacy_with(self, **over):
        from dataclasses import replace
        cfg = replace(load_web_config(), **over)
        return client(create_app(self.engine, self.auth, lambda: NOW, web_cfg=cfg)).get('/app/privacy').text

    def test_the_privacy_notice_names_the_company_and_how_to_reach_it(self):
        html = client(self.app).get('/app/privacy').text
        text = re.sub(r'<[^>]+>', ' ', html)
        self.assertIn('KATU-LINK-LTD', text)
        self.assertRegex(html, r'<a class="link" href="mailto:ntwarienock1@gmail\.com">ntwarienock1@gmail\.com</a>')
        self.assertIn('+250 780 865 915', text)
        self.assertNotIn('still to be added', text)
        self.assertNotIn('add a contact address', text)

    def test_the_privacy_contact_details_come_from_config_not_the_page(self):
        html = self.privacy_with(company_name='Acme Foods Ltd', contact_email='help@acme.rw', support_whatsapp='+250788123456')
        self.assertIn('Acme Foods Ltd', html)
        self.assertIn('href="mailto:help@acme.rw"', html)
        self.assertIn('+250 788 123 456', html)
        for gone in ('KATU-LINK', 'ntwarienock1', '780 865'):
            self.assertNotIn(gone, html, gone)

    def test_the_privacy_notice_with_an_email_but_no_phone_offers_only_the_email(self):
        html = self.privacy_with(contact_email='help@acme.rw', support_whatsapp='')
        text = re.sub(r'<[^>]+>', ' ', html)
        self.assertIn('href="mailto:help@acme.rw"', html)
        self.assertNotIn('message us on WhatsApp', text)
        self.assertNotIn('+250', text.split('Your choices')[-1])
        self.assertNotIn('still to be added', text)

    def test_the_privacy_notice_without_an_email_still_says_one_is_to_be_added(self):
        html = self.privacy_with(contact_email='', support_whatsapp='')
        text = re.sub(r'<[^>]+>', ' ', html)
        self.assertIn('still to be added', text)
        self.assertIn('add a contact address', text)
        self.assertNotIn('mailto:', html)
        self.assertNotIn('ntwarienock1', html)

    def test_the_privacy_notice_stays_a_draft_until_the_team_says_otherwise(self):
        text = client(self.app).get('/app/privacy').text
        self.assertRegex(text, r'(?i)draft')
        self.assertRegex(text, r'(?i)lawyer')

    def test_the_privacy_notice_shows_the_real_retention_and_session_numbers_from_config(self):
        from app.retention import RetentionConfig
        cfg = RetentionConfig(auth_events_days=91, rejected_photos_days=23, unused_photos_days=4)
        app = create_app(self.engine, self.auth, lambda: NOW, retention_cfg=cfg)
        text = client(app).get('/app/privacy').text
        for days in ('91 days', '23 days', '4 days', '7 days'):  # the last is the sign-in session, 604800 s
            self.assertIn(days, text, days)
        self.assertNotIn('180 days', text)  # nothing is hard-coded in the page

    def test_one_day_reads_as_one_day_and_the_location_cookie_lasts_as_long_as_the_page_says(self):
        from app.retention import RetentionConfig
        app = create_app(self.engine, self.auth, lambda: NOW,
                         retention_cfg=RetentionConfig(auth_events_days=1, rejected_photos_days=2, unused_photos_days=3))
        text = client(app).get('/app/privacy').text
        self.assertIn('Sign-in records: 1 day, then', text)
        self.assertIn('30 days', text)
        pinned = self.browser(located=False).post('/app/location', data={'area': '0'})  # sets the ke_loc cookie
        self.assertIn('ke_loc=', pinned.headers['set-cookie'])
        self.assertIn(f'Max-Age={30 * 86400}', pinned.headers['set-cookie'])

    def test_the_fonts_come_from_the_app_so_no_page_asks_google_for_anything(self):
        web = client(self.app)
        for path in ('/app/sign-in', '/app/welcome', '/app/privacy'):
            text = web.get(path).text
            with self.subTest(path):
                self.assertNotIn('googleapis', text)
                self.assertNotIn('gstatic', text)
                self.assertIn('/app/static/fonts/plus-jakarta-sans-latin.woff2', text)  # preloaded from our own address
        font = web.get('/app/static/fonts/plus-jakarta-sans-latin.woff2')
        self.assertEqual(font.status_code, 200)
        self.assertRegex(font.headers['content-type'], r'font/woff2|application/font-woff2')
        self.assertEqual(font.content[:4], b'wOF2')
        self.assertEqual(web.get('/app/static/fonts/nope.woff2').status_code, 404)

    def test_the_privacy_notice_admits_what_has_no_deletion_period_yet(self):
        text = client(self.app).get('/app/privacy').text
        self.assertRegex(text, r'(?i)no automatic deletion')

    def test_the_privacy_notice_reads_the_same_when_signed_in(self):
        b = self.browser('customer')
        self.assertEqual(b.get('/app/privacy').status_code, 200)

    def test_root_opens_the_welcome_screen(self):
        self.assertEqual(client(self.app).get('/').headers['location'], '/app/welcome')

    # --- the welcome screen (front door) -----------------------------------------------------------
    def test_the_welcome_screen_greets_a_new_visitor_and_leads_to_sign_in(self):
        r = client(self.app).get('/app/welcome')
        self.assertEqual(r.status_code, 200)
        self.assertRegex(r.text, r'(?s)<h1[^>]*>[^<]*kitchens.*?</h1>')
        self.assertRegex(r.text, r'<a class="btn btn-pill btn-lime" href="/app/sign-in">Get Started</a>')
        self.assertIn('Kigali Eats', r.text)
        for fact in ('mobile money', 'every step', 'No cash'):  # each one is something the app really does
            self.assertIn(fact, r.text)
        self.assertIn('Deliver with us', r.text)
        self.assertEqual(r.text.count('Pay with mobile money'), 1)  # said once, not on the art and in the list

    def test_the_welcome_art_is_one_decorative_local_photo_and_no_downloads(self):
        text = client(self.app).get('/app/welcome').text
        self.assertEqual(len(re.findall(r'<svg[^>]*aria-hidden="true"', text)), 1)  # the logo mark
        self.assertEqual(re.findall(r'<img src="([^"]+)" alt="" width="\d+" height="\d+">', text), ['/app/static/food/hero-burger.jpg'])
        self.assertEqual(len(re.findall('<img', text)), 1)  # one photo of our own, sized so nothing jumps
        self.assertEqual(re.findall(r'<script[^>]+src="([^"]+)"', text), ['/app/static/app.js'])  # our own file only

    def test_a_signed_in_person_skips_the_welcome_screen(self):
        b = self.browser()
        r = b.get('/app/welcome')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/'))
        courier = self.courier_browser()
        r = courier.get('/app/welcome')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/courier/offers'))

    def test_a_dead_or_junk_cookie_still_shows_the_welcome_screen(self):
        junk = client(self.app)
        junk.cookies.set('ke_session', 'rubbish')
        self.assertEqual(junk.get('/app/welcome').status_code, 200)
        b = self.browser()
        b.post('/app/sign-out-everywhere')  # ends every session, including a copy of this cookie
        stale = client(self.app)
        stale.cookies.set('ke_session', 'x.y')
        self.assertEqual(stale.get('/app/welcome').status_code, 200)

    def test_code_page_never_shows_the_code_and_a_right_code_signs_in(self):
        phone = self.phone()
        b = client(self.app)
        r = b.post('/app/sign-in', data={'phone': phone})
        self.assertEqual(r.status_code, 200)
        code = self.sender.last(phone)
        self.assertNotIn(code, r.text)
        self.assertIn('Enter the 6-digit code', r.text)
        r = b.post('/app/verify', data={'phone': phone, 'code': code})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/start'))  # a first sign-in is asked about itself once
        cookie = ' '.join(r.headers.get_list('set-cookie')).lower()
        self.assertIn('httponly', cookie)
        self.assertIn('samesite=lax', cookie)
        self.assertEqual(b.get('/app/').headers['location'], '/app/location')  # signed in, needs a pin

    def test_wrong_code_shows_an_error_and_signs_nobody_in(self):
        phone = self.phone()
        b = client(self.app)
        b.post('/app/sign-in', data={'phone': phone})
        right = self.sender.last(phone)
        wrong = '000000' if right != '000000' else '111111'
        r = b.post('/app/verify', data={'phone': phone, 'code': wrong})
        self.assertEqual(r.status_code, 401)
        self.assertIn('Invalid or expired code', r.text)
        self.assertIn('class="error"', r.text)
        self.assertNotIn('ke_session', r.headers.get('set-cookie', ''))

    def test_bad_number_and_too_many_requests_show_messages(self):
        b = client(self.app)
        r = b.post('/app/sign-in', data={'phone': '12345'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Rwandan mobile number', r.text)
        phone = self.phone()
        for _ in range(self.cfg.max_code_requests_per_hour):
            self.assertEqual(b.post('/app/sign-in', data={'phone': phone}).status_code, 200)
        r = b.post('/app/sign-in', data={'phone': phone})
        self.assertEqual(r.status_code, 429)
        self.assertIn('Too many', r.text)

    def test_five_wrong_codes_lock_the_number(self):
        phone = self.phone()
        b = client(self.app)
        b.post('/app/sign-in', data={'phone': phone})
        right = self.sender.last(phone)
        wrong = '000000' if right != '000000' else '111111'
        for _ in range(self.cfg.max_attempts):
            b.post('/app/verify', data={'phone': phone, 'code': wrong})
        r = b.post('/app/verify', data={'phone': phone, 'code': right})
        self.assertEqual(r.status_code, 429)
        self.assertNotIn('ke_session', r.headers.get('set-cookie', ''))

    # --- location ------------------------------------------------------------------------------------
    def test_location_page_offers_areas_and_current_location(self):
        b = self.browser(located=False)
        r = b.get('/app/location')
        self.assertEqual(r.status_code, 200)
        for area in load_web_config().areas:
            self.assertIn(area.name, r.text)
        self.assertIn('Use my current location', r.text)

    def test_choosing_an_area_or_a_pin_sets_the_location(self):
        b = self.browser(located=False)
        r = b.post('/app/location', data={'area': '0'})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/'))
        self.assertEqual(b.get('/app/').status_code, 200)
        self.assertIn(load_web_config().areas[0].name, b.get('/app/').text)

    def test_bad_locations_are_refused(self):
        b = self.browser(located=False)
        for label, data in {'unknown area': {'area': '99'}, 'text area': {'area': 'x'}, 'nothing': {},
                            'bad latitude': {'lat': '95', 'lng': '30'}, 'nan': {'lat': 'nan', 'lng': '30'},
                            'text': {'lat': 'abc', 'lng': '30'}}.items():
            with self.subTest(label):
                r = b.post('/app/location', data=data)
                self.assertEqual(r.status_code, 400)
                self.assertIn('class="error"', r.text)

    # --- C03: home ---------------------------------------------------------------------------------------
    def test_home_lists_reachable_restaurants_with_server_distance_and_fee(self):
        b = self.browser()
        r = b.get('/app/')
        self.assertEqual(r.status_code, 200)
        with self.engine.begin() as c:
            rows = quoting.list_nearby(c, NEAR[0], NEAR[1], self.pricing, self.delivery)
        self.assertEqual([x['id'] for x in rows], ['r1'])
        self.assertIn('Imizi Kitchen', r.text)
        self.assertIn(fmt.rwf(rows[0]['delivery_fee_rwf']), r.text)
        self.assertIn(fmt.km(rows[0]['distance_m']), r.text)
        self.assertIn('/app/restaurants/r1', r.text)
        self.assertNotIn('Far Away Grill', r.text)  # out of range
        for tab in ('Home', 'Orders', 'Cart', 'More'):
            self.assertIn(tab, r.text)

    def _nav_links(self, html, label):
        nav = re.search(rf'<nav class="nav[^"]*" aria-label="{label}">(.*?)</nav>', html, re.S).group(1)
        return re.findall(r'<a href="([^"]+)"([^>]*)>(.*?)</a>', nav, re.S)

    def test_the_customer_bottom_bar_has_an_icon_above_each_label(self):
        links = self._nav_links(self.browser().get('/app/').text, 'Main')
        self.assertEqual([(h, re.sub(r'<[^>]+>', '', t).strip()) for h, _, t in links],
                         [('/app/', 'Home'), ('/app/discover', 'Dishes'), ('/app/cart', 'Cart'), ('/app/orders', 'Orders'),
                          ('/app/more', 'More')])
        for _, _, inner in links:
            self.assertRegex(inner, r'^\s*<span class="nav-(pip|cart-bubble)"><svg class="nav-icon" [^>]*aria-hidden="true"[^>]*>.*</svg></span>\s*<span>[A-Za-z]+</span>\s*$')
            self.assertIn('stroke="currentColor"', inner)  # takes the link's colour, so the active one turns green
            self.assertNotRegex(inner, r'#[0-9A-Fa-f]{3,8}')  # no colour of its own

    def test_the_courier_bottom_bar_has_the_same_icons_and_marks_the_current_tab(self):
        r = self.courier_browser().get('/app/courier/earnings')
        links = self._nav_links(r.text, 'Courier')
        self.assertEqual([re.sub(r'<[^>]+>', '', t).strip() for _, _, t in links], ['Deliveries', 'Earnings', 'Profile'])
        for _, _, inner in links:
            self.assertIn('class="nav-icon"', inner)
            self.assertIn('aria-hidden="true"', inner)
        self.assertEqual([h for h, attrs, _ in links if 'aria-current="page"' in attrs], ['/app/courier/earnings'])

    def test_each_bottom_bar_tab_has_its_own_icon(self):
        links = self._nav_links(self.browser().get('/app/').text, 'Main')
        drawings = [re.search(r'<svg.*?</svg>', inner, re.S).group(0) for _, _, inner in links]
        self.assertEqual(len(set(drawings)), 5)
        courier = self._nav_links(self.courier_browser().get('/app/courier/offers').text, 'Courier')
        drawings = [re.search(r'<svg.*?</svg>', inner, re.S).group(0) for _, _, inner in courier]
        self.assertEqual(len(set(drawings)), 3)

    def test_home_has_the_kit_top_bar_greeting_location_and_search(self):
        b = self.browser()
        t = b.get('/app/').text
        self.assertRegex(t, r'(?s)<header class="app-hero on-dark">.*<h1 class="kit-greet">Good (morning|afternoon|evening)!</h1>.*</header>')
        # the bell opens the inbox; orders stay one tap away in the bottom bar
        self.assertRegex(t, r'<a class="icon-btn" href="/app/notifications" aria-label="Notifications: none unread">')
        self.assertRegex(t, r'(?s)<nav class="nav" aria-label="Main">.*<a href="/app/orders">')
        self.assertRegex(t, r'<a class="kit-avatar" href="/app/more" aria-label="Your profile">')
        # the kit has no "Change" word: the whole address line is the link to the area picker
        self.assertRegex(t, r'(?s)<a class="kit-loc" href="/app/location" aria-label="Delivering to Pinned location\. Change area">\s*<svg.*?</svg>\s*<span><strong>Pinned location</strong></span>.*?</a>')
        self.assertNotIn('>Change<', t)
        self.assertNotIn('Browse dishes instead', t)
        self.assertRegex(t, r'(?s)<form class="kit-search" method="get" action="/app/" role="search">.*<input type="search" name="q"[^>]*placeholder="Search restaurants"[^>]*aria-label="Search restaurants".*<button class="kit-filter" type="submit" aria-label="Search">')

    def test_home_search_filters_by_name_and_says_so_when_nothing_matches(self):
        b = self.browser()
        self.assertIn('Imizi Kitchen', b.get('/app/', params={'q': 'imizi'}).text)
        self.assertNotIn('Kimironko Grill', b.get('/app/', params={'q': 'imizi'}).text)
        r = b.get('/app/', params={'q': 'zzzz'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('No restaurants match', r.text)
        self.assertNotIn('Imizi Kitchen', r.text)
        self.assertIn('value="zzzz"', r.text)  # the box keeps what was typed
        typed = b.get('/app/', params={'q': '<script>'}).text
        self.assertIn('&lt;script&gt;', typed)  # echoed escaped
        self.assertEqual(typed.count('<script'), 1)  # only the page's own pressed-button script
        self.assertIn('<script src="/app/static/app.js"></script>', typed)

    def test_home_filter_pills_sort_the_list(self):
        b = self.browser()
        with self.engine.begin() as c:
            rows = quoting.list_nearby(c, NEAR[0], NEAR[1], self.pricing, self.delivery)
        def order(sort):
            t = b.get('/app/', params={'s': sort}).text
            return [r['id'] for r in sorted(rows, key=lambda r: t.find(f'/app/restaurants/{r["id"]}')) if f'/app/restaurants/{r["id"]}' in t]
        self.assertEqual(order('near'), [r['id'] for r in sorted(rows, key=lambda r: (r['distance_m'], r['id']))])
        self.assertEqual(order('fee'), [r['id'] for r in sorted(rows, key=lambda r: (r['delivery_fee_rwf'], r['distance_m'], r['id']))])
        t = b.get('/app/', params={'s': 'near'}).text
        self.assertRegex(t, r'<a class="kit-pill" href="/app/\?s=all" aria-current="false">All</a>|<a class="kit-pill" href="/app/\?s=all">All</a>')
        self.assertRegex(t, r'<a class="kit-pill" href="/app/\?s=near" aria-current="true">Nearest</a>')
        self.assertRegex(b.get('/app/').text, r'<a class="kit-pill" href="/app/\?s=all" aria-current="true">All</a>')  # the default
        self.assertRegex(b.get('/app/', params={'s': 'junk'}).text, r'<a class="kit-pill" href="/app/\?s=all" aria-current="true">All</a>')
        self.assertIn('s=near&amp;q=imizi', b.get('/app/', params={'s': 'all', 'q': 'imizi'}).text)  # a pill keeps the search

    def test_home_restaurant_cards_are_photo_cards_with_name_distance_and_fee(self):
        b = self.browser()
        t = b.get('/app/').text
        with self.engine.begin() as c:
            row = [r for r in quoting.list_nearby(c, NEAR[0], NEAR[1], self.pricing, self.delivery) if r['id'] == 'r1'][0]
        self.assertRegex(t, r'<a class="kit-card" href="/app/restaurants/r1">')
        self.assertRegex(t, r'<img src="/app/static/food/[a-z-]+\.jpg" alt="" width="\d+" height="\d+" loading="lazy">')  # decorative: not a photo of this restaurant
        card = re.search(r'(?s)<a class="kit-card" href="/app/restaurants/r1">.*?</a>', t).group(0)
        self.assertIn('<span class="kit-name">Imizi Kitchen</span>', card)
        self.assertIn(fmt.km(row['distance_m']), card)
        self.assertIn(f'Delivery {fmt.rwf(row["delivery_fee_rwf"])}', card)
        self.assertNotIn('% OFF', t)  # the backend has no discounts to show
        self.assertNotIn('kit-scrim', t)  # the kit puts the name, distance and fee on a frosted bar, not a dark fade

    def test_the_food_photos_are_served_and_revalidated(self):
        b = self.browser()
        r = b.get('/app/static/food/promo-skewers.jpg')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['content-type'], 'image/jpeg')
        self.assertEqual(r.headers['cache-control'], 'no-cache')
        self.assertLess(len(r.content), 300_000)

    # --- Food Details (the kit's first screen) -----------------------------------------------------------
    DISH = '/app/restaurants/r1/dishes/m1'

    def set_dish(self, **cols):
        with self.engine.begin() as c:
            for table, col, value, where in cols.get('sql', []):
                c.execute(sa.text(f'UPDATE {table} SET {col} = :v WHERE id = :i'), {'v': value, 'i': where})

    def clear_reviews(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM order_reviews'))
            c.execute(sa.text('UPDATE restaurants SET rating_tenths = NULL'))

    def forget_orders(self):
        """Earlier tests leave paid orders behind; cancel them so "Popular Food" starts empty."""
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text("UPDATE orders SET status = 'cancelled'"))

    def delivered_order(self, b):
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text("UPDATE orders SET status = 'delivered' WHERE id = :i"), {'i': oid})
        return oid

    def test_the_dish_page_has_the_kit_layout_and_the_dishs_own_facts(self):
        self.set_dish(sql=[('menu_items', 'description', 'Cassava leaves cooked slowly.', 'm1'),
                           ('menu_items', 'ingredients', 'Cassava leaves, Onion, Tomato, Salt', 'm1'),
                           ('restaurants', 'prep_time_minutes', 35, 'r1')])
        t = self.browser().get(self.DISH).text
        self.assertRegex(t, r'(?s)<section class="food">.*<a class="food-back" href="/app/restaurants/r1" aria-label="Back to Imizi Kitchen">')
        self.assertIn('<h1 class="food-name">Isombe</h1>', t)
        self.assertIn('<p class="food-cat"><a href="/app/restaurants/r1">Imizi Kitchen</a></p>', t)
        self.assertIn(f'<p class="food-price">{fmt.rwf(4500)}</p>', t)
        self.assertIn('Cassava leaves cooked slowly.', t)
        self.assertRegex(t, r'<span class="food-pill"><svg[^>]*>.*?</svg>35 min</span>')
        self.assertRegex(t, r'<h2 class="food-h">Ingredients</h2>')
        chips = re.findall(r'<li class="ing"><span class="ing-art"[^>]*>(?:<img[^>]*>|[^<]*)</span><span class="ing-name">([^<]+)</span></li>', t)
        self.assertEqual(chips, ['Cassava leaves', 'Onion', 'Tomato', 'Salt'])
        self.assertIn('/app/static/food/ing-onion.jpg', t)   # a known ingredient gets its photo
        self.assertIn('/app/static/food/ing-tomato.jpg', t)
        self.assertNotIn('ing-art"><img src="/app/static/food/ing-cassava', t)
        self.assertRegex(t, r'<p class="food-total-label">Total</p>\s*<p class="food-total">' + re.escape(fmt.rwf(4500)) + '</p>')
        self.assertRegex(t, r'<button class="food-add" type="submit">Add to cart</button>')

    def test_a_dish_with_nothing_written_shows_no_empty_sections_and_never_a_made_up_rating(self):
        self.clear_reviews()
        self.set_dish(sql=[('menu_items', 'description', '', 'm3'), ('menu_items', 'ingredients', '', 'm3')])
        t = self.browser().get('/app/restaurants/r1/dishes/m3').text
        self.assertNotIn('Ingredients', t)
        self.assertNotIn('class="food-desc"', t)
        self.assertIn('No reviews yet', t)
        self.assertNotRegex(t, r'\d\.\d \(\d+ review')  # no star number at all

    def show_scores_after_one_rating(self):
        before = self.app.state.reviews
        self.addCleanup(setattr, self.app.state, 'reviews', before)
        self.app.state.reviews = ReviewsConfig(min_ratings_shown=1, comments_shown=before.comments_shown)

    def test_the_rating_pill_shows_the_real_average_and_the_review_count(self):
        self.clear_reviews()
        self.show_scores_after_one_rating()
        b = self.browser()
        oid = self.delivered_order(b)
        b.post(f'/app/orders/{oid}/review', data={'stars': '4'})
        t = self.browser().get(self.DISH).text
        self.assertRegex(t, r'<span class="food-pill"><svg[^>]*>.*?</svg>4\.0 \(1 review\)</span>')

    def test_quantity_links_change_the_total_and_stay_in_range(self):
        b = self.browser()
        t = b.get(self.DISH, params={'qty': '3'}).text
        self.assertRegex(t, r'<span class="food-qty-value" aria-live="polite">3</span>')
        self.assertIn(f'<p class="food-total">{fmt.rwf(4500 * 3)}</p>', t)
        self.assertIn('href="/app/restaurants/r1/dishes/m1?qty=4"', t)
        self.assertIn('href="/app/restaurants/r1/dishes/m1?qty=2"', t)
        self.assertIn('name="quantity" value="3"', t)
        one = b.get(self.DISH, params={'qty': '1'}).text
        self.assertRegex(one, r'<span class="food-step" aria-disabled="true"[^>]*>')  # cannot go below 1
        for junk in ('0', '-4', 'x', '', '999', '2.5'):
            with self.subTest(junk=junk):
                page = b.get(self.DISH, params={'qty': junk}).text
                shown = int(re.search(r'<span class="food-qty-value" aria-live="polite">(\d+)</span>', page).group(1))
                self.assertTrue(1 <= shown <= 20, (junk, shown))
        top = b.get(self.DISH, params={'qty': '20'}).text
        self.assertRegex(top, r'<span class="food-step" aria-disabled="true"[^>]*>\+</span>')  # cannot go above the cap

    def test_add_to_cart_from_the_dish_page_adds_the_chosen_quantity_and_the_cart_prices_it(self):
        b = self.browser()
        r = b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm1', 'quantity': '3'})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers['location'], '/app/restaurants/r1')
        self.assertIn('3 items', b.get('/app/restaurants/r1').text)
        b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm1', 'quantity': '2'})
        self.assertIn('5 items', b.get('/app/restaurants/r1').text)
        self.assertIn(fmt.rwf(4500 * 5), b.get('/app/cart').text)  # the server prices it from the menu

    def test_add_to_cart_quantity_is_validated_and_capped(self):
        for bad in ('0', '-1', 'x', '2.5', ''):
            with self.subTest(bad=bad):
                b = self.browser()
                b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm1', 'quantity': bad})
                self.assertIn('1 item', b.get('/app/restaurants/r1').text)  # junk falls back to one, never an error
        b = self.browser()
        b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm1', 'quantity': '500'})
        self.assertIn('20 items', b.get('/app/restaurants/r1').text)

    def test_a_sold_out_dish_and_a_too_far_restaurant_cannot_be_added_from_the_dish_page(self):
        b = self.browser()
        out = b.get('/app/restaurants/r1/dishes/m2').text  # Fish, sold out
        self.assertRegex(out, r'<button class="food-add" type="submit" disabled>Sold out</button>')
        far = b.get('/app/restaurants/r2/dishes/m4').text  # Far Away Grill is out of range
        self.assertRegex(far, r'<button class="food-add" type="submit" disabled>Too far to deliver</button>')
        self.assertEqual(b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm2', 'quantity': '1'}).status_code, 409)

    def test_an_unknown_dish_or_a_dish_on_another_restaurant_is_a_404(self):
        b = self.browser()
        for path in ('/app/restaurants/r1/dishes/nope', '/app/restaurants/r1/dishes/m4', '/app/restaurants/nope/dishes/m1'):
            with self.subTest(path=path):
                self.assertEqual(b.get(path).status_code, 404)

    def test_menu_cards_link_to_the_dish_page(self):
        t = self.browser().get('/app/restaurants/r1').text
        self.assertIn('<a class="dish-link" href="/app/restaurants/r1/dishes/m1">', t)

    def test_the_dish_page_is_full_screen_without_the_bottom_bar(self):
        t = self.browser().get(self.DISH).text
        self.assertNotIn('<nav class="nav"', t)  # the kit's screen has none, and it would cover the Add to cart button

    def test_food_details_shapes_sizes_and_colours(self):
        css = STYLE.read_text(encoding='utf-8')
        rules = DesignRuleTests.rules
        d = DesignRuleTests()
        d.css = css
        self.assertRegex(d.rule('.food-add'), r'border-radius:\s*var\(--r-md\)')
        self.assertRegex(d.rule('.food-add'), r'background:\s*var\(--lime\)')  # the lime action on the dark photo
        self.assertRegex(d.rule('.food-add'), r'color:\s*var\(--ink\)')
        self.assertGreaterEqual(int(re.search(r'min-height:\s*(\d+)px', d.rule('.food-add')).group(1)), 48)
        self.assertRegex(d.rule('.food-total'), r'color:\s*var\(--white\)')  # a big white price on the dark glass
        self.assertRegex(d.rule('.food-photo'), r'object-fit:\s*cover')
        body = d.rule('.food-body')
        self.assertRegex(body, r'backdrop-filter:\s*blur')  # the translucent panel
        self.assertRegex(body, r'background:\s*rgba\(255, 255, 255, \.1\d?\)')  # frosted light glass, as in the kit, not a dark sheet
        self.assertRegex(body, r'border:\s*1px solid rgba\(255, 255, 255')
        self.assertRegex(body, r'border-radius:\s*var\(--r-xl\)')  # rounded on all four corners, floating above the photo's edge
        self.assertNotIn('.food-body::before', d.css)  # no drag handle: the panel cannot be dragged, so none is drawn
        self.assertRegex(d.rule('.food-buy'), r'position:\s*sticky')  # Add to cart stays in reach
        self.assertRegex(d.rule('.food-back'), r'backdrop-filter:\s*blur')  # a small frosted disc, so the arrow reads on any photo
        self.assertGreaterEqual(int(re.search(r'min-height:\s*(\d+)px', d.rule('.food-back')).group(1)), 44)
        self.assertRegex(d.rule('.food-pill'), r'border:\s*1px solid rgba\(255, 255, 255')
        self.assertRegex(d.rule('.ing-art'), r'border:\s*1px solid rgba\(255, 255, 255')
        self.assertRegex(d.rule('.food-step'), r'width:\s*44px')
        self.assertRegex(d.rule('.food-step'), r'min-height:\s*44px')
        self.assertRegex(d.rule('.ing-art'), r'width:\s*56px')
        self.assertRegex(d.rule('.ing-art'), r'border-radius:\s*var\(--r-md\)')
        self.assertGreaterEqual(int(re.search(r'min-height:\s*(\d+)px', d.rule('.star')).group(1)), 44)

    def test_the_dish_photo_matches_by_name_or_is_a_decorative_stand_in(self):
        b = self.browser()
        skewers = b.get('/app/restaurants/r1/dishes/m3').text   # Brochettes
        self.assertRegex(skewers, r'<img class="food-photo" src="/app/static/food/promo-skewers.jpg" alt="Brochettes"')
        isombe = b.get(self.DISH).text
        self.assertNotIn('class="food-photo"', isombe)  # no picture of isombe exists, so none of another dish is shown
        self.assertIn('<span class="food-hero" aria-hidden="true">I</span>', isombe)

    def test_discover_page_has_the_kit_layout_and_only_dishes_we_can_deliver(self):
        self.forget_orders()
        r = self.browser().get('/app/discover')
        self.assertEqual(r.status_code, 200)
        t = r.text
        self.assertRegex(t, r'<a class="kit-icon-btn" href="/app/" aria-label="Back to home">')
        self.assertIn('<h1 class="kit-title">Find your food</h1>', t)
        self.assertRegex(t, r'<form class="kit-search flat" method="get" action="/app/discover"')
        self.assertRegex(t, r'<input[^>]*name="q"[^>]*aria-label="Search dishes"')
        self.assertRegex(t, r'<button class="kit-filter" type="submit" aria-label="Search">')
        self.assertRegex(t, r'<a class="kit-pill" href="/app/discover" aria-current="true">All Food</a>')
        tiles = re.findall(r'<li class="dish-tile">(.*?)</li>', t, re.S)
        self.assertEqual(len(tiles), 2)  # Isombe and Brochettes: Fish is sold out, Burger is too far, one restaurant has no pin
        first = tiles[0]
        self.assertRegex(first, r'<a class="dish-link-tile" href="/app/restaurants/r1/dishes/m[13]">')
        self.assertRegex(first, r'<span class="dish-round" aria-hidden="true"><img src="/app/static/food/[\w.-]+\.jpg" alt=""')
        self.assertIn('Imizi Kitchen', first)
        self.assertNotIn('Fish', t)
        self.assertNotIn('Burger', t)
        self.assertNotIn('Popular Food', t)  # nothing has been ordered yet
        self.assertIn(f'<span class="tile-price">{fmt.rwf(4500)}</span>', t)

    def test_discover_search_filters_by_dish_name_and_escapes_the_text(self):
        b = self.browser()
        t = b.get('/app/discover?q=iso').text
        self.assertEqual(len(re.findall(r'<li class="dish-tile">', t)), 1)
        self.assertIn('Isombe', t)
        self.assertRegex(t, r'name="q"[^>]*value="iso"')
        t = b.get('/app/discover?q=zzz').text
        self.assertIn('No dishes match', t)
        t = b.get('/app/discover', params={'q': '<script>alert(1)</script>'}).text
        self.assertNotIn('<script>alert(1)</script>', t)
        self.assertIn('&lt;script&gt;', t)
        self.assertEqual(b.get('/app/discover?q=' + 'x' * 500).status_code, 200)

    def test_discover_categories_come_from_the_dishes_and_unknown_ones_are_ignored(self):
        self.forget_orders()
        self.set_dish(sql=[('menu_items', 'category', 'Chicken', 'm3')])
        b = self.browser()
        t = b.get('/app/discover').text
        self.assertEqual(re.findall(r'<a class="kit-pill"[^>]*>([^<]+)</a>', t), ['All Food', 'African Food', 'Chicken'])
        t = b.get('/app/discover?c=Chicken').text
        self.assertEqual(len(re.findall(r'<li class="dish-tile">', t)), 1)
        self.assertIn('Brochettes', t)
        self.assertRegex(t, r'<a class="kit-pill"[^>]*aria-current="true">Chicken</a>')
        t = b.get('/app/discover?c=Nope').text  # a made-up category shows everything, not an error
        self.assertEqual(len(re.findall(r'<li class="dish-tile">', t)), 2)
        t = b.get('/app/discover?c=Chicken&q=brochettes').text
        self.assertRegex(t, r'name="c" value="Chicken"')  # searching keeps the chosen category

    def test_popular_food_lists_what_customers_really_ordered(self):
        self.forget_orders()
        b = self.browser()
        self.add(b, 'm1')
        self.delivered_order(b)
        t = b.get('/app/discover').text
        self.assertIn('<h2 class="kit-h">Popular Food</h2>', t)
        popular = t[t.index('Popular Food'):]
        self.assertEqual(len(re.findall(r'<li class="dish-tile">', popular)), 1)
        self.assertIn('Isombe', popular)
        self.assertNotIn('Popular Food', b.get('/app/discover?q=iso').text)  # not while searching

    def test_discover_categories_skip_sold_out_dishes_and_sort_ignoring_case(self):
        self.forget_orders()
        self.set_dish(sql=[('menu_items', 'category', 'Soup', 'm2'),  # Fish is sold out, so its category must not appear
                           ('menu_items', 'category', 'Zebra Food', 'm1'),
                           ('menu_items', 'category', 'apple pie', 'm3')])
        t = self.browser().get('/app/discover').text
        self.assertEqual(re.findall(r'<a class="kit-pill"[^>]*>([^<]+)</a>', t), ['All Food', 'apple pie', 'Zebra Food'])
        with self.engine.begin() as c:
            self.assertEqual(discovery.categories(c, ['r1']), ['apple pie', 'Zebra Food'])
            self.assertEqual((discovery.categories(c, []), discovery.dishes(c, []), discovery.popular(c, [])), ([], [], []))

    def test_discover_keeps_the_search_in_category_links_and_marks_all_food_when_filtered(self):
        self.set_dish(sql=[('menu_items', 'category', 'Chicken', 'm3')])
        b = self.browser()
        t = b.get('/app/discover?q=bro').text
        self.assertIn('href="/app/discover?c=Chicken&amp;q=bro"', t)
        t = b.get('/app/discover?c=Chicken').text
        self.assertRegex(t, r'<a class="kit-pill" href="/app/discover" aria-current="false">All Food</a>')
        self.assertRegex(b.get('/app/discover', params={'q': 'x' * 100}).text, r'name="q"[^>]*value="' + 'x' * 60 + '"')  # capped

    def test_popular_food_counts_only_paid_orders_ranks_by_units_and_has_a_limit(self):
        self.forget_orders()
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm1')
        self.placed_order_id(b)  # three Isombe, never paid
        self.assertNotIn('Popular Food', b.get('/app/discover').text)
        self.add(b, 'm3')
        self.add(b, 'm3')
        self.delivered_order(b)  # one Isombe and two Brochettes, paid
        t = b.get('/app/discover').text
        popular = t[t.index('Popular Food'):]
        self.assertEqual(re.findall(r'<span class="tile-name">([^<]+)</span>', popular), ['Brochettes', 'Isombe'])
        with self.engine.begin() as c:
            self.assertEqual(len(discovery.popular(c, ['r1'], limit=1)), 1)

    def test_a_huge_quantity_is_capped_not_a_crash(self):
        b = self.browser()
        r = b.get(self.DISH + '?qty=' + '9' * 5000)  # int() of 5,000 digits would raise
        self.assertEqual(r.status_code, 200)
        r = b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm1', 'quantity': '9' * 5000})
        self.assertEqual(r.status_code, 303)

    def test_home_nearest_sort_orders_by_distance_not_by_id(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) "
                              "VALUES ('r0','owner-1','Aardvark Cafe',1500,:a,:b)"), {'a': CITY[0] - 0.004, 'b': CITY[1]})
        try:
            t = self.browser().get('/app/?s=near').text
            self.assertEqual(re.findall(r'class="kit-name">([^<]+)<', t), ['Imizi Kitchen', 'Aardvark Cafe'])
        finally:
            with self.engine.begin() as c:
                c.execute(sa.text("DELETE FROM restaurants WHERE id = 'r0'"))

    def test_home_links_to_the_dish_discovery_screen(self):
        # the kit has no loose text link: Dishes is the last pill of the filter row
        t = self.browser().get('/app/').text
        self.assertRegex(t, r'<a class="kit-pill" href="/app/discover" aria-current="false">Dishes</a>')
        self.assertLess(t.index('>Lowest fee<'), t.index('>Dishes<'))

    def test_the_owner_sets_a_dish_category_and_it_is_checked(self):
        o = self.owner_browser()
        self.assertRegex(o.get('/app/restaurant/menu').text, r'<input[^>]*name="category"[^>]*value="African Food"[^>]*required')
        r = o.post('/app/restaurant/menu/m1/details', data={'description': 'x', 'ingredients': '', 'category': 'Fast Food'})
        self.assertEqual(r.status_code, 303)
        self.assertIn('Fast Food', self.browser().get('/app/discover').text)
        for bad in ('   ', 'x' * 31):
            with self.subTest(bad=bad):
                r = o.post('/app/restaurant/menu/m1/details', data={'description': 'x', 'ingredients': '', 'category': bad})
                self.assertEqual(r.status_code, 400)
        # an old form, or an empty field (the page marks it required), leaves the category alone
        o.post('/app/restaurant/menu/m1/details', data={'description': 'y', 'ingredients': ''})
        o.post('/app/restaurant/menu/m1/details', data={'description': 'y', 'ingredients': '', 'category': ''})
        self.assertIn('Fast Food', self.browser().get('/app/discover').text)

    def test_the_owner_writes_description_ingredients_and_prep_time(self):
        o = self.owner_browser()
        page = o.get('/app/restaurant/menu').text
        self.assertRegex(page, r'<form[^>]*action="/app/restaurant/menu/m1/details"')
        self.assertRegex(page, r'<form[^>]*action="/app/restaurant/r1/prep-time"')
        r = o.post('/app/restaurant/menu/m1/details', data={'description': 'Slow cooked.', 'ingredients': 'Onion, Salt'})
        self.assertEqual(r.status_code, 303)
        r = o.post('/app/restaurant/r1/prep-time', data={'minutes': '45'})
        self.assertEqual(r.status_code, 303)
        t = self.browser().get(self.DISH).text
        self.assertIn('Slow cooked.', t)
        self.assertIn('45 min', t)
        self.assertRegex(t, r'<span class="ing-name">Onion</span>')  # the name shows under the tile

    def test_bad_owner_details_are_refused_with_a_message_and_change_nothing(self):
        o = self.owner_browser()
        o.post('/app/restaurant/menu/m1/details', data={'description': 'Keep me', 'ingredients': 'Salt'})
        for data in ({'description': 'x' * 401, 'ingredients': 'Salt'},
                     {'description': 'ok', 'ingredients': ','.join(f'i{n}' for n in range(13))}):
            with self.subTest(data=str(data)[:30]):
                r = o.post('/app/restaurant/menu/m1/details', data=data)
                self.assertEqual(r.status_code, 400)
                self.assertIn('role="alert"', r.text)
        self.assertEqual(o.post('/app/restaurant/r1/prep-time', data={'minutes': '3'}).status_code, 400)
        self.assertEqual(o.post('/app/restaurant/r1/prep-time', data={'minutes': 'soon'}).status_code, 400)
        self.assertIn('Keep me', self.browser().get(self.DISH).text)

    def test_only_the_owner_can_edit_and_a_customer_or_other_owner_gets_nothing(self):
        for who in (self.browser(), self.owner_browser('+250788300003')):
            with self.subTest():
                r = who.post('/app/restaurant/menu/m1/details', data={'description': 'hacked', 'ingredients': 'x'})
                self.assertIn(r.status_code, (303, 403, 404))
                if r.status_code == 303:
                    self.assertNotIn('/app/restaurant/menu', r.headers['location'])
                self.assertNotIn('hacked', self.browser().get(self.DISH).text)

    def test_a_delivered_order_can_be_rated_once_from_the_tracking_page(self):
        self.clear_reviews()
        self.show_scores_after_one_rating()
        b = self.browser()
        oid = self.delivered_order(b)
        page = b.get(f'/app/orders/{oid}').text
        self.assertRegex(page, rf'<form[^>]*action="/app/orders/{oid}/review"')
        self.assertEqual(len(re.findall(r'<input type="radio" name="stars" value="[1-5]"', page)), 5)
        r = b.post(f'/app/orders/{oid}/review', data={'stars': '5'})
        self.assertEqual(r.status_code, 303)
        after = b.get(f'/app/orders/{oid}').text
        self.assertIn('You rated this order 5 stars', after)
        self.assertNotIn('/review"', after)
        again = b.post(f'/app/orders/{oid}/review', data={'stars': '1'})
        self.assertEqual(again.status_code, 409)
        self.assertIn('5.0 (1 review)', self.browser().get(self.DISH).text)

    def test_ratings_are_refused_for_bad_stars_unfinished_and_other_peoples_orders(self):
        b = self.browser()
        oid = self.delivered_order(b)
        for bad in ('0', '6', 'x', '', '4.5'):
            with self.subTest(bad=bad):
                self.assertEqual(b.post(f'/app/orders/{oid}/review', data={'stars': bad}).status_code, 400)
        self.assertEqual(self.browser().post(f'/app/orders/{oid}/review', data={'stars': '5'}).status_code, 404)
        c = self.browser()
        placed = self.placed_order_id(c)
        self.pay(c, placed)
        self.assertNotIn('/review"', c.get(f'/app/orders/{placed}').text)  # no form before delivery
        self.assertEqual(c.post(f'/app/orders/{placed}/review', data={'stars': '5'}).status_code, 404)

    def test_home_with_nothing_in_range_says_so(self):
        b = self.browser(located=False)
        b.post('/app/location', data={'lat': '10', 'lng': '10'})
        r = b.get('/app/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('No restaurants deliver to this spot yet', r.text)

    # --- C05: restaurant -------------------------------------------------------------------------------------
    def test_restaurant_page_shows_menu_with_sold_out_disabled(self):
        b = self.browser()
        r = b.get('/app/restaurants/r1')
        self.assertEqual(r.status_code, 200)
        for needle in ('Imizi Kitchen', 'Isombe', fmt.rwf(4500), 'Brochettes', fmt.rwf(6500), 'Fish', 'Sold out'):
            self.assertIn(needle, r.text)
        self.assertEqual(len(re.findall(r'<button[^>]*disabled', r.text)), 1)  # only the sold-out dish
        self.assertEqual(b.get('/app/restaurants/nope').status_code, 404)

    def test_restaurant_page_has_a_hero_with_a_back_pill_and_one_card_per_dish(self):
        b = self.browser()
        r = b.get('/app/restaurants/r1')
        self.assertRegex(r.text, r'(?s)<div class="hero">\s*<img src="/app/static/food/[\w.-]+\.jpg" alt=""[^>]*>\s*<a class="back-pill" href="/app/"><svg.*?</svg>Back</a>')
        dishes = re.findall(r'<div class="card card-row dish[ "][^>]*>', r.text)
        self.assertEqual(len(dishes), len(re.findall(r'name="item_id"', r.text)))
        self.assertGreaterEqual(len(dishes), 3)
        self.assertEqual(len([d for d in dishes if 'dish-out' in d]), 1)  # the one sold-out dish
        self.assertRegex(r.text, r'<span class="dish-art" aria-hidden="true"><img src="/app/static/food/[\w.-]+\.jpg" alt=""')  # decorative: the name is beside it
        self.assertIn('aria-label="Add Isombe to cart"', r.text)
        self.assertEqual(len(re.findall(r'class="btn btn-add"', r.text)), len(dishes))

    def test_a_restaurant_too_far_away_still_gets_the_hero_but_no_add_buttons(self):
        r = self.browser().get('/app/restaurants/r2')
        self.assertIn('class="back-pill"', r.text)
        self.assertNotIn('btn-add', r.text)
        self.assertIn('class="card card-row dish', r.text)  # the menu can still be read

    def test_restaurant_out_of_range_cannot_be_ordered_from(self):
        b = self.browser()
        r = b.get('/app/restaurants/r2')
        self.assertEqual(r.status_code, 200)
        self.assertIn('too far', r.text.lower())
        self.assertNotRegex(r.text, r'name="item_id"')

    # --- C06, C07: cart ------------------------------------------------------------------------------------------
    def test_cart_holds_ids_and_quantities_and_shows_server_prices(self):
        b = self.browser()
        self.assertIn('Your cart is empty', b.get('/app/cart').text)
        self.add(b, 'm1')
        self.add(b, 'm1')
        self.add(b, 'm3')
        cookie = b.cookies.get('ke_cart')
        self.assertNotRegex(cookie, r'4500|6500|RWF')  # no prices in the cart
        r = b.get('/app/cart')
        for needle in ('Imizi Kitchen', 'Isombe', fmt.rwf(9000), 'Brochettes', fmt.rwf(6500), fmt.rwf(15_500),
                       'Go to checkout'):
            self.assertIn(needle, r.text)

    def test_cart_lines_have_a_round_photo_a_stepper_pill_and_a_remove_link(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm1')
        self.add(b, 'm3')
        r = b.get('/app/cart')
        self.assertEqual(len(re.findall(r'<li class="cart-line">', r.text)), 2)
        thumbs = re.findall(r'<span class="cart-thumb" aria-hidden="true"><img src="/app/static/food/[\w.-]+\.jpg" alt=""', r.text)
        self.assertEqual(len(thumbs), 1)  # the brochettes have a photo, decorative because the name is beside it
        self.assertIn('<span class="cart-thumb" aria-hidden="true">I</span>', r.text)  # isombe has none: its letter
        self.assertIn('/app/static/food/promo-skewers.jpg', r.text)  # the brochettes get their own photo
        self.assertNotIn('dish-art', r.text)
        self.assertEqual(len(re.findall(r'<span class="stepper">', r.text)), 2)
        # the quantity is read out as "Quantity 2", not just a bare number
        self.assertRegex(r.text, r'<span class="qty"><span class="visually-hidden">Quantity </span>2</span>')
        for label in ('One less Isombe', 'One more Isombe', 'One less Brochettes', 'One more Brochettes'):
            self.assertIn(f'aria-label="{label}', r.text)
        self.assertEqual(len(re.findall(r'name="action" value="remove"', r.text)), 2)
        self.assertRegex(r.text, r'<span class="cart-price">' + re.escape(fmt.rwf(9000)))
        self.assertEqual(re.findall(r'<span class="cart-x">([^<]+)</span>', r.text), ['x2', 'x1'])  # the kit's quantity tag
        self.assertRegex(r.text, r'<a class="btn btn-pill btn-lime"[^>]*href="/app/checkout">Go to checkout <svg')

    def test_cart_has_the_kit_top_bar_and_a_dark_summary_panel(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm3')
        r = b.get('/app/cart')
        self.assertRegex(r.text, r'<a class="kit-icon-btn" href="/app/restaurants/[^"]+" aria-label="Back">')
        self.assertIn('<h1 class="kit-title">Cart</h1>', r.text)
        panel = re.search(r'<section class="cart-summary"[^>]*>(.*?)</section>', r.text, re.S)
        self.assertIsNotNone(panel)
        panel = panel.group(1)
        self.assertRegex(panel, r'Preparation time</span>\s*<strong>\d+ min</strong>')  # the restaurant\'s own number
        self.assertRegex(panel, r'Food subtotal</span>\s*<strong>' + re.escape(fmt.rwf(11_000)) + '</strong>')  # server-priced, no fee added
        self.assertRegex(panel, r'Delivery fee</span>\s*<span[^>]*>Shown at checkout')  # no fee is invented here
        self.assertNotIn('Promo code', panel)  # promo codes do not exist, so the cart does not show a box for one
        self.assertRegex(panel, r'<a class="btn btn-pill btn-lime"[^>]*href="/app/checkout">Go to checkout <svg')
        self.assertNotIn('Place order', r.text)  # an order is only placed on the checkout page

    def test_an_empty_cart_offers_a_pill_to_find_restaurants(self):
        r = self.browser().get('/app/cart')
        self.assertIn('Your cart is empty', r.text)
        self.assertRegex(r.text, r'<a class="btn btn-pill"[^>]*href="/app/">Find restaurants</a>')
        self.assertNotIn('cart-line', r.text)

    def test_cart_quantities_can_change_and_remove(self):
        b = self.browser()
        self.add(b, 'm1')
        b.post('/app/cart/update', data={'item_id': 'm1', 'action': 'inc'})
        self.assertIn(fmt.rwf(9000), b.get('/app/cart').text)
        b.post('/app/cart/update', data={'item_id': 'm1', 'action': 'dec'})
        self.assertIn(fmt.rwf(4500), b.get('/app/cart').text)
        b.post('/app/cart/update', data={'item_id': 'm1', 'action': 'dec'})  # last one removes the line
        self.assertIn('Your cart is empty', b.get('/app/cart').text)
        for bad in ('explode', '', 'inc;drop'):
            self.assertEqual(b.post('/app/cart/update', data={'item_id': 'm1', 'action': bad}).status_code, 400)

    def test_quantity_is_capped(self):
        b = self.browser()
        for _ in range(25):
            self.add(b, 'm1')
        self.assertIn(fmt.rwf(4500 * 20), b.get('/app/cart').text)

    def test_cannot_add_a_sold_out_or_unknown_or_far_dish(self):
        b = self.browser()
        for restaurant, item in (('r1', 'm2'), ('r1', 'nope'), ('r1', 'm4'), ('nope', 'm1')):
            with self.subTest(item=item):
                r = self.add(b, item, restaurant)
                self.assertIn(r.status_code, (303, 400, 404, 409))
        self.assertIn('Your cart is empty', b.get('/app/cart').text)

    def test_cart_belongs_to_one_restaurant(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm4', 'r2')  # a different restaurant starts a new cart
        text = b.get('/app/cart').text
        self.assertIn('Far Away Grill', text)
        self.assertNotIn('Isombe', text)

    def test_a_forged_cart_cookie_cannot_set_prices_or_crash_the_page(self):
        b = self.browser()
        for forged in ('garbage', '{}', '{"r":"r1","i":{"m1":-5}}', '{"r":"r1","i":{"m1":"2"}}',
                       '{"r":"r1","i":{"m1":2},"prices":{"m1":1}}', '[1,2]', '{"r":5,"i":"x"}'):
            with self.subTest(cookie=forged):
                b.cookies.set('ke_cart', forged)
                r = b.get('/app/cart')
                self.assertEqual(r.status_code, 200)
                self.assertNotIn('1 RWF', r.text)
        b.cookies.set('ke_cart', '{"r":"r1","i":{"m1":2},"prices":{"m1":1}}')
        self.assertIn(fmt.rwf(9000), b.get('/app/cart').text)

    def test_a_forged_quantity_over_the_cap_is_dropped_not_priced(self):
        b = self.browser()
        for forged in ('{"r":"r1","i":{"m1":21}}', '{"r":"r1","i":{"m1":99999}}', '{"r":"r1","i":{"m1":0}}'):
            with self.subTest(cookie=forged):
                b.cookies.set('ke_cart', forged)
                self.assertIn('Your cart is empty', b.get('/app/cart').text)
        b.cookies.set('ke_cart', '{"r":"r1","i":{"m1":20}}')
        self.assertIn(fmt.rwf(4500 * 20), b.get('/app/cart').text)

    def test_retrying_after_the_cart_was_cleared_finds_the_order_just_placed(self):
        b = self.browser()
        self.add(b, 'm1')
        first, key = self.place(b)
        self.assertEqual(b.get('/app/cart').status_code, 200)
        self.assertIn('Your cart is empty', b.get('/app/cart').text)  # cleared by the first request
        again = b.post('/app/checkout', data={'key': key, 'tip': '0', 'landmark': 'Blue gate near the pharmacy',
                                              'payer_phone': '0788123456'})
        self.assertEqual((again.status_code, again.headers['location']), (303, first.headers['location']))
        other = self.browser()  # someone else's key never leads to my order
        r = other.post('/app/checkout', data={'key': key, 'tip': '0', 'landmark': 'x', 'payer_phone': '0788123456'})
        self.assertEqual(r.headers['location'], '/app/cart')
        self.assertEqual(self.one('SELECT count(*) FROM orders WHERE idempotency_key=:k', k=key)[0], 1)

    def sell_out(self, item, available=False):
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE menu_items SET available=:a WHERE id=:i'), {'a': available, 'i': item})

    def cart_cookie_items(self, b):
        raw = b.cookies.get('ke_cart')
        return json.loads(unquote(raw))['i'] if raw else {}

    def test_sold_out_dish_in_an_existing_cart_is_removed_with_a_notice(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm3')
        self.add(b, 'm3')
        self.sell_out('m3')
        self.addCleanup(self.sell_out, 'm3', True)
        r = b.get('/app/cart')
        self.assertEqual(r.status_code, 200)
        self.assertIn('Brochettes was removed from your cart because it sold out', r.text)
        self.assertEqual(self.cart_cookie_items(b), {'m1': 1})  # the line is gone from the cart itself
        self.assertNotIn('Sold out', r.text)
        self.assertIn('Isombe', r.text)
        self.assertIn(fmt.rwf(4500), r.text)  # the subtotal is the remaining dish only
        self.assertIn('Go to checkout', r.text)
        again = b.get('/app/cart')  # the notice shows once
        self.assertNotIn('was removed', again.text)
        self.sell_out('m3', True)  # back in stock later: it does not come back by itself
        self.assertNotIn('Brochettes', b.get('/app/cart').text)

    def test_a_cart_whose_every_dish_sold_out_becomes_empty(self):
        b = self.browser()
        self.add(b, 'm3')
        self.sell_out('m3')
        self.addCleanup(self.sell_out, 'm3', True)
        r = b.get('/app/cart')
        self.assertIn('Brochettes was removed', r.text)
        self.assertIn('Your cart is empty', r.text)
        self.assertEqual(self.cart_cookie_items(b), {})

    def test_checkout_sends_a_cart_with_a_sold_out_dish_back_to_the_cart_page(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm3')
        self.sell_out('m3')
        self.addCleanup(self.sell_out, 'm3', True)
        r = b.get('/app/checkout')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/cart'))
        self.assertIn('Brochettes was removed', b.get('/app/cart').text)  # told there, once
        self.assertEqual(b.get('/app/checkout').status_code, 200)  # then checkout works with what is left

    def test_a_stale_checkout_page_cannot_order_a_dish_that_sold_out_meanwhile(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm3')
        page = b.get('/app/checkout')
        key = re.search(r'name="key" value="([^"]+)"', page.text).group(1)
        self.sell_out('m3')
        self.addCleanup(self.sell_out, 'm3', True)
        r = b.post('/app/checkout', data={'key': key, 'tip': '0', 'landmark': 'Blue gate near the pharmacy',
                                          'payer_phone': '0788123456'})
        self.assertEqual(r.status_code, 409)
        self.assertIn('sold out', r.text)
        self.assertEqual(self.one('SELECT count(*) FROM orders WHERE idempotency_key=:k', k=key)[0], 0)

    def test_the_restaurant_page_count_leaves_out_a_dish_that_sold_out(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm3')
        self.sell_out('m3')
        self.addCleanup(self.sell_out, 'm3', True)
        r = b.get('/app/restaurants/r1')
        self.assertIn('Brochettes was removed from your cart because it sold out', r.text)
        self.assertEqual(self.cart_cookie_items(b), {'m1': 1})

    # --- C08: checkout --------------------------------------------------------------------------------------------
    def test_checkout_totals_come_from_the_server_quote(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm1')
        r = b.get('/app/checkout?tip=500')
        self.assertEqual(r.status_code, 200)
        with self.engine.begin() as c:
            q = quoting.quote(c, 'r1', [{'item_id': 'm1', 'quantity': 2}], NEAR[0], NEAR[1], 500,
                              self.pricing, self.delivery)
        for needle in (fmt.rwf(q['food_rwf']), fmt.rwf(q['delivery_fee_rwf']), fmt.rwf(500), fmt.rwf(q['total_rwf']),
                       fmt.km(q['distance_m']), f'Place order · {fmt.rwf(q["total_rwf"])}', 'Landmark or directions'):
            self.assertIn(needle, r.text)
        self.assertNotIn('commission', r.text.lower())

    def test_checkout_has_the_kit_top_bar_and_an_address_card_with_a_map_and_an_edit_icon(self):
        b = self.browser()
        self.add(b, 'm1')
        r = b.get('/app/checkout')
        self.assertRegex(r.text, r'<a class="kit-icon-btn" href="/app/cart" aria-label="Back">')
        self.assertIn('<h1 class="kit-title">Checkout</h1>', r.text)
        card = re.search(r'<section class="addr-card"[^>]*>(.*?)</section>', r.text, re.S)
        self.assertIsNotNone(card)
        card = card.group(1)
        self.assertLess(card.index('Delivering to'), card.index('map-preview'))  # as in the kit, the address text sits above the map
        # the map is a drawing with the orange marker, not a real map, so screen readers skip it
        self.assertRegex(card, r'<div class="map-preview" aria-hidden="true">\s*<svg[^>]*>.*<path class="map-pin"', re.S)
        self.assertIn('Delivering to', card)
        self.assertRegex(card, r'<a class="kit-icon-btn" href="/app/location" aria-label="Change delivery address">')

    def test_checkout_is_laid_out_in_clear_sections_ending_in_a_black_pill(self):
        b = self.browser()
        self.add(b, 'm1')
        r = b.get('/app/checkout')
        order = [r.text.index(h) for h in ('Delivery address', 'Tip for your courier', 'Payment method', 'Order information')]
        self.assertEqual(order, sorted(order), 'sections appear in the order a customer meets them')
        self.assertIn('<h2 class="kit-h">Payment method</h2>', r.text)
        self.assertRegex(r.text, r'<label class="pay-option"><input type="radio" name="method" value="momo" checked>.*?Mobile money.*?MTN or Airtel', re.S)
        self.assertRegex(r.text, r'<label class="pay-option"><input type="radio" name="method" value="wallet".*?Wallet', re.S)
        self.assertNotIn('Card', re.sub(r'<[^>]+>', ' ', r.text[r.text.index('Payment method'):r.text.index('Order information')]))
        self.assertNotIn('pay-add', r.text)  # only ways to pay that work are offered
        self.assertEqual(len(re.findall(r'type="radio"', r.text)), 2)  # mobile money and wallet; card is not a real choice yet
        info = r.text[r.text.index('Order information'):]
        self.assertIn('<div class="card order-info"', info)
        self.assertIn('Imizi Kitchen', info)
        self.assertNotIn('Discount', r.text)  # the app has no discounts, so no row is invented
        self.assertRegex(r.text, r'<button class="btn btn-pill btn-lime" type="submit">Place order · ')

    def test_tip_chips_come_from_config_and_change_only_the_tip(self):
        b = self.browser()
        self.add(b, 'm1')
        base = b.get('/app/checkout?tip=0').text
        tipped = b.get('/app/checkout?tip=1000').text
        for preset in load_web_config().tip_presets_rwf:
            self.assertRegex(base, rf'tip=({preset})\b')
        self.assertIn(fmt.rwf(1000), tipped)
        with self.engine.begin() as c:
            totals = [quoting.quote(c, 'r1', [{'item_id': 'm1', 'quantity': 1}], NEAR[0], NEAR[1], t,
                                    self.pricing, self.delivery)['total_rwf'] for t in (0, 1000)]
        self.assertEqual(totals[1] - totals[0], 1000)
        self.assertIn(fmt.rwf(totals[1]), tipped)

    def test_bad_tips_show_an_error_not_a_crash(self):
        b = self.browser()
        self.add(b, 'm1')
        for bad in ('-5', '1.5', 'abc', '99999999999999999999'):
            with self.subTest(tip=bad):
                r = b.get(f'/app/checkout?tip={bad}')
                self.assertEqual(r.status_code, 200)
                self.assertIn('class="error"', r.text)

    def test_a_tip_above_the_limit_is_an_error_on_the_page_and_places_no_order(self):
        b = self.browser()
        self.add(b, 'm1')
        for tip in ('50001', '99999999'):
            with self.subTest(tip=tip):
                r = b.get(f'/app/checkout?tip={tip}')
                self.assertEqual(r.status_code, 200)
                self.assertIn('class="error"', r.text)
                self.assertIn('50,000', r.text)
        self.assertNotIn('class="error"', b.get('/app/checkout?tip=50000').text)

    def test_checkout_needs_a_cart_and_a_location(self):
        b = self.browser()
        self.assertEqual(b.get('/app/checkout').headers['location'], '/app/cart')
        self.add(b, 'm1')
        far = self.browser(located=False)
        self.add(far, 'm1')
        self.assertEqual(far.get('/app/checkout').headers['location'], '/app/location')

    def test_a_pin_out_of_range_blocks_the_order_button(self):
        b = self.browser(located=False)
        b.post('/app/location', data={'lat': str(AIRPORT[0]), 'lng': str(AIRPORT[1])})
        self.add(b, 'm1')
        r = b.get('/app/checkout')
        self.assertEqual(r.status_code, 200)
        self.assertIn('too far', r.text.lower())
        self.assertNotIn('Place order', r.text)

    # --- placing, paying, tracking ------------------------------------------------------------------------------------
    def test_placing_an_order_creates_it_and_goes_to_the_paying_screen(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm1')
        r, key = self.place(b, tip='500')
        self.assertEqual(r.status_code, 303, r.text)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        with self.engine.begin() as c:
            q = quoting.quote(c, 'r1', [{'item_id': 'm1', 'quantity': 2}], NEAR[0], NEAR[1], 500,
                              self.pricing, self.delivery)
        row = self.one('SELECT total_rwf, tip_rwf, distance_m, address, dropoff_lat, status, payment_status '
                       'FROM orders WHERE id=:i', i=oid)
        self.assertEqual((row[0], row[1], row[2]), (q['total_rwf'], 500, q['distance_m']))
        self.assertIn('Blue gate near the pharmacy', row[3])
        self.assertEqual((row[4], row[5], row[6]), (NEAR[0], 'placed', 'pending'))
        paying = b.get(f'/app/orders/{oid}/pay')
        for needle in ('Waiting for mobile money', fmt.rwf(q['total_rwf']), 'Demo: approve the payment',
                       'Cancel payment'):
            self.assertIn(needle, paying.text)
        self.assertIn('http-equiv="refresh"', paying.text)
        self.assertEqual(b.cookies.get('ke_cart') in (None, '', '""'), True)  # the cart is emptied

    def test_double_submit_with_the_same_key_makes_one_order(self):
        b = self.browser()
        self.add(b, 'm1')
        first, key = self.place(b)
        b.cookies.set('ke_cart', '{"r":"r1","i":{"m1":1}}')  # a second tap re-sends the same form
        again = b.post('/app/checkout', data={'key': key, 'tip': '0', 'landmark': 'Blue gate near the pharmacy',
                                              'payer_phone': '0788123456'})
        self.assertEqual(first.headers['location'], again.headers['location'])
        self.assertEqual(self.one('SELECT count(*) FROM orders WHERE idempotency_key=:k', k=key)[0], 1)

    def test_order_errors_show_on_checkout_and_leave_nothing_behind(self):
        b = self.browser()
        self.add(b, 'm1')
        page = b.get('/app/checkout')
        key = re.search(r'name="key" value="([^"]+)"', page.text).group(1)
        r = b.post('/app/checkout', data={'key': key, 'tip': '0', 'landmark': 'x', 'payer_phone': '12345'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('class="error"', r.text)
        self.assertIn('Rwandan mobile number', r.text)
        self.assertEqual(self.one('SELECT count(*) FROM orders WHERE idempotency_key=:k', k=key)[0], 0)
        r = b.post('/app/checkout', data={'key': 'short', 'tip': '0', 'landmark': 'x', 'payer_phone': '0788123456'})
        self.assertEqual(r.status_code, 400)

    def test_demo_approval_pays_and_tracking_shows_the_steps(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.assertEqual(b.get(f'/app/orders/{oid}').headers['location'], f'/app/orders/{oid}/pay')  # unpaid
        self.pay(b, oid)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id=:i', i=oid)[0], 'paid')
        self.assertEqual(b.get(f'/app/orders/{oid}/pay').headers['location'], f'/app/orders/{oid}')
        r = b.get(f'/app/orders/{oid}')
        self.assertEqual(r.status_code, 200)
        for step in ('Order placed', 'Restaurant accepted', 'Being prepared', 'On the way', 'Delivered'):
            self.assertIn(step, r.text)
        self.assertEqual(len(re.findall(r'aria-current="step"', r.text)), 1)
        self.assertIn('Cancel order', r.text)
        self.assertIn('http-equiv="refresh"', r.text)

    def test_the_order_page_shows_each_line_as_quantity_times_price_and_the_lines_add_up(self):
        # found by walking the app: 2 x a 4,500 dish was shown as 4,500, so the lines did not add up to the total
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm1')
        r, _ = self.place(b, tip='500')
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.pay(b, oid)
        page = b.get(f'/app/orders/{oid}').text
        lines = self.one('SELECT unit_price_rwf, quantity, name_snapshot FROM order_items WHERE order_id=:i', i=oid)
        unit, qty, name = lines
        self.assertEqual(qty, 2)
        self.assertIn(f'<span>{qty} × {name}</span><span>{fmt.rwf(unit * qty)}</span>', page)
        self.assertNotIn(f'<span>{qty} × {name}</span><span>{fmt.rwf(unit)}</span>', page)
        shown = [int(n.replace(',', '')) for n in re.findall(r'<span>([\d,]+) RWF</span></div>', page)]
        total = self.one('SELECT total_rwf FROM orders WHERE id=:i', i=oid)[0]
        self.assertEqual(sum(shown[:-1]), total)  # the lines, delivery and tip add up to the total shown last
        self.assertEqual(shown[-1], total)

    def test_failed_payment_can_be_retried(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        pid = self.one("SELECT id FROM payments WHERE order_id=:o", o=oid)[0]
        token = self.api_token('+250788300001')
        self.assertEqual(self.api(token, 'POST', f'/payments/simulated/{pid}/outcome',
                                  json={'outcome': 'failure'}).status_code, 200)
        r = b.get(f'/app/orders/{oid}/pay')
        self.assertIn('Payment failed', r.text)
        self.assertIn('Try again', r.text)
        self.assertEqual(b.post(f'/app/orders/{oid}/pay').status_code, 303)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id=:i', i=oid)[0], 'pending')

    def test_demo_approval_is_not_offered_unless_switched_on(self):
        plain = create_app(self.engine, self.auth, lambda: NOW, provider=self.provider)
        self.assertNotIn('/app/orders/{order_id}/demo-approve', {r.path for r in plain.routes})
        b = self.browser()
        oid = self.placed_order_id(b)
        text = client(plain)
        text.cookies.set('ke_session', b.cookies.get('ke_session'))
        self.assertNotIn('Demo: approve', text.get(f'/app/orders/{oid}/pay').text)
        self.assertEqual(text.post(f'/app/orders/{oid}/demo-approve').status_code, 404)

    def test_the_whole_order_loop_through_pages_and_api(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        owner = self.api_token('+250788300002')
        courier = self.courier_token()

        def current():
            text = b.get(f'/app/orders/{oid}').text
            return re.search(r'aria-current="step"[^>]*>(?:\s*<[^>]+>)*\s*([A-Za-z ]+?)\s*<', text).group(1).strip()

        self.assertEqual(current(), 'Order placed')
        for step, label in (('accept', 'Restaurant accepted'), ('preparing', 'Being prepared')):
            self.assertEqual(self.api(owner, 'POST', f'/restaurant/orders/{oid}/{step}', json={}).status_code, 200)
            self.assertEqual(current(), label)
        self.assertEqual(self.api(owner, 'POST', f'/restaurant/orders/{oid}/ready', json={}).status_code, 200)
        self.assertEqual(current(), 'Being prepared')  # waiting for a courier to pick up
        self.assertNotIn('Cancel order', b.get(f'/app/orders/{oid}').text)
        self.assertEqual(self.api(courier, 'POST', f'/courier/offers/{oid}/accept', json={}).status_code, 200)
        self.api(courier, 'POST', f'/courier/orders/{oid}/picked-up', json={})
        self.assertEqual(current(), 'On the way')
        self.api(courier, 'POST', f'/courier/orders/{oid}/delivered', json={})
        r = b.get(f'/app/orders/{oid}')
        self.assertIn('Delivered', r.text)
        self.assertIn('Enjoy your meal', r.text)
        self.assertNotIn('http-equiv="refresh"', r.text)  # nothing more to wait for

    def test_cancelling_before_acceptance(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        r = b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(r.status_code, 303)
        page = b.get(f'/app/orders/{oid}')
        self.assertIn('Cancelled', page.text)
        self.assertIn('refund', page.text.lower())
        self.assertEqual(self.one('SELECT status, payment_status FROM orders WHERE id=:i', i=oid),
                         ('cancelled', 'refund_pending'))

    def test_too_late_to_cancel_shows_a_message(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        owner = self.api_token('+250788300002')
        self.api(owner, 'POST', f'/restaurant/orders/{oid}/accept', json={})
        r = b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(r.status_code, 409)
        self.assertIn('class="error"', r.text)

    def test_orders_belong_to_their_customer(self):
        mine, other = self.browser(), self.browser()
        oid = self.placed_order_id(mine)
        for path in (f'/app/orders/{oid}', f'/app/orders/{oid}/pay'):
            self.assertEqual(other.get(path).status_code, 404, path)
        for path in (f'/app/orders/{oid}/cancel', f'/app/orders/{oid}/demo-approve'):
            self.assertEqual(other.post(path).status_code, 404, path)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id=:i', i=oid)[0], 'pending')
        self.assertEqual(mine.get('/app/orders/no-such-order').status_code, 404)

    # --- C12: orders list ----------------------------------------------------------------------------------------------------
    def test_tracking_page_has_a_status_card_a_timeline_and_pill_buttons(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        r = b.get(f'/app/orders/{oid}')
        self.assertRegex(r.text, r'<div class="status-card status-hero">\s*<span class="caption">Order status · Imizi Kitchen</span>\s*<h2>[A-Za-z ]+</h2>')
        self.assertEqual(len(re.findall(r'<li class="step ', r.text)), 5)
        self.assertEqual(len(re.findall(r'class="step now"', r.text)), 1)  # paid and waiting for the restaurant
        self.assertRegex(r.text, r'<button class="btn btn-destructive btn-pill" type="submit">Cancel order</button>')
        self.assertRegex(r.text, r'<a class="btn btn-secondary btn-pill" href="/app/orders">Back to orders</a>')

    def test_a_cancelled_order_has_a_status_card_and_no_timeline(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status='cancelled' WHERE id=:i"), {'i': oid})
        r = b.get(f'/app/orders/{oid}')
        self.assertRegex(r.text, r'<div class="status-card status-hero">\s*<span class="caption">Order status · Imizi Kitchen</span>\s*<h2>Cancelled</h2>')
        self.assertNotIn('<li class="step', r.text)

    def test_orders_page_separates_active_from_past(self):
        b = self.browser()
        empty = b.get('/app/orders')
        self.assertIn('No orders yet', empty.text)
        active = self.placed_order_id(b)
        self.pay(b, active)
        done = self.placed_order_id(b)
        self.pay(b, done)
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status='delivered' WHERE id=:i"), {'i': done})
        r = b.get('/app/orders')
        self.assertEqual(r.status_code, 200)
        active_part, past_part = r.text.split('Past orders')
        self.assertIn(f'/app/orders/{active}', active_part)
        self.assertNotIn(f'/app/orders/{done}"', active_part)
        self.assertIn(f'/app/orders/{done}', past_part)
        self.assertIn('Imizi Kitchen', r.text)
        self.assertIn('Track order', active_part)

    def test_orders_cards_show_a_tile_a_status_badge_and_a_pill_to_track(self):
        b = self.browser()
        active = self.placed_order_id(b)
        self.pay(b, active)
        done = self.placed_order_id(b)
        self.pay(b, done)
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status='delivered' WHERE id=:i"), {'i': done})
        r = b.get('/app/orders')
        active_part, past_part = r.text.split('Past orders')
        self.assertRegex(active_part, r'<article class="card order-card">\s*<div class="order-top">\s*<span class="order-thumb" aria-hidden="true"><img src="/app/static/food/[\w.-]+\.jpg" alt=""')
        self.assertRegex(active_part, r'<span class="pill pill-(placed|live)">[A-Za-z ]+</span>')
        self.assertRegex(active_part, rf'<a class="btn btn-pill"[^>]*href="/app/orders/{active}">Track order</a>')
        self.assertRegex(past_part, rf'<a class="btn btn-secondary btn-small" href="/app/orders/{done}">View details')
        self.assertIn('<span class="pill pill-delivered">', past_part)
        self.assertIn('Delivered'.lower(), past_part.lower())
        self.assertNotIn('Track order', past_part)  # only orders still in progress are tracked

    def test_orders_page_shows_only_my_orders(self):
        mine, other = self.browser(), self.browser()
        oid = self.placed_order_id(mine)
        self.assertNotIn(oid, other.get('/app/orders').text)

    # --- C13: account ------------------------------------------------------------------------------------------------------------
    def test_more_has_a_round_header_a_courier_invitation_card_and_pill_buttons(self):
        page = self.browser().get('/app/more').text
        self.assertRegex(page, r'(?s)<div class="profile-head">\s*<span class="avatar-lg" aria-hidden="true">\s*<svg.*?</svg>\s*</span>\s*<h2>[^<]+</h2>')
        self.assertRegex(page, r'(?s)<a class="card card-row cta-card" href="/app/courier/apply">\s*<span class="dish-art" aria-hidden="true">\s*<svg.*?</svg>\s*</span>.*?Deliver with Kigali Eats')
        self.assertEqual(len(re.findall(r'class="btn btn-destructive btn-pill" type="submit">(?:<svg.*?</svg>)?(?:Sign out everywhere|Log out)', page)), 1)

    def test_more_shows_the_phone_and_logs_out(self):
        b = self.browser()
        r = b.get('/app/more')
        self.assertIn(b.phone[:4] + ' 788', r.text)  # +250 788 ...
        self.assertIn('Log out', r.text)
        out = b.post('/app/sign-out')
        self.assertEqual((out.status_code, out.headers['location']), (303, '/app/sign-in'))
        b.cookies.clear()
        self.assertEqual(b.get('/app/account').headers['location'], '/app/sign-in')

    def test_signing_out_ends_the_session_for_good_not_just_in_this_browser(self):
        b = self.browser()
        token = b.cookies.get('ke_session')
        self.assertEqual(b.get('/app/more').status_code, 200)
        other = client(self.app)
        other.cookies.set('ke_session', token)  # a copy of the cookie, e.g. one that was stolen
        self.assertEqual(other.get('/app/more').status_code, 200)
        self.assertEqual(b.post('/app/sign-out').status_code, 303)
        self.assertEqual(other.get('/app/more').headers['location'], '/app/sign-in')  # the copy is dead too
        self.assertEqual(self.api(token, 'GET', '/me').status_code, 401)  # and so is the API
        b.cookies.set('ke_session', token)
        self.assertEqual(b.get('/app/more').headers['location'], '/app/sign-in')

    def test_signing_out_without_a_session_or_from_another_site(self):
        self.assertEqual(client(self.app).post('/app/sign-out').status_code, 303)  # nothing to end, still fine
        junk = client(self.app)
        junk.cookies.set('ke_session', 'rubbish')
        self.assertEqual(junk.post('/app/sign-out').status_code, 303)
        b = self.browser()
        token = b.cookies.get('ke_session')
        r = b.post('/app/sign-out', headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(b.get('/app/more').status_code, 200)  # a page on another site cannot sign you out
        self.assertEqual(self.api(token, 'GET', '/me').status_code, 200)

    def test_more_offers_signing_out_everywhere_and_it_ends_every_session(self):
        phone = self.phone()
        laptop, mobile = self.browser(phone=phone), self.browser(phone=phone)
        bystander = self.browser()
        page = laptop.get('/app/more/personal/security').text
        for needle in ('Sign out everywhere', '/app/sign-out-everywhere'):
            self.assertIn(needle, page)
        token = mobile.cookies.get('ke_session')
        out = laptop.post('/app/sign-out-everywhere')
        self.assertEqual((out.status_code, out.headers['location']), (303, '/app/sign-in'))
        self.assertEqual(mobile.get('/app/more').headers['location'], '/app/sign-in')  # the other device too
        self.assertEqual(self.api(token, 'GET', '/me').status_code, 401)
        self.assertEqual(bystander.get('/app/more').status_code, 200)
        self.assertIn('ke_session=""', out.headers['set-cookie'].replace("'", '"') + '')  # this browser's cookie goes
        again = self.browser(phone=phone)  # signing in again works at once
        self.assertEqual(again.get('/app/more').status_code, 200)

    def test_signing_out_everywhere_without_a_session_or_from_another_site(self):
        self.assertEqual(client(self.app).post('/app/sign-out-everywhere').status_code, 303)
        junk = client(self.app)
        junk.cookies.set('ke_session', 'rubbish')
        self.assertEqual(junk.post('/app/sign-out-everywhere').status_code, 303)
        b = self.browser()
        token = b.cookies.get('ke_session')
        r = b.post('/app/sign-out-everywhere', headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.api(token, 'GET', '/me').status_code, 200)  # another site cannot do it for you

    # --- static files -----------------------------------------------------------------------------------------------------------------
    def test_stylesheet_is_served(self):
        r = client(self.app).get('/app/static/style.css')
        self.assertEqual(r.status_code, 200)
        self.assertIn('--indigo: #5145E5', r.text)
        self.assertEqual(client(self.app).get('/app/static/nope.css').status_code, 404)

    def test_the_stylesheet_is_always_checked_for_changes_so_an_update_shows_at_once(self):
        # found by looking at it: with no Cache-Control a browser kept an old copy and showed old hover rules
        c = client(self.app)
        r = c.get('/app/static/style.css')
        self.assertIn('no-cache', r.headers['cache-control'])
        self.assertNotIn('max-age', r.headers['cache-control'])
        again = c.get('/app/static/style.css', headers={'If-None-Match': r.headers['etag']})
        self.assertEqual(again.status_code, 304)  # unchanged: nothing is sent again
        self.assertIn('no-cache', again.headers['cache-control'])
        self.assertEqual(c.get('/app/static/nope.css').status_code, 404)

    def test_the_font_files_are_kept_by_the_browser_for_30_days_but_everything_else_is_still_rechecked(self):
        c = client(self.app)
        font = c.get('/app/static/fonts/plus-jakarta-sans-latin.woff2')
        self.assertEqual(font.headers['cache-control'], 'public, max-age=2592000')  # 30 days, so a font is fetched once
        again = c.get('/app/static/fonts/plus-jakarta-sans-latin.woff2', headers={'If-None-Match': font.headers['etag']})
        self.assertEqual(again.status_code, 304)
        self.assertEqual(again.headers['cache-control'], 'public, max-age=2592000')
        for path in ('/app/static/style.css', '/app/static/fonts/README.txt', '/app/static/food/hero-burger.jpg',
                     '/app/static/food/CREDITS.txt'):
            with self.subTest(path):
                self.assertEqual(c.get(path).headers['cache-control'], 'no-cache')  # an update still shows at once

    def test_pages_link_the_stylesheet_and_fonts_and_declare_a_mobile_viewport(self):
        r = self.browser().get('/app/')
        self.assertIn('/app/static/style.css', r.text)
        self.assertIn('/app/static/fonts/plus-jakarta-sans-latin.woff2', r.text)  # our own copy, not Google's
        self.assertIn('width=device-width', r.text)

    # --- restaurant board (R01-R03) --------------------------------------------------------------
    def owner_browser(self, phone='+250788300002'):
        b = client(self.app)
        b.phone = phone
        b.cookies.set('ke_session', self.known_token(phone))
        return b

    def paid_order(self, items=('m1',), restaurant='r1'):
        """A paid order for owner-1's restaurant, made through the customer screens."""
        c = self.browser()
        for item in items:
            self.add(c, item, restaurant) if restaurant == 'r1' else None
        r, _ = self.place(c)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.pay(c, oid)
        return oid

    def sections(self, text):
        """The board's sections as {'New': html, 'Preparing': html, 'Ready': html}."""
        marks = {name: text.find(f'{name} (') for name in ('New', 'Preparing', 'Ready')}
        self.assertTrue(all(i >= 0 for i in marks.values()), marks)
        order = sorted(marks, key=marks.get)
        out = {}
        for k, name in enumerate(order):
            end = marks[order[k + 1]] if k + 1 < len(order) else len(text)
            out[name] = text[marks[name]:end]
        return out

    def test_every_restaurant_screen_can_sign_out_and_sign_out_everywhere(self):
        owner = self.owner_browser()
        for path in ('/app/restaurant/orders', '/app/restaurant/menu', '/app/restaurant/payouts', '/app/restaurant/location'):
            page = owner.get(path).text
            with self.subTest(path):
                for action in ('/app/sign-out', '/app/sign-out-everywhere'):
                    self.assertIn(f'action="{action}"', page)
                self.assertIn('Sign out everywhere', page)

    def test_restaurant_pages_need_a_restaurant_sign_in(self):
        anon, cust = client(self.app), self.browser()
        gets = ('/app/restaurant/orders', '/app/restaurant/menu', '/app/restaurant/payouts', '/app/restaurant/location')
        posts = ('/app/restaurant/orders/x/accept', '/app/restaurant/orders/x/reject', '/app/restaurant/orders/x/preparing',
                 '/app/restaurant/orders/x/ready', '/app/restaurant/menu/x', '/app/restaurant/location')
        for path in gets:
            self.assertEqual((anon.get(path).status_code, anon.get(path).headers['location']), (303, '/app/sign-in'), path)
            self.assertEqual(cust.get(path).status_code, 403, path)
        for path in posts:
            r = anon.post(path, data={})
            self.assertIn(r.status_code, (303, 403), path)
            self.assertEqual(cust.post(path, data={}).status_code, 403, path)

    def test_signing_in_as_a_restaurant_lands_on_the_dashboard(self):
        b = client(self.app)
        phone = '+250788300003'
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/restaurant/dashboard'))
        self.assertEqual(b.get('/app/restaurant/dashboard').status_code, 200)
        self.assertEqual(b.get('/app/restaurant/orders').status_code, 200)
        self.assertEqual(self.browser().get('/app/').status_code, 200)  # customers still land on home

    def test_orders_board_empty_state_and_sections(self):
        owner = self.owner_browser('+250788300003')  # owner-2 has no orders
        r = owner.get('/app/restaurant/orders')
        self.assertEqual(r.status_code, 200)
        self.assertIn('No orders yet', r.text)
        for tab in ('Orders', 'Menu', 'Payouts', 'Location'):
            self.assertIn(tab, r.text)
        self.assertIn('http-equiv="refresh"', r.text)

    def test_a_paid_order_shows_under_new_with_the_commission_line_and_nothing_private(self):
        oid = self.paid_order(('m1', 'm3'))  # 4,500 + 6,500 = 11,000 food
        owner = self.owner_browser()
        new = self.sections(owner.get('/app/restaurant/orders').text)['New']
        new = next(card for card in new.split('<article') if oid[:8] in card)  # just this order's card
        for needle in ('2 items', fmt.rwf(11_000), 'Paid by mobile money', 'Commission', fmt.rwf(1_650),
                       'You receive', fmt.rwf(9_350), 'Accept', 'Reject', 'Isombe', 'Brochettes'):
            self.assertIn(needle, new)
        page = owner.get('/app/restaurant/orders').text
        for private in ('Blue gate', 'Pinned location', '+250788', 'customer', 'courier_pay', 'platform_take'):
            self.assertNotIn(private, page)

    def test_unpaid_and_other_restaurants_orders_are_not_on_the_board(self):
        c = self.browser()
        self.add(c, 'm1')
        r, _ = self.place(c)  # placed, payment pending, not paid
        unpaid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        owner1, owner2 = self.owner_browser(), self.owner_browser('+250788300003')
        self.assertNotIn(unpaid[:8], owner1.get('/app/restaurant/orders').text)
        self.pay(c, unpaid)
        self.assertIn(unpaid[:8], owner1.get('/app/restaurant/orders').text)
        self.assertNotIn(unpaid[:8], owner2.get('/app/restaurant/orders').text)

    def test_accept_prepare_ready_moves_the_order_across_the_board(self):
        oid = self.paid_order()
        owner = self.owner_browser()

        def where():
            page = owner.get('/app/restaurant/orders').text
            s = self.sections(page.split('id="col-completed"')[-2] if 'id="col-completed"' in page else page)
            return [name for name, html in s.items() if oid[:8] in html]

        self.assertEqual(where(), ['New'])
        for action, status, section in (('accept', 'accepted', 'Preparing'), ('preparing', 'preparing', 'Preparing'),
                                        ('ready', 'ready', 'Ready')):
            r = owner.post(f'/app/restaurant/orders/{oid}/{action}')
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/restaurant/orders'), action)
            self.assertEqual(self.one('SELECT status FROM orders WHERE id=:i', i=oid)[0], status)
            self.assertEqual(where(), [section], action)
        sections = self.sections(owner.get('/app/restaurant/orders').text)
        self.assertNotIn('Accept', sections['Ready'])
        courier = self.courier_token()
        self.api(courier, 'POST', f'/courier/offers/{oid}/accept', json={})
        self.api(courier, 'POST', f'/courier/orders/{oid}/picked-up', json={})
        self.assertIn('Picked up', self.sections(owner.get('/app/restaurant/orders').text)['Ready'])
        self.api(courier, 'POST', f'/courier/orders/{oid}/delivered', json={})
        self.assertEqual(where(), [])  # delivered orders leave the board

    def test_order_rows_name_the_dishes_and_match_on_the_dashboard_and_the_board(self):
        oid = self.paid_order(('m1', 'm3'))  # 11,000 food, 1,650 commission, 9,350 to the restaurant
        owner, courier = self.owner_browser(), self.courier_token()
        for action in ('accept', 'preparing', 'ready'):
            owner.post(f'/app/restaurant/orders/{oid}/{action}')
        for step in ('offers/{}/accept', 'orders/{}/picked-up', 'orders/{}/delivered'):
            self.api(courier, 'POST', '/courier/' + step.format(oid), json={})
        board = owner.get('/app/restaurant/orders').text
        self.assertNotIn('No orders yet', board)  # completed orders count as orders
        for page in (owner.get('/app/restaurant/dashboard').text, board.split('id="col-completed"')[1]):
            row = re.search(rf'(?s)<li class="list-row order-row">(?:(?!</li>).)*#{oid[:8]}.*?</li>', page).group(0)
            self.assertRegex(row, r'<span class="row-title">Isombe, Brochettes</span>')
            self.assertRegex(row, rf'#{oid[:8]} · \d\d [A-Z][a-z]{{2}}, \d\d:\d\d · 2 items')
            self.assertIn(fmt.rwf(9_350), row)
            self.assertIn('You receive', row)
            self.assertNotIn('Order #', row)

    def test_order_titles_shorten_long_orders(self):
        self.assertEqual(web_routes.order_title([{'name': 'Isombe'}]), 'Isombe')
        self.assertEqual(web_routes.order_title([{'name': 'A'}, {'name': 'B'}]), 'A, B')
        self.assertEqual(web_routes.order_title([{'name': n} for n in 'ABCD']), 'A, B + 2 more')
        self.assertEqual(web_routes.order_title([]), 'Order')

    def test_the_location_card_labels_the_area_picker(self):
        page = self.owner_browser().get('/app/restaurant/location').text
        self.assertRegex(page, r'<label for="area-r1">Or choose your area</label>')
        self.assertRegex(page, r'<select id="area-r1" name="area">')
        self.assertNotIn('style="width:auto"', page)

    def test_buttons_follow_the_state_machine(self):
        oid = self.paid_order()
        owner = self.owner_browser()
        text = owner.get('/app/restaurant/orders').text
        self.assertIn(f'/app/restaurant/orders/{oid}/accept', text)
        self.assertNotIn(f'/app/restaurant/orders/{oid}/ready', text)
        owner.post(f'/app/restaurant/orders/{oid}/accept')
        text = owner.get('/app/restaurant/orders').text
        self.assertIn(f'/app/restaurant/orders/{oid}/preparing', text)
        self.assertNotIn(f'/app/restaurant/orders/{oid}/accept', text)

    def test_reject_cancels_and_marks_the_refund(self):
        oid = self.paid_order()
        owner = self.owner_browser()
        self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/reject').status_code, 303)
        self.assertEqual(self.one('SELECT status, payment_status FROM orders WHERE id=:i', i=oid),
                         ('cancelled', 'refund_pending'))
        self.assertNotIn(oid[:8], owner.get('/app/restaurant/orders').text)

    def test_board_actions_refuse_illegal_and_foreign_orders(self):
        oid = self.paid_order()
        owner, other = self.owner_browser(), self.owner_browser('+250788300003')
        self.assertEqual(other.post(f'/app/restaurant/orders/{oid}/accept').status_code, 404)  # not theirs
        r = owner.post(f'/app/restaurant/orders/{oid}/ready')  # skips accept and preparing
        self.assertEqual(r.status_code, 409)
        self.assertIn('class="error"', r.text)
        owner.post(f'/app/restaurant/orders/{oid}/accept')
        self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/accept').status_code, 409)  # twice
        self.assertEqual(owner.post('/app/restaurant/orders/no-such-order/accept').status_code, 404)
        self.assertEqual(self.one('SELECT status FROM orders WHERE id=:i', i=oid)[0], 'accepted')

    def test_board_posts_from_another_site_are_refused(self):
        oid = self.paid_order()
        owner = self.owner_browser()
        r = owner.post(f'/app/restaurant/orders/{oid}/accept', headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.one('SELECT status FROM orders WHERE id=:i', i=oid)[0], 'placed')

    # --- R02 menu ---------------------------------------------------------------------------------------
    def dish(self, price=1000, available=True):
        """A fresh dish on owner-1's far restaurant r2, so customer-screen tests never see it."""
        type(self).n += 1
        item = f'rdish-{self.n}'
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf,available) "
                              "VALUES (:i,'r2',:n,:p,:a)"), {'i': item, 'n': f'Dish {self.n}', 'p': price, 'a': available})
        return item

    def test_menu_page_lists_only_my_dishes_including_sold_out(self):
        owner = self.owner_browser()
        r = owner.get('/app/restaurant/menu')
        self.assertEqual(r.status_code, 200)
        for needle in ('Isombe', fmt.rwf(4500), 'Fish', 'Sold out', 'Available', 'Burger', 'Imizi Kitchen',
                       'Far Away Grill'):
            self.assertIn(needle, r.text)
        self.assertNotIn('Other Dish', r.text)
        self.assertIn('Other Dish', self.owner_browser('+250788300003').get('/app/restaurant/menu').text)
        self.assertIn('Turning off availability hides the dish from customers at once.', r.text)

    def test_price_field_rules_come_from_the_menu_config(self):
        cfg = menu_service.load_menu_config()
        text = self.owner_browser().get('/app/restaurant/menu').text
        self.assertIn(f'step="{cfg.price_step_rwf}"', text)
        self.assertIn(f'min="{cfg.min_price_rwf}"', text)

    def test_price_field_rules_follow_a_different_config(self):
        custom = create_app(self.engine, self.auth, lambda: NOW, provider=self.provider, simulated_payments=True,
                            menu_cfg=menu_service.MenuConfig(price_step_rwf=250, min_price_rwf=750))
        owner = client(custom)
        owner.cookies.set('ke_session', self.known_token('+250788300002'))
        text = owner.get('/app/restaurant/menu').text
        self.assertIn('step="250"', text)
        self.assertIn('min="750"', text)

    def test_changing_a_price_shows_to_customers_at_once(self):
        item, owner = self.dish(1000), self.owner_browser()
        r = owner.post(f'/app/restaurant/menu/{item}', data={'price': '1300'})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/restaurant/menu'))
        with self.engine.begin() as c:
            self.assertEqual({m['id']: m['price_rwf'] for m in quoting.menu(c, 'r2')}[item], 1300)
        self.assertIn(fmt.rwf(1300), owner.get('/app/restaurant/menu').text)

    def test_marking_sold_out_and_back(self):
        item, owner = self.dish(), self.owner_browser()
        self.assertEqual(owner.post(f'/app/restaurant/menu/{item}', data={'available': 'false'}).status_code, 303)
        self.assertEqual(self.one('SELECT available FROM menu_items WHERE id=:i', i=item)[0], False)
        c = self.browser()
        self.assertEqual(self.add(c, item, 'r2').status_code, 409)  # the server refuses it, not only the screen
        self.assertEqual(owner.post(f'/app/restaurant/menu/{item}', data={'available': 'true'}).status_code, 303)
        self.assertEqual(self.one('SELECT available FROM menu_items WHERE id=:i', i=item)[0], True)

    def test_bad_menu_edits_show_an_error_and_change_nothing(self):
        item, owner = self.dish(1000), self.owner_browser()
        for label, data in {'below floor': {'price': '400'}, 'off the step': {'price': '1250'}, 'text': {'price': 'abc'},
                            'negative': {'price': '-100'}, 'decimal': {'price': '1.5'}, 'empty': {},
                            'bad flag': {'available': 'maybe'}, 'huge': {'price': '9' * 30},
                            'other digits': {'price': '٤٥٠٠'}, 'plus sign': {'price': '+4500'},
                            'spaces': {'price': ' 4500 '}}.items():
            with self.subTest(label):
                r = owner.post(f'/app/restaurant/menu/{item}', data=data)
                self.assertEqual(r.status_code, 400, r.text)
                self.assertIn('class="error"', r.text)
        self.assertEqual(tuple(self.one('SELECT price_rwf, available FROM menu_items WHERE id=:i', i=item)), (1000, True))

    def test_cannot_edit_someone_elses_dish(self):
        other = self.owner_browser('+250788300003')
        self.assertEqual(other.post('/app/restaurant/menu/m1', data={'price': '9000'}).status_code, 404)
        self.assertEqual(other.post('/app/restaurant/menu/nope', data={'price': '9000'}).status_code, 404)
        self.assertEqual(self.one("SELECT price_rwf FROM menu_items WHERE id='m1'")[0], 4500)

    # --- adding a dish ---------------------------------------------------------------------------------
    def new_dish_form(self, **change):
        type(self).n += 1
        form = {'restaurant_id': 'r2', 'name': f'Goat brochette {self.n}', 'price': '3500', 'category': 'Grill',
                'description': 'Charcoal grilled goat on a skewer.', 'ingredients': 'Goat, Onion, Pili pili'}
        form.update(change)
        return form

    def test_the_menu_page_has_an_add_dish_form_with_labels_and_price_rules(self):
        cfg = menu_service.load_menu_config()
        page = self.owner_browser().get('/app/restaurant/menu').text
        form = re.search(r'(?s)<form[^>]*action="/app/restaurant/menu/new".*?</form>', page).group(0)
        for field in ('name', 'price', 'category', 'description', 'ingredients'):
            self.assertRegex(form, rf'<label for="new-{field}"')
        self.assertRegex(form, r'<select[^>]*name="restaurant_id"')  # owner-1 has two restaurants to choose from
        self.assertRegex(form, rf'<input[^>]*name="price"[^>]*min="{cfg.min_price_rwf}"[^>]*max="{cfg.max_price_rwf}"'
                               rf'[^>]*step="{cfg.price_step_rwf}"')
        for required in ('name', 'price', 'category'):
            self.assertRegex(form, rf'<input[^>]*name="{required}"[^>]*required')
        self.assertIn('href="#add-dish"', page)  # the header button jumps to the form

    def test_one_restaurant_needs_no_restaurant_picker(self):
        page = self.owner_browser('+250788300003').get('/app/restaurant/menu').text
        form = re.search(r'(?s)<form[^>]*action="/app/restaurant/menu/new".*?</form>', page).group(0)
        self.assertNotIn('<select', form)
        self.assertRegex(form, r'<input type="hidden" name="restaurant_id" value="r9">')

    def test_the_owner_adds_a_dish_and_customers_can_order_it(self):
        owner, form = self.owner_browser(), self.new_dish_form()
        r = owner.post('/app/restaurant/menu/new', data=form)
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/restaurant/menu#menu-r2'))
        row = self.one('SELECT id, price_rwf, available, category, description, ingredients FROM menu_items '
                       'WHERE restaurant_id = :r AND name = :n', r='r2', n=form['name'])
        self.assertEqual(tuple(row[1:]), (3500, True, 'Grill', 'Charcoal grilled goat on a skewer.', 'Goat, Onion, Pili pili'))
        with self.engine.begin() as c:
            self.assertIn(row[0], {m['id'] for m in quoting.menu(c, 'r2')})
        self.assertIn(form['name'], owner.get('/app/restaurant/menu').text)
        event = self.one("SELECT actor_id, event, new_value FROM catalog_events WHERE subject_type = 'menu_item' "
                         "AND subject_id = :i", i=row[0])
        self.assertEqual(tuple(event), ('owner-1', 'item_added', f'{form["name"]} · 3500'))

    def test_a_bad_new_dish_shows_the_error_keeps_what_was_typed_and_adds_nothing(self):
        owner = self.owner_browser()
        bad = {'no name': {'name': '  '}, 'one letter': {'name': 'x'}, 'long name': {'name': 'x' * 61},
               'control': {'name': 'Bad\x07name'}, 'no price': {'price': ''}, 'below floor': {'price': '400'},
               'off step': {'price': '1250'}, 'over ceiling': {'price': '2000000'}, 'text price': {'price': 'abc'},
               'huge price': {'price': '9' * 30}, 'no category': {'category': ''},
               'long description': {'description': 'x' * 401}, 'too many ingredients': {'ingredients': ','.join('abcdefghijklm')},
               'duplicate': {'name': 'burger'}}  # r2 already has "Burger", in any case
        for label, change in bad.items():
            with self.subTest(label):
                form = self.new_dish_form(**change)
                r = owner.post('/app/restaurant/menu/new', data=form)
                self.assertEqual(r.status_code, 400, label)
                self.assertIn('class="error"', r.text)
                self.assertIn('<details class="add-dish" id="add-dish" open>', r.text)  # the form stays open
                kept = 'Charcoal grilled goat on a skewer.' if label != 'long description' else 'value="Grill"'
                self.assertIn(kept, r.text)  # what was typed is kept
                self.assertEqual(self.one("SELECT count(*) FROM menu_items WHERE restaurant_id = 'r2' "
                                          "AND lower(name) = lower(:n)", n=form['name'])[0], 1 if label == 'duplicate' else 0)

    def test_nobody_adds_a_dish_to_someone_elses_restaurant(self):
        other, cust = self.owner_browser('+250788300003'), self.browser()
        form = self.new_dish_form()
        self.assertEqual(other.post('/app/restaurant/menu/new', data=form).status_code, 404)
        self.assertEqual(other.post('/app/restaurant/menu/new', data=self.new_dish_form(restaurant_id='nope')).status_code, 404)
        self.assertEqual(cust.post('/app/restaurant/menu/new', data=form).status_code, 403)
        self.assertEqual(self.one("SELECT count(*) FROM menu_items WHERE name = :n", n=form['name'])[0], 0)

    def test_the_api_adds_a_dish_with_the_same_rules(self):
        token = self.known_token('+250788300002')
        type(self).n += 1
        name = f'Api dish {self.n}'
        body = {'restaurant_id': 'r2', 'name': name, 'price_rwf': 4000, 'category': 'Grill',
                'description': '', 'ingredients': ['Beef', 'Salt']}
        r = self.api(token, 'POST', '/restaurant/menu', json=body)
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual({k: r.json()[k] for k in ('name', 'price_rwf', 'available', 'category')},
                         {'name': name, 'price_rwf': 4000, 'available': True, 'category': 'Grill'})
        self.assertEqual(self.api(token, 'POST', '/restaurant/menu', json={**body, 'price_rwf': 4000.5}).status_code, 422)
        self.assertEqual(self.api(token, 'POST', '/restaurant/menu', json={**body, 'name': f'{name} 2', 'price_rwf': 3}).status_code, 400)
        self.assertEqual(self.api(token, 'POST', '/restaurant/menu', json={**body, 'restaurant_id': 'r9'}).status_code, 404)
        cust = self.api_token('+250788300099')
        self.assertEqual(self.api(cust, 'POST', '/restaurant/menu', json={**body, 'name': f'{name} 3'}).status_code, 403)

    def test_the_menu_explains_availability_once_and_uses_a_real_switch(self):
        page = self.owner_browser().get('/app/restaurant/menu').text
        self.assertEqual(page.count('Turning off availability hides the dish from customers at once.'), 1)
        self.assertRegex(page, r'<button class="toggle is-on" type="submit" role="switch" aria-checked="true" '
                               r'aria-label="Isombe available to order">Available to order')
        self.assertRegex(page, r'<button class="toggle" type="submit" role="switch" aria-checked="false" '
                               r'aria-label="Fish available to order">Available to order')
        self.assertNotIn('Mark sold out', page)

    # --- R03 payouts --------------------------------------------------------------------------------------
    def test_payouts_totals_match_delivered_orders_only(self):
        a, b = self.paid_order(('m1',)), self.paid_order(('m3',))
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status='delivered' WHERE id = :a"), {'a': a})
        owner = self.owner_browser()
        text = owner.get('/app/restaurant/payouts').text
        self.assertIn(a[:8], text)
        self.assertNotIn(b[:8], text)  # still in progress: not earned yet
        with self.engine.connect() as c:
            food, commission = c.execute(sa.text(
                "SELECT COALESCE(SUM(o.subtotal_rwf),0), COALESCE(SUM(o.commission_rwf),0) FROM orders o "
                "JOIN restaurants r ON r.id=o.restaurant_id WHERE r.owner_id='owner-1' AND o.status='delivered'")).one()
        for needle in ('Food sales', fmt.rwf(food), 'Commission', fmt.rwf(commission), 'You receive',
                       fmt.rwf(food - commission)):
            self.assertIn(needle, text)
        self.assertNotIn(a[:8], self.owner_browser('+250788300003').get('/app/restaurant/payouts').text)

    def test_payouts_with_nothing_delivered(self):
        text = self.owner_browser('+250788300003').get('/app/restaurant/payouts').text
        self.assertIn('0 RWF', text)
        self.assertIn('No delivered orders yet', text)

    # --- location ------------------------------------------------------------------------------------------
    def test_location_page_and_setting_it(self):
        owner = self.owner_browser('+250788300003')
        r = owner.get('/app/restaurant/location')
        self.assertEqual(r.status_code, 200)
        self.assertIn('Other Place', r.text)
        self.assertIn('Not set', r.text)
        for area in load_web_config().areas:
            self.assertIn(area.name, r.text)
        self.assertIn('Use my current location', r.text)
        try:
            r = owner.post('/app/restaurant/location', data={'restaurant_id': 'r9', 'area': '0'})
            self.assertEqual((r.status_code, r.headers['location']), (303, '/app/restaurant/location'))
            first = load_web_config().areas[0]
            self.assertEqual(tuple(self.one("SELECT lat, lng FROM restaurants WHERE id='r9'")), (first.lat, first.lng))
            self.assertIn('Location set', owner.get('/app/restaurant/location').text)
            r = owner.post('/app/restaurant/location', data={'restaurant_id': 'r9', 'lat': '-1.95', 'lng': '30.1'})
            self.assertEqual(r.status_code, 303)
            self.assertEqual(tuple(self.one("SELECT lat, lng FROM restaurants WHERE id='r9'")), (-1.95, 30.1))
        finally:
            with self.engine.begin() as c:
                c.execute(sa.text("UPDATE restaurants SET lat=NULL, lng=NULL WHERE id='r9'"))

    def test_bad_or_foreign_locations_are_refused(self):
        owner = self.owner_browser('+250788300003')
        for label, data in {'bad latitude': {'restaurant_id': 'r9', 'lat': '95', 'lng': '30'},
                            'nan': {'restaurant_id': 'r9', 'lat': 'nan', 'lng': '30'},
                            'unknown area': {'restaurant_id': 'r9', 'area': '99'},
                            'nothing': {'restaurant_id': 'r9'}}.items():
            with self.subTest(label):
                r = owner.post('/app/restaurant/location', data=data)
                self.assertEqual(r.status_code, 400)
                self.assertIn('class="error"', r.text)
        self.assertEqual(owner.post('/app/restaurant/location', data={'restaurant_id': 'r1', 'area': '0'}).status_code, 404)
        self.assertEqual(owner.post('/app/restaurant/location', data={'restaurant_id': 'nope', 'area': '0'}).status_code, 404)
        self.assertIsNone(self.one("SELECT lat FROM restaurants WHERE id='r9'")[0])

    # --- courier screens (boards K01 to K07) -------------------------------------------------------------
    def courier_browser(self, approve=True, located=True):
        """A signed-in courier's browser. approve=False gives a customer who has not been approved yet;
        located=False an online courier whose phone has not reported a position."""
        if approve:
            token = self.courier_token(located)
        else:
            token = self.api_token(self.phone())
        b = client(self.app)
        b.token = token
        b.uid = self.api(token, 'GET', '/me').json()['id']
        b.cookies.set('ke_session', token)
        return b

    def ready_order(self, tip='0'):
        """A paid order that the kitchen has marked ready, so it is on offer to couriers."""
        c = self.browser()
        self.add(c, 'm1')
        r, _ = self.place(c, tip=tip)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.pay(c, oid)
        owner = self.owner_browser()
        for action in ('accept', 'preparing', 'ready'):
            self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/{action}').status_code, 303)
        return oid

    def deliver(self, courier, oid, hours_ago=0):
        """Run an order through the courier screens to delivered; the delivered time is set `hours_ago` back."""
        self.assertEqual(courier.post(f'/app/courier/offers/{oid}/accept').status_code, 303)
        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/picked-up').status_code, 303)
        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/delivered').status_code, 303)
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))  # audit rows are append-only
            c.execute(sa.text("UPDATE order_events SET created_at = :t WHERE order_id = :o AND event = 'delivered'"),
                      {'t': NOW - timedelta(hours=hours_ago), 'o': oid})

    def earned(self, oid):
        pay, tip = self.one('SELECT courier_pay_rwf, tip_rwf FROM orders WHERE id=:i', i=oid)
        return pay + tip

    def test_courier_pages_need_the_right_sign_in(self):
        anon, cust, shop, courier = client(self.app), self.browser(), self.owner_browser(), self.courier_browser()
        only_couriers = ('/app/courier/offers', '/app/courier/earnings', '/app/courier/profile', '/app/courier/orders/x')
        for path in only_couriers + ('/app/courier/apply',):
            self.assertEqual((anon.get(path).status_code, anon.get(path).headers['location']), (303, '/app/sign-in'), path)
            self.assertEqual(shop.get(path).status_code, 403, path)
        for path in only_couriers:
            self.assertEqual(cust.get(path).status_code, 403, path)
        self.assertEqual(cust.get('/app/courier/apply').status_code, 200)
        self.assertEqual(courier.get('/app/courier/apply').status_code, 200)  # shows the approved status
        posts = ('/app/courier/offers/x/accept', '/app/courier/orders/x/picked-up', '/app/courier/orders/x/delivered')
        for path in posts:
            self.assertIn(anon.post(path, data={}).status_code, (303, 403), path)
            self.assertEqual(cust.post(path, data={}).status_code, 403, path)
            self.assertEqual(shop.post(path, data={}).status_code, 403, path)
        self.assertEqual(courier.post('/app/courier/apply', data={}).status_code, 403)  # approved already
        self.assertEqual(shop.post('/app/courier/apply', data={}).status_code, 403)

    def test_signing_in_as_a_courier_lands_on_the_offers_page(self):
        courier = self.courier_browser()
        phone = self.one('SELECT phone FROM users WHERE id=:i', i=courier.uid)[0]
        b = client(self.app)
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/courier/offers'))

    # K01: sign-up
    APPLY = {'full_name': 'Jean Claude', 'vehicle': 'motorbike', 'payout_phone': '0788123456'}

    def photos(self, *kinds, data=PNG, name='photo.png'):
        return {f'doc_{kind}': (name, data, 'application/octet-stream') for kind in kinds}

    def apply(self, b, files=None, headers=None, **fields):
        """Fills in and sends the sign-up form: all three photos unless `files` says otherwise."""
        files = self.photos('id', 'selfie', 'licence') if files is None else files
        return b.post('/app/courier/apply', data={**self.APPLY, **fields}, files=files, headers=headers or {})

    def test_the_sign_up_form_asks_for_what_the_backend_needs(self):
        r = self.courier_browser(approve=False).get('/app/courier/apply')
        self.assertEqual(r.status_code, 200)
        for needle in ('name="full_name"', 'name="vehicle"', 'name="payout_phone"', 'name="doc_id"',
                       'name="doc_licence"', 'name="doc_selfie"', 'motorbike', 'bicycle', 'on foot',
                       'You work for yourself', 'we do not employ couriers', 'enctype="multipart/form-data"'):
            self.assertIn(needle, r.text)
        self.assertEqual(len(re.findall(r'<input[^>]*type="file"', r.text)), 3)
        self.assertNotIn('reference', r.text.lower())  # photos are uploaded now, not typed in
        self.assertNotIn('Pending', r.text)

    def test_the_sign_up_form_is_split_into_about_you_and_photos_and_ends_in_a_pill(self):
        page = self.courier_browser(approve=False).get('/app/courier/apply').text
        about = page.index('<h3>About you</h3>')
        photos = page.index('<h3>Photos</h3>')
        self.assertLess(about, photos)
        self.assertEqual(len(re.findall(r'<div class="card form-card stack">', page)), 2)
        for name in ('full_name', 'vehicle', 'payout_phone'):
            self.assertLess(about, page.index(f'name="{name}"'))
            self.assertLess(page.index(f'name="{name}"'), photos)
        for name in ('doc_id', 'doc_selfie', 'doc_licence'):
            self.assertGreater(page.index(f'name="{name}"'), photos)
        self.assertRegex(page, r'<button class="btn btn-pill" type="submit">Send application</button>')

    def test_the_application_status_cards_are_status_cards_with_pill_actions(self):
        b = self.courier_browser(approve=False)
        self.apply(b)
        pending = b.get('/app/courier/apply').text
        self.assertRegex(pending, r'<div class="card status-card">\s*<span class="caption">Application status</span>\s*<p class="strong">Your application is being reviewed</p>')
        self.assertNotIn('form-card', pending)  # no form while it is being reviewed
        approved = self.courier_browser().get('/app/courier/apply').text
        self.assertRegex(approved, r'<div class="card status-card">\s*<span class="caption">Application status</span>\s*<p class="strong">You are approved</p>')
        self.assertRegex(approved, r'<a class="btn btn-pill" href="/app/courier/offers">See orders</a>')

    def test_applying_creates_a_pending_application_and_shows_its_status(self):
        b = self.courier_browser(approve=False)
        r = self.apply(b)
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/courier/apply'))
        self.assertEqual(self.one('SELECT status, vehicle, full_name FROM couriers WHERE user_id=:i', i=b.uid),
                         ('pending', 'motorbike', 'Jean Claude'))
        self.assertEqual(self.one('SELECT count(*) FROM courier_documents WHERE courier_id=:i', i=b.uid)[0], 3)
        self.assertEqual(self.one("SELECT count(*) FROM courier_documents WHERE courier_id=:i AND file_ref LIKE 'upload:%'",
                                  i=b.uid)[0], 3)
        self.assertEqual(self.one('SELECT count(*) FROM uploaded_files WHERE owner_id=:i', i=b.uid)[0], 3)
        page = b.get('/app/courier/apply').text
        self.assertIn('Your application is being reviewed', page)
        self.assertNotIn('name="full_name"', page)  # no second form while one is pending
        self.assertEqual(self.apply(b).status_code, 409)

    def test_a_bicycle_application_needs_no_licence(self):
        b = self.courier_browser(approve=False)
        r = self.apply(b, files=self.photos('id', 'selfie'), vehicle='bicycle')
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(self.one('SELECT count(*) FROM courier_documents WHERE courier_id=:i', i=b.uid)[0], 2)

    def test_a_licence_sent_with_a_bicycle_application_is_ignored_and_not_stored(self):
        b = self.courier_browser(approve=False)
        self.assertEqual(self.apply(b, vehicle='bicycle').status_code, 303)  # all three photos sent
        self.assertEqual(self.one('SELECT count(*) FROM courier_documents WHERE courier_id=:i', i=b.uid)[0], 2)
        self.assertEqual(self.one('SELECT count(*) FROM uploaded_files WHERE owner_id=:i', i=b.uid)[0], 2)

    def test_bad_applications_show_an_error_and_store_nothing(self):
        b = self.courier_browser(approve=False)
        cases = {'short name': ({'full_name': 'J'}, ('id', 'selfie', 'licence')),
                 'no vehicle': ({'vehicle': ''}, ('id', 'selfie', 'licence')),
                 'car': ({'vehicle': 'car'}, ('id', 'selfie', 'licence')),
                 'bad phone': ({'payout_phone': '123'}, ('id', 'selfie', 'licence')),
                 'no id photo': ({}, ('selfie', 'licence')), 'no selfie': ({}, ('id', 'licence')),
                 'motorbike without licence': ({}, ('id', 'selfie')), 'no photos at all': ({}, ('licence',))}
        for label, (change, kinds) in cases.items():
            with self.subTest(label):
                r = self.apply(b, files=self.photos(*kinds), **change)
                self.assertEqual(r.status_code, 400, r.text)
                self.assertIn('class="error"', r.text)
                self.assertIn('name="full_name"', r.text)
        self.assertEqual(self.one('SELECT count(*) FROM couriers WHERE user_id=:i', i=b.uid)[0], 0)
        self.assertEqual(self.one('SELECT count(*) FROM uploaded_files WHERE owner_id=:i', i=b.uid)[0], 0)

    def test_a_file_box_left_empty_is_asked_for_not_treated_as_a_bad_photo(self):
        b = self.courier_browser(approve=False)
        files = {**self.photos('selfie', 'licence'), 'doc_id': ('', b'', 'application/octet-stream')}  # what a browser sends
        r = self.apply(b, files=files)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('Add a photo of your national ID', r.text)

    def test_files_that_are_not_photos_are_refused_naming_the_field_and_nothing_is_kept(self):
        b = self.courier_browser(approve=False)
        for label, data, name in (('a web page named .png', b'<html><script>alert(1)</script></html>', 'id.png'),
                                  ('a pdf', b'%PDF-1.4 hello', 'id.pdf')):
            with self.subTest(label):
                files = {**self.photos('selfie', 'licence'), **self.photos('id', data=data, name=name)}
                r = self.apply(b, files=files)
                self.assertEqual(r.status_code, 415, r.text)
                self.assertIn('National ID photo', r.text)
                self.assertIn('Send a photo as JPEG, PNG or WebP', r.text)
                self.assertIn('class="error"', r.text)
        self.assertEqual(self.one('SELECT count(*) FROM uploaded_files WHERE owner_id=:i', i=b.uid)[0], 0)
        self.assertEqual(self.one('SELECT count(*) FROM couriers WHERE user_id=:i', i=b.uid)[0], 0)
        ok = {**self.photos('id', 'licence'), **self.photos('selfie', data=JPEG, name='me.jpeg')}
        self.assertEqual(self.apply(b, files=ok).status_code, 303)

    def test_a_photo_over_the_limit_gets_a_friendly_page_not_raw_json(self):
        from app.documents import DocumentsConfig
        small = create_app(self.engine, self.auth, lambda: NOW, provider=self.provider,
                           documents_cfg=DocumentsConfig(1000, 12, ('image/png',)))
        b = client(small)
        b.cookies.set('ke_session', self.api_token(self.phone()))
        big = PNG + bytes(2000)
        r = self.apply(b, files=self.photos('id', 'selfie', 'licence', data=big))  # over the size, under the header cap
        self.assertEqual(r.status_code, 413, r.text)
        self.assertIn('too large', r.text.lower())
        self.assertIn('1 KB', r.text)  # the limit, in plain units
        self.assertIn('National ID photo', r.text)
        self.assertIn('class="error"', r.text)
        huge = self.apply(b, files=self.photos('id', 'selfie', 'licence', data=PNG + bytes(200_000)))
        self.assertEqual(huge.status_code, 413)
        self.assertTrue(huge.headers['content-type'].startswith('text/html'), huge.headers['content-type'])
        self.assertIn('too large to send', huge.text.lower())  # the header guard's page
        self.assertIn('1 KB each', huge.text)

    def test_a_rejected_applicant_sees_the_reason_and_can_apply_again(self):
        b = self.courier_browser(approve=False)
        self.assertEqual(self.apply(b).status_code, 303)
        admin = self.api_token('+250788300001')
        r = self.api(admin, 'POST', f'/admin/couriers/{b.uid}/reject', json={'reason': 'ID photo is blurry'})
        self.assertEqual(r.status_code, 200, r.text)
        page = b.get('/app/courier/apply').text
        for needle in ('not approved', 'ID photo is blurry', 'name="full_name"'):
            self.assertIn(needle, page)
        self.assertEqual(self.apply(b).status_code, 303)
        self.assertEqual(self.one('SELECT status FROM couriers WHERE user_id=:i', i=b.uid)[0], 'pending')

    def test_an_approved_courier_sees_the_approved_status_and_a_way_to_the_offers(self):
        page = self.courier_browser().get('/app/courier/apply').text
        self.assertIn('You are approved', page)
        self.assertIn('/app/courier/offers', page)
        self.assertNotIn('name="full_name"', page)

    def test_customers_find_the_sign_up_from_the_more_page(self):
        self.assertIn('/app/courier/apply', self.browser().get('/app/more').text)

    def test_sign_up_posts_from_another_site_are_refused(self):
        b = self.courier_browser(approve=False)
        r = self.apply(b, headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.one('SELECT count(*) FROM couriers WHERE user_id=:i', i=b.uid)[0], 0)

    # K02, K03: offers
    def offer_card(self, text, oid):
        return next(card for card in text.split('<article') if oid[:8] in card)

    def test_offers_show_the_pay_before_accepting_and_nothing_private(self):
        oid = self.ready_order(tip='500')
        courier = self.courier_browser()
        r = courier.get('/app/courier/offers')
        self.assertEqual(r.status_code, 200)
        card = self.offer_card(r.text, oid)
        pay, tip, metres = self.one('SELECT courier_pay_rwf, tip_rwf, distance_m FROM orders WHERE id=:i', i=oid)
        for needle in ('Imizi Kitchen', 'You earn', fmt.rwf(pay + tip), fmt.km(metres), 'Mobile money', 'No cash to collect',
                       'Accept', f'/app/courier/offers/{oid}/accept'):
            self.assertIn(needle, card)
        for private in ('Blue gate', 'Pinned location', '+250788', 'Isombe', fmt.rwf(4_500), 'commission'):
            self.assertNotIn(private, r.text)
        self.assertIn('You see your pay before you accept', r.text)
        self.assertIn('The full address appears after you accept.', card)
        self.assertIn('http-equiv="refresh"', r.text)

    def test_only_ready_unclaimed_orders_are_offered(self):
        c = self.browser()
        self.add(c, 'm1')
        r, _ = self.place(c)
        unpaid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        accepted = self.paid_order()
        self.owner_browser().post(f'/app/restaurant/orders/{accepted}/accept')
        ready, claimed = self.ready_order(), self.ready_order()
        courier = self.courier_browser()
        self.assertEqual(courier.post(f'/app/courier/offers/{claimed}/accept').status_code, 303)
        other = self.courier_browser().get('/app/courier/offers').text
        for oid in (unpaid, accepted, claimed):
            self.assertNotIn(oid[:8], other)
        self.assertIn(ready[:8], other)

    def test_the_offers_page_has_an_online_switch_that_hides_offers_when_off(self):
        courier = self.courier_browser()
        oid = self.ready_order()
        page = courier.get('/app/courier/offers').text
        self.assertIn(oid[:8], page)
        self.assertRegex(page, r'data-online="yes"[^>]*>Online<')
        self.assertIn('aria-pressed="true"', page)
        self.assertNotIn('You are offline', page)
        self.assertIn('name="online" value="off"', page)  # the switch asks for the opposite of now
        r = courier.post('/app/courier/online', data={'online': 'off'})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/courier/offers'))
        page = courier.get('/app/courier/offers').text
        self.assertNotIn(oid[:8], page)
        self.assertIn('You are offline', page)
        self.assertIn('Offline never costs you anything', page)
        self.assertRegex(page, r'data-online="no"[^>]*>Offline<')
        self.assertIn('aria-pressed="false"', page)
        self.assertIn('name="online" value="on"', page)
        self.assertNotIn('No orders waiting', page)  # that line is for a courier who is online
        self.assertEqual(courier.post(f'/app/courier/offers/{oid}/accept').status_code, 409)
        refused = courier.post(f'/app/courier/offers/{oid}/accept').text
        self.assertIn('Go online to take an order', refused)
        self.assertNotIn('already taken', refused)
        courier.post('/app/courier/online', data={'online': 'on'})
        self.share_position(courier.token)
        self.assertIn(oid[:8], courier.get('/app/courier/offers').text)

    def test_the_online_switch_refuses_nonsense_other_sites_and_the_suspended(self):
        courier = self.courier_browser()
        for bad in ('', 'yes', 'ON'):
            self.assertEqual(courier.post('/app/courier/online', data={'online': bad}).status_code, 400, bad)
        self.assertEqual(courier.post('/app/courier/online', data={'online': 'off'},
                                      headers={'Origin': 'https://evil.example'}).status_code, 403)
        self.assertEqual(self.one('SELECT online FROM couriers WHERE user_id=:i', i=courier.uid)[0], True)
        self.assertEqual(self.browser().post('/app/courier/online', data={'online': 'on'}).status_code, 403)
        admin = self.api_token('+250788300001')
        self.assertEqual(self.api(admin, 'POST', f'/admin/couriers/{courier.uid}/suspend',
                                  json={'reason': 'checking'}).status_code, 200)
        self.assertEqual(courier.post('/app/courier/online', data={'online': 'on'}).status_code, 403)

    def test_offers_empty_state_for_a_courier_with_nothing_waiting(self):
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status = 'cancelled' WHERE status = 'ready' AND courier_id IS NULL"))
        r = self.courier_browser().get('/app/courier/offers')
        self.assertIn('No orders waiting', r.text)
        for tab in ('Offers', 'Earnings', 'Profile'):
            self.assertIn(tab, r.text)

    def test_a_courier_who_is_not_approved_or_is_suspended_cannot_see_offers(self):
        courier = self.courier_browser()
        admin = self.api_token('+250788300001')
        self.assertEqual(self.api(admin, 'POST', f'/admin/couriers/{courier.uid}/suspend',
                                  json={'reason': 'complaints'}).status_code, 200)
        r = courier.get('/app/courier/offers')
        self.assertEqual(r.status_code, 403)
        self.assertIn('suspended', r.text)
        oid = self.ready_order()
        self.assertEqual(courier.post(f'/app/courier/offers/{oid}/accept').status_code, 403)
        self.assertIsNone(self.one('SELECT courier_id FROM orders WHERE id=:i', i=oid)[0])

    def test_accepting_assigns_the_order_to_exactly_one_courier(self):
        oid = self.ready_order()
        first, second = self.courier_browser(), self.courier_browser()
        r = first.post(f'/app/courier/offers/{oid}/accept')
        self.assertEqual((r.status_code, r.headers['location']), (303, f'/app/courier/orders/{oid}'))
        self.assertEqual(self.one('SELECT courier_id FROM orders WHERE id=:i', i=oid)[0], first.uid)
        late = second.post(f'/app/courier/offers/{oid}/accept')
        self.assertEqual(late.status_code, 409)
        self.assertIn('already taken', late.text)
        self.assertIn('class="error"', late.text)
        self.assertEqual(self.one('SELECT courier_id FROM orders WHERE id=:i', i=oid)[0], first.uid)
        self.assertEqual(second.post('/app/courier/offers/no-such-order/accept').status_code, 409)

    def test_a_busy_courier_is_told_to_finish_the_current_delivery_first(self):
        first, second = self.ready_order(), self.ready_order()
        courier = self.courier_browser()
        courier.post(f'/app/courier/offers/{first}/accept')
        r = courier.post(f'/app/courier/offers/{second}/accept')
        self.assertEqual(r.status_code, 409)
        self.assertIn('Finish your current delivery', r.text)
        self.assertNotIn('already taken', r.text)
        self.assertIsNone(self.one('SELECT courier_id FROM orders WHERE id=:i', i=second)[0])
        courier.post(f'/app/courier/orders/{first}/picked-up')
        courier.post(f'/app/courier/orders/{first}/delivered')
        self.assertEqual(courier.post(f'/app/courier/offers/{second}/accept').status_code, 303)

    def test_a_courier_with_a_delivery_in_progress_sees_it_on_the_offers_page(self):
        oid = self.ready_order()
        courier = self.courier_browser()
        courier.post(f'/app/courier/offers/{oid}/accept')
        page = courier.get('/app/courier/offers').text
        self.assertIn('Your current delivery', page)
        self.assertIn(f'/app/courier/orders/{oid}', page)
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        courier.post(f'/app/courier/orders/{oid}/delivered')
        self.assertNotIn('Your current delivery', courier.get('/app/courier/offers').text)

    def test_offers_page_cards_have_a_status_card_a_tile_an_earn_block_and_a_pill(self):
        courier = self.courier_browser()
        oid = self.ready_order(tip='500')
        page = courier.get('/app/courier/offers').text
        self.assertRegex(page, r'<button class="status-pill is-on" type="submit" aria-pressed="true" aria-label="Your status: online\. Go offline" data-online="yes">Online<span class="dot on" aria-hidden="true"></span></button>')
        offer = re.search(r'<article class="card stack offer">.*?</article>', page, re.S).group(0)
        self.assertIn('<span class="dish-art" aria-hidden="true">I</span>', offer)
        self.assertRegex(offer, r'<div class="earn">\s*<span><span class="caption">You earn</span><span class="stat">[\d,]+ RWF</span></span>')
        self.assertRegex(offer, r'<button class="btn btn-pill" type="submit">Accept</button>')
        courier.post('/app/courier/online', data={'online': 'off'})
        off = courier.get('/app/courier/offers').text
        self.assertIn('<span class="dot off" aria-hidden="true"></span>', off)
        self.assertNotIn('class="dot on"', off)

    def test_the_current_delivery_card_has_a_tile_and_says_collect_or_deliver(self):
        courier = self.courier_browser()
        oid = self.ready_order()
        courier.post(f'/app/courier/offers/{oid}/accept')
        page = courier.get('/app/courier/offers').text
        card = re.search(rf'<a class="card active-card" href="/app/courier/orders/{oid}">.*?</a>', page, re.S).group(0)
        self.assertIn('<span class="dish-art" aria-hidden="true">I</span>', card)
        self.assertRegex(card, r'<span class="badge badge-live">Collect</span>')

    def test_the_delivery_screens_show_the_step_and_end_in_pill_buttons(self):
        oid = self.ready_order()
        courier = self.courier_browser()
        courier.post(f'/app/courier/offers/{oid}/accept')
        one = courier.get(f'/app/courier/orders/{oid}').text
        self.assertRegex(one, r'<span class="caption">Step 1 of 2</span>\s*<h2>Collect at Imizi Kitchen</h2>')
        self.assertRegex(one, r'<button class="btn btn-pill btn-lime" type="submit"><svg.*?</svg>Picked up</button>')
        self.assertRegex(one, r'<div class="card earn">\s*<span><span class="caption">You earn</span>')
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        two = courier.get(f'/app/courier/orders/{oid}').text
        self.assertRegex(two, r'<span class="caption">Step 2 of 2</span>\s*<h2>Deliver to the customer</h2>')
        self.assertRegex(two, r'<button class="btn btn-pill btn-lime" type="submit"><svg.*?</svg>Mark delivered</button>')
        courier.post(f'/app/courier/orders/{oid}/delivered')
        three = courier.get(f'/app/courier/orders/{oid}').text
        self.assertNotIn('Step ', three)
        self.assertRegex(three, r'<a class="btn btn-pill" href="/app/courier/offers">Back to orders</a>')

    # K04, K05: the delivery steps
    def test_pickup_step_shows_the_restaurant_and_hides_the_address(self):
        oid = self.ready_order()
        courier = self.courier_browser()
        courier.post(f'/app/courier/offers/{oid}/accept')
        r = courier.get(f'/app/courier/orders/{oid}')
        self.assertEqual(r.status_code, 200)
        for needle in ('Collect at Imizi Kitchen', f'#{oid[:8]}', 'Check the bag holds all of this', 'Picked up',
                       f'/app/courier/orders/{oid}/picked-up'):
            self.assertIn(needle, r.text)
        for hidden in ('Blue gate', 'Mark delivered', fmt.rwf(4_500)):
            self.assertNotIn(hidden, r.text)

    def test_dropoff_step_shows_the_address_after_pickup(self):
        oid = self.ready_order()
        courier = self.courier_browser()
        courier.post(f'/app/courier/offers/{oid}/accept')
        r = courier.post(f'/app/courier/orders/{oid}/picked-up')
        self.assertEqual((r.status_code, r.headers['location']), (303, f'/app/courier/orders/{oid}'))
        self.assertEqual(self.one('SELECT status FROM orders WHERE id=:i', i=oid)[0], 'picked_up')
        page = courier.get(f'/app/courier/orders/{oid}').text
        for needle in ('Blue gate near the pharmacy', 'Mark delivered', f'/app/courier/orders/{oid}/delivered',
                       'No cash to collect'):
            self.assertIn(needle, page)
        for hidden in ('Picked up', fmt.rwf(4_500), '+250788'):
            self.assertNotIn(hidden, page)

    def test_delivering_finishes_the_order_and_shows_what_was_earned(self):
        oid = self.ready_order(tip='1000')
        courier = self.courier_browser()
        self.deliver(courier, oid)
        self.assertEqual(self.one('SELECT status FROM orders WHERE id=:i', i=oid)[0], 'delivered')
        page = courier.get(f'/app/courier/orders/{oid}').text
        self.assertIn('Delivered', page)
        self.assertIn(fmt.rwf(self.earned(oid)), page)
        self.assertNotIn('Mark delivered', page)
        self.assertIn('/app/courier/offers', page)

    def test_steps_cannot_be_skipped_or_taken_by_the_wrong_courier(self):
        oid = self.ready_order()
        courier, other = self.courier_browser(), self.courier_browser()
        courier.post(f'/app/courier/offers/{oid}/accept')
        skip = courier.post(f'/app/courier/orders/{oid}/delivered')  # not picked up yet
        self.assertEqual(skip.status_code, 409)
        self.assertIn('class="error"', skip.text)
        for method, path in (('get', f'/app/courier/orders/{oid}'), ('post', f'/app/courier/orders/{oid}/picked-up'),
                             ('post', f'/app/courier/orders/{oid}/delivered')):
            self.assertEqual(getattr(other, method)(path).status_code, 404, path)
        self.assertEqual(courier.get('/app/courier/orders/no-such-order').status_code, 404)
        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/picked-up').status_code, 303)
        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/picked-up').status_code, 409)  # twice
        self.assertEqual(self.one('SELECT status FROM orders WHERE id=:i', i=oid)[0], 'picked_up')

    def test_courier_posts_from_another_site_are_refused(self):
        oid = self.ready_order()
        courier = self.courier_browser()
        evil = {'Origin': 'https://evil.example'}
        self.assertEqual(courier.post(f'/app/courier/offers/{oid}/accept', headers=evil).status_code, 403)
        self.assertIsNone(self.one('SELECT courier_id FROM orders WHERE id=:i', i=oid)[0])
        courier.post(f'/app/courier/offers/{oid}/accept')
        self.assertEqual(courier.post(f'/app/courier/orders/{oid}/picked-up', headers=evil).status_code, 403)
        self.assertEqual(self.one('SELECT status FROM orders WHERE id=:i', i=oid)[0], 'ready')

    # K06: earnings
    def test_earnings_page_with_nothing_delivered(self):
        r = self.courier_browser().get('/app/courier/earnings')
        self.assertEqual(r.status_code, 200)
        self.assertIn('No deliveries yet', r.text)
        self.assertIn(fmt.rwf(0), r.text)

    def test_earnings_page_has_a_big_today_card_two_smaller_ones_and_a_tile_per_delivery(self):
        courier = self.courier_browser()
        self.deliver(courier, self.ready_order(tip='500'))
        page = courier.get('/app/courier/earnings').text
        self.assertRegex(page, r'<div class="card earn-today on-dark" data-today="\d+"[^>]*>')
        self.assertRegex(page, r'(?s)<div class="earn-pair">\s*<div class="card" data-week="\d+">.*?<div class="card" data-total="\d+">', )
        delivery = re.search(r'<li class="delivery">.*?</li>', page, re.S).group(0)
        self.assertIn('<span class="dish-art" aria-hidden="true">I</span>', delivery)

    def test_earnings_add_pay_and_tip_and_split_today_from_the_week(self):
        courier = self.courier_browser()
        today, old, ancient = self.ready_order(tip='500'), self.ready_order(), self.ready_order()
        self.deliver(courier, today)
        self.deliver(courier, old, hours_ago=72)
        self.deliver(courier, ancient, hours_ago=24 * 10)
        other = self.courier_browser()
        theirs = self.ready_order(tip='1000')
        self.deliver(other, theirs)
        page = courier.get('/app/courier/earnings').text
        self.assertEqual(page.count('class="delivery"'), 3)
        for oid in (today, old, ancient):
            self.assertIn(oid[:8], page)
        self.assertNotIn(theirs[:8], page)
        self.assertIn(f'data-today="{self.earned(today)}"', page)
        self.assertIn(f'data-week="{self.earned(today) + self.earned(old)}"', page)
        self.assertIn(f'data-total="{self.earned(today) + self.earned(old) + self.earned(ancient)}"', page)
        self.assertIn(fmt.rwf(self.earned(today)), page)
        self.assertIn('Tips are all yours', page)
        self.assertIn('03 Dec, 14:00', page)  # delivered at 12:00 UTC, shown in Kigali time (UTC+2)
        self.assertIn('30 Nov, 14:00', page)

    # K07: profile
    def test_profile_has_a_round_initial_a_name_and_pill_sign_out_buttons(self):
        courier = self.courier_browser()
        page = courier.get('/app/courier/profile').text
        self.assertRegex(page, r'<div class="profile-head">\s*<span class="avatar-lg" aria-hidden="true">[A-Z]</span>\s*<h2>[^<]+</h2>')
        self.assertEqual(len(re.findall(r'class="btn btn-secondary btn-pill" type="submit"><svg.*?</svg>Sign out</button>', page)), 1)
        self.assertEqual(len(re.findall(r'class="btn btn-destructive btn-pill" type="submit"[^>]*>Sign out everywhere', page)), 1)

    def test_profile_shows_the_courier_their_details_and_signs_out(self):
        courier = self.courier_browser()
        page = courier.get('/app/courier/profile').text
        for needle in ('Jean Claude', 'Motorbike', 'You work for yourself', 'Approved', fmt.phone('+250788123456'),
                       'Sign out', '/app/sign-out'):
            self.assertIn(needle, page)
        for hidden in ('files/id.jpg', 'files/licence.jpg'):
            self.assertNotIn(hidden, page)
        self.assertIn('/app/sign-out-everywhere', page)
        r = courier.post('/app/sign-out')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))

    # --- backend pieces the courier screens rely on -------------------------------------------------------
    def test_courier_earnings_service_counts_only_the_couriers_own_delivered_orders(self):
        courier, other = self.courier_browser(), self.courier_browser()
        mine, later, theirs, open_one = (self.ready_order(), self.ready_order(), self.ready_order(), self.ready_order())
        self.deliver(courier, mine, hours_ago=5)
        self.deliver(courier, later, hours_ago=1)
        self.deliver(other, theirs)
        courier.post(f'/app/courier/offers/{open_one}/accept')  # claimed, not delivered
        with self.engine.begin() as c:
            report = earnings.courier_earnings(c, courier.uid, NOW, 120)
        self.assertEqual([d['id'] for d in report['deliveries']], [later, mine])  # newest first
        self.assertEqual(report['total_rwf'], self.earned(mine) + self.earned(later))
        self.assertEqual(report['deliveries'][0]['earned_rwf'], self.earned(later))
        self.assertEqual(set(report['deliveries'][0]), {'id', 'delivered_at', 'restaurant_name', 'pay_rwf', 'tip_rwf',
                                                        'earned_rwf'})
        with self.engine.begin() as c:
            self.assertEqual(earnings.courier_earnings(c, courier.uid, NOW, 120, limit=1)['deliveries'][0]['id'], later)
            self.assertEqual(earnings.courier_earnings(c, courier.uid, NOW, 120, limit=1)['total_rwf'], report['total_rwf'])
            with self.assertRaises(PermissionError):
                earnings.courier_earnings(c, 'owner-1', NOW, 120)

    def test_courier_earnings_days_follow_the_local_offset(self):
        courier = self.courier_browser()
        oid = self.ready_order()
        self.deliver(courier, oid)  # delivered exactly at NOW = 12:00 UTC on 2026-12-03
        with self.engine.begin() as c:
            same_day = earnings.courier_earnings(c, courier.uid, NOW, 120)
            # 23:30 UTC is already the next day at UTC+2, so 12:00 UTC is "yesterday" there but today at UTC+0
            late = NOW.replace(hour=23, minute=30)
            next_day = earnings.courier_earnings(c, courier.uid, late, 120)
            utc_day = earnings.courier_earnings(c, courier.uid, late, 0)
        self.assertEqual(same_day['today_rwf'], self.earned(oid))
        self.assertEqual((next_day['today_rwf'], next_day['week_rwf']), (0, self.earned(oid)))
        self.assertEqual(utc_day['today_rwf'], self.earned(oid))

    def test_the_week_is_today_and_the_six_days_before_it(self):
        # NOW is 14:00 on 3 December in Kigali, so the week starts at 00:00 local on 27 November
        # (= 22:00 UTC on 26 November).
        courier = self.courier_browser()
        inside, outside = self.ready_order(), self.ready_order()
        self.deliver(courier, inside, hours_ago=157)   # 23:00 UTC on 26 November: after the start
        self.deliver(courier, outside, hours_ago=159)  # 21:00 UTC on 26 November: before the start
        with self.engine.begin() as c:
            report = earnings.courier_earnings(c, courier.uid, NOW, 120)
        self.assertEqual(report['week_rwf'], self.earned(inside))
        self.assertEqual(report['total_rwf'], self.earned(inside) + self.earned(outside))

    def test_list_courier_orders_returns_only_my_unfinished_orders(self):
        courier, other = self.courier_browser(), self.courier_browser()
        ready, picked, done, theirs = (self.ready_order(), self.ready_order(), self.ready_order(), self.ready_order())
        courier.post(f'/app/courier/offers/{done}/accept')  # one job at a time: finish this one first
        courier.post(f'/app/courier/orders/{done}/picked-up')
        courier.post(f'/app/courier/orders/{done}/delivered')
        courier.post(f'/app/courier/offers/{picked}/accept')
        courier.post(f'/app/courier/orders/{picked}/picked-up')
        other.post(f'/app/courier/offers/{theirs}/accept')
        with self.engine.begin() as c:
            rows = order_flow.list_courier_orders(c, courier.uid)
            with self.assertRaises(PermissionError):
                order_flow.list_courier_orders(c, 'owner-1')
        self.assertEqual({r['id'] for r in rows}, {picked})  # `ready` is still on offer, `done` is finished
        self.assertEqual(set(rows[0]), {'id', 'status', 'created_at', 'restaurant_name', 'address', 'distance_m',
                                        'courier_pay_rwf', 'tip_rwf', 'items', 'pickup', 'dropoff'})

    def test_applicants_can_read_back_their_payout_phone(self):
        b = self.courier_browser(approve=False)
        self.apply(b)
        with self.engine.begin() as c:
            self.assertEqual(kyc.get_application(c, b.uid)['payout_phone'], '+250788123456')

    def test_the_earnings_api_route_matches_the_service(self):
        courier = self.courier_browser()
        oid = self.ready_order(tip='500')
        self.deliver(courier, oid)
        r = self.api(courier.token, 'GET', '/courier/earnings')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['total_rwf'], self.earned(oid))
        self.assertEqual(self.api(self.api_token('+250788300002'), 'GET', '/courier/earnings').status_code, 403)

    # --- admin courier verification (board A01) ----------------------------------------------------------
    def admin_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        return b

    def applicant(self, vehicle='motorbike', name=None):
        """A customer with a pending application, named so a page can be searched for them."""
        b = self.courier_browser(approve=False)
        b.name = name or f'Applicant {self.phone()[-5:]}'
        self.assertEqual(self.apply(b, full_name=b.name, vehicle=vehicle).status_code, 303)
        return b

    def test_admin_pages_need_an_admin_sign_in(self):
        who = {'anon': client(self.app), 'customer': self.browser(), 'restaurant': self.owner_browser(),
               'courier': self.courier_browser()}
        gets = ('/app/admin/couriers', '/app/admin/couriers/x', '/app/admin/operations', '/app/admin/sign-ins')
        posts = tuple(f'/app/admin/couriers/x/{a}' for a in ('approve', 'reject', 'suspend', 'reinstate'))
        for label, b in who.items():
            for path in gets:
                r = b.get(path)
                self.assertEqual((r.status_code, r.headers.get('location')) if label == 'anon' else r.status_code,
                                 (303, '/app/sign-in') if label == 'anon' else 403, f'{label} {path}')
            for path in posts:
                self.assertIn(b.post(path, data={}).status_code, (303, 403) if label == 'anon' else (403,), f'{label} {path}')

    # --- admin live operations (board A02) ----------------------------------------------------------------
    def stat(self, page, name):
        return re.search(rf'data-stat="{name}">([^<]*)<', page).group(1)

    def expected_stats(self):
        from app import stats as stats_module
        from app.payments.service import load_payments_config
        with self.engine.connect() as c:
            return stats_module.admin_stats(c, self.admin_id(), NOW, stats_module.load_operations_config(),
                                            load_payments_config())

    def admin_id(self):
        return self.one("SELECT id FROM users WHERE phone='+250788300001'")[0]

    def test_every_admin_screen_can_sign_out_and_sign_out_everywhere(self):
        admin = self.admin_browser()
        for path in ('/app/admin/operations', '/app/admin/couriers', '/app/admin/sign-ins'):
            page = admin.get(path).text
            with self.subTest(path):
                for action in ('/app/sign-out', '/app/sign-out-everywhere'):
                    self.assertIn(f'action="{action}"', page)
                self.assertIn('Sign out everywhere', page)

    def test_the_operations_board_shows_the_totals_and_counts_from_the_server(self):
        courier = self.courier_browser()
        self.deliver(courier, self.ready_order())
        self.ready_order()  # one waiting for a courier
        page = self.admin_browser().get('/app/admin/operations')
        self.assertEqual(page.status_code, 200)
        want = self.expected_stats()
        self.assertGreaterEqual(want['delivered']['orders'], 1)
        self.assertEqual(self.stat(page.text, 'delivered'), str(want['delivered']['orders']))
        self.assertEqual(self.stat(page.text, 'food'), fmt.rwf(want['delivered']['food_sales_rwf']))
        self.assertEqual(self.stat(page.text, 'platform'), fmt.rwf(want['delivered']['platform_earnings_rwf']))
        self.assertEqual(self.stat(page.text, 'in_progress'), str(want['now']['orders_in_progress']))
        self.assertEqual(self.stat(page.text, 'waiting'), str(want['now']['waiting_for_courier']))
        self.assertGreaterEqual(want['now']['waiting_for_courier'], 1)
        self.assertEqual(self.stat(page.text, 'reconcile'), str(want['now']['payments_to_reconcile']))
        self.assertEqual(self.stat(page.text, 'online'), str(want['now']['couriers_online']))
        self.assertGreaterEqual(want['now']['couriers_online'], 1)
        for label in ('Orders in progress', 'Couriers online', 'Waiting for a courier', 'Payments to reconcile',
                      'Live orders', 'Orders delivered', 'Food sales', 'Platform earnings'):
            self.assertIn(label, page.text)
        self.assertIn('<meta http-equiv="refresh" content="15">', page.text)

    def test_the_live_table_shows_restaurant_courier_status_and_alert(self):
        courier = self.courier_browser()
        oid = self.ready_order()
        courier.post(f'/app/courier/offers/{oid}/accept')
        courier.post(f'/app/courier/orders/{oid}/picked-up')
        waiting = self.ready_order()
        with self.engine.begin() as c:  # make the waiting order old, so it raises the alert
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text("UPDATE order_events SET created_at = :t WHERE order_id = :o"),
                      {'t': NOW - timedelta(minutes=20), 'o': waiting})
        from app import stats as stats_module
        wide = create_app(self.engine, self.auth, lambda: NOW, provider=self.provider,
                          operations_cfg=stats_module.OperationsConfig(5, 10, 60, 500, 5))  # other tests leave orders behind
        admin = client(wide)
        admin.cookies.set('ke_session', self.known_token('+250788300001'))
        page = admin.get('/app/admin/operations').text
        mine = next(row for row in page.split('<tr') if oid[:8] in row)
        for needle in ('Imizi Kitchen', 'On the way', courier.name if hasattr(courier, 'name') else 'Jean Claude'):
            self.assertIn(needle, mine)
        stuck = next(row for row in page.split('<tr') if waiting[:8] in row)
        for needle in ('Searching', 'Ready', 'No courier yet', '20 min'):
            self.assertIn(needle, stuck)
        table = page.split('Live orders')[-1]
        for private in ('Blue gate', '+250788'):
            self.assertNotIn(private, table)  # nothing about the customer
        # nor a phone number written the local way (0788 123 456); a whole-number match, so an order id
        # that happens to contain the digits, like a07885a8, is not mistaken for one
        self.assertNotRegex(table, r'(?<![0-9A-Za-z])07\d{2} ?\d{3} ?\d{3}(?![0-9A-Za-z])')

    def test_an_empty_board_says_so(self):
        # a database nobody ordered from: build one with the admin only
        import warnings
        from app.api import create_app
        url, drop = pg_testdb.create_migrated_database()
        self.addCleanup(drop)
        engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
        self.addCleanup(engine.dispose)
        with engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('a','admin','+250788300001')"))
        app = create_app(engine, self.auth, lambda: NOW)
        b = client(app)
        b.cookies.set('ke_session', self.auth.create_token('a', NOW))
        page = b.get('/app/admin/operations').text
        self.assertIn('No orders yet', page)
        self.assertEqual(self.stat(page, 'delivered'), '0')
        self.assertEqual(self.stat(page, 'food'), fmt.rwf(0))

    def test_the_admin_header_has_both_tabs_and_marks_the_current_one(self):
        admin = self.admin_browser()
        ops, queue = admin.get('/app/admin/operations').text, admin.get('/app/admin/couriers').text
        for page in (ops, queue):
            self.assertIn('href="/app/admin/couriers"', page)
            self.assertIn('href="/app/admin/operations"', page)
        self.assertRegex(ops, r'<a class="side-link" href="/app/admin/operations" data-tip="Overview" aria-current="page"><svg.*?</svg><span class="side-label">Overview</span></a>')
        self.assertNotRegex(ops, r'href="/app/admin/couriers"[^>]*aria-current="page"')
        self.assertRegex(queue, r'<a class="side-link" href="/app/admin/couriers" data-tip="Couriers" aria-current="page"><svg.*?</svg><span class="side-label">Couriers</span>')
        self.assertNotRegex(queue, r'href="/app/admin/operations"[^>]*aria-current="page"')

    def test_signing_in_as_an_admin_lands_on_the_overview(self):
        b = client(self.app)
        phone = '+250788300001'
        b.post('/app/sign-in', data={'phone': phone})
        r = b.post('/app/verify', data={'phone': phone, 'code': self.sender.last(phone)})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/admin/operations'))

    def test_queue_lists_pending_applicants_with_tabs_and_hides_other_statuses(self):
        mine = self.applicant('bicycle')
        done = self.applicant()
        admin = self.admin_browser()
        self.assertEqual(admin.post(f'/app/admin/couriers/{done.uid}/approve').status_code, 303)
        r = admin.get('/app/admin/couriers')
        self.assertEqual(r.status_code, 200)
        row = next(x for x in r.text.split('<tr') if mine.name in x)
        for needle in ('Bicycle', 'Pending', f'/app/admin/couriers/{mine.uid}', '03 Dec 2026'):
            self.assertIn(needle, row)
        self.assertNotIn(done.name, r.text)
        for tab in ('Pending', 'Approved', 'Suspended', 'Rejected', 'Courier verification'):
            self.assertIn(tab, r.text)
        approved = admin.get('/app/admin/couriers?status=approved').text
        self.assertIn(done.name, approved)
        self.assertNotIn(mine.name, approved)
        bad = admin.get('/app/admin/couriers?status=bogus')
        self.assertEqual(bad.status_code, 400)
        self.assertIn('class="error"', bad.text)  # a page, not a bare JSON answer
        self.assertIn('Review queue', bad.text)

    def test_queue_is_oldest_first(self):
        first, second = self.applicant(), self.applicant()
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE couriers SET submitted_at = :t WHERE user_id = :u"),
                      {'t': NOW - timedelta(days=2), 'u': second.uid})
        text = self.admin_browser().get('/app/admin/couriers').text
        self.assertLess(text.index(second.name), text.index(first.name))

    def test_detail_shows_what_the_admin_needs_to_decide(self):
        b = self.applicant()
        phone = self.one('SELECT phone FROM users WHERE id=:i', i=b.uid)[0]
        r = self.admin_browser().get(f'/app/admin/couriers/{b.uid}')
        self.assertEqual(r.status_code, 200)
        for needle in (b.name, 'Motorbike', fmt.phone(phone), fmt.phone('+250788123456'),
                       'National ID', 'Selfie', 'Driving licence',
                       f'<img class="doc-photo" src="/app/admin/couriers/{b.uid}/documents/id"',
                       f'src="/app/admin/couriers/{b.uid}/documents/licence"',
                       f'src="/app/admin/couriers/{b.uid}/documents/selfie"',
                       f'/app/admin/couriers/{b.uid}/approve', f'/app/admin/couriers/{b.uid}/reject', 'name="reason"'):
            self.assertIn(needle, r.text)
        self.assertNotIn(f'/app/admin/couriers/{b.uid}/suspend', r.text)  # only for approved couriers
        self.assertIn('<input name="reason" maxlength="300" required>', r.text)
        self.assertEqual(self.admin_browser().get('/app/admin/couriers/no-such-user').status_code, 404)

    def test_the_admin_can_open_each_photo_and_nobody_else_can(self):
        b = self.applicant()
        admin = self.admin_browser()
        for kind in ('id', 'selfie', 'licence'):
            r = admin.get(f'/app/admin/couriers/{b.uid}/documents/{kind}')
            self.assertEqual((r.status_code, r.content, r.headers['content-type']), (200, PNG, 'image/png'), kind)
            self.assertEqual(r.headers['x-content-type-options'], 'nosniff')
            self.assertIn('no-store', r.headers['cache-control'])
            self.assertIn("default-src 'none'", r.headers['content-security-policy'])
        path = f'/app/admin/couriers/{b.uid}/documents/id'
        for label, who in {'applicant': b, 'customer': self.browser(), 'courier': self.courier_browser(),
                           'restaurant': self.owner_browser()}.items():
            self.assertEqual(who.get(path).status_code, 403, label)
        anon = client(self.app).get(path)
        self.assertEqual((anon.status_code, anon.headers['location']), (303, '/app/sign-in'))
        self.assertEqual(admin.get(f'/app/admin/couriers/{b.uid}/documents/passport').status_code, 404)
        self.assertEqual(admin.get('/app/admin/couriers/no-such-user/documents/id').status_code, 404)

    def test_a_bicycle_applicant_has_no_licence_photo_to_open(self):
        b = self.applicant('bicycle')
        admin = self.admin_browser()
        self.assertEqual(admin.get(f'/app/admin/couriers/{b.uid}/documents/licence').status_code, 404)
        self.assertNotIn('documents/licence', admin.get(f'/app/admin/couriers/{b.uid}').text)

    def test_an_older_application_with_typed_references_still_shows_them_as_text(self):
        b = self.courier_browser(approve=False)
        with self.engine.begin() as c:
            kyc.submit_application(c, b.uid, 'Old Style', 'bicycle', '0788123456',
                                   {'id': 'files/id.jpg', 'selfie': 'files/selfie.jpg'}, NOW)
        page = self.admin_browser().get(f'/app/admin/couriers/{b.uid}').text
        self.assertIn('files/id.jpg', page)
        self.assertNotIn('<img', page)
        self.assertEqual(self.admin_browser().get(f'/app/admin/couriers/{b.uid}/documents/id').status_code, 404)

    def test_approving_makes_a_courier_who_can_take_offers(self):
        b = self.applicant()
        r = self.admin_browser().post(f'/app/admin/couriers/{b.uid}/approve')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/admin/couriers'))
        self.assertEqual(self.one('SELECT status FROM couriers WHERE user_id=:i', i=b.uid)[0], 'approved')
        self.assertEqual(self.one('SELECT role FROM users WHERE id=:i', i=b.uid)[0], 'courier')
        self.assertEqual(b.get('/app/courier/offers').status_code, 200)
        self.assertEqual(self.one("SELECT count(*) FROM courier_events WHERE courier_id=:i AND event='approved'",
                                  i=b.uid)[0], 1)

    def test_rejecting_needs_a_reason_and_the_applicant_sees_it(self):
        b, admin = self.applicant(), self.admin_browser()
        for reason in ('', '   '):
            r = admin.post(f'/app/admin/couriers/{b.uid}/reject', data={'reason': reason})
            self.assertEqual(r.status_code, 400)
            self.assertIn('class="error"', r.text)
        self.assertEqual(self.one('SELECT status FROM couriers WHERE user_id=:i', i=b.uid)[0], 'pending')
        r = admin.post(f'/app/admin/couriers/{b.uid}/reject', data={'reason': 'Selfie does not match the ID'})
        self.assertEqual(r.status_code, 303)
        self.assertIn('Selfie does not match the ID', b.get('/app/courier/apply').text)
        self.assertEqual(self.one('SELECT role FROM users WHERE id=:i', i=b.uid)[0], 'customer')

    def test_suspending_needs_a_reason_releases_unpicked_jobs_and_can_be_reinstated(self):
        courier, admin = self.courier_browser(), self.admin_browser()
        oid = self.ready_order()
        courier.post(f'/app/courier/offers/{oid}/accept')
        page = admin.get(f'/app/admin/couriers/{courier.uid}').text
        self.assertIn(f'/app/admin/couriers/{courier.uid}/suspend', page)
        self.assertNotIn(f'/app/admin/couriers/{courier.uid}/approve', page)
        self.assertEqual(admin.post(f'/app/admin/couriers/{courier.uid}/suspend', data={'reason': ''}).status_code, 400)
        self.assertEqual(self.one('SELECT status FROM couriers WHERE user_id=:i', i=courier.uid)[0], 'approved')
        self.assertEqual(admin.post(f'/app/admin/couriers/{courier.uid}/suspend',
                                    data={'reason': 'Complaints'}).status_code, 303)
        self.assertEqual(self.one('SELECT status FROM couriers WHERE user_id=:i', i=courier.uid)[0], 'suspended')
        self.assertIsNone(self.one('SELECT courier_id FROM orders WHERE id=:i', i=oid)[0])
        self.assertEqual(courier.get('/app/courier/offers').status_code, 403)
        self.assertIn(f'/app/admin/couriers/{courier.uid}/reinstate',
                      admin.get(f'/app/admin/couriers/{courier.uid}').text)
        self.assertEqual(admin.post(f'/app/admin/couriers/{courier.uid}/reinstate').status_code, 303)
        self.assertEqual(courier.get('/app/courier/offers').status_code, 200)

    def test_admin_actions_refuse_wrong_states_unknown_people_and_other_sites(self):
        b, admin = self.applicant(), self.admin_browser()
        admin.post(f'/app/admin/couriers/{b.uid}/approve')
        again = admin.post(f'/app/admin/couriers/{b.uid}/approve')
        self.assertEqual(again.status_code, 409)
        self.assertIn('class="error"', again.text)
        self.assertEqual(admin.post(f'/app/admin/couriers/{b.uid}/reinstate').status_code, 409)
        self.assertEqual(admin.post('/app/admin/couriers/no-such-user/approve').status_code, 404)
        c = self.applicant()
        r = admin.post(f'/app/admin/couriers/{c.uid}/approve', headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.one('SELECT status FROM couriers WHERE user_id=:i', i=c.uid)[0], 'pending')

    def test_the_whole_order_loop_runs_through_the_four_screen_sets(self):
        # A new courier applies and an admin approves, both on screens.
        applicant, admin, owner = self.applicant(), self.admin_browser(), self.owner_browser()
        self.assertEqual(admin.post(f'/app/admin/couriers/{applicant.uid}/approve').status_code, 303)
        self.assertIn('You are offline', applicant.get('/app/courier/offers').text)  # approved, not yet on shift
        self.assertEqual(applicant.post('/app/courier/online', data={'online': 'on'}).status_code, 303)
        self.share_position(applicant.token)
        # A customer orders and pays; the restaurant takes it to ready.
        customer = self.browser()
        self.add(customer, 'm1')
        r, _ = self.place(customer, tip='500')
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.pay(customer, oid)
        for action in ('accept', 'preparing', 'ready'):
            self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/{action}').status_code, 303)
        # The new courier sees the offer with pay, takes it and delivers it.
        self.assertIn(oid[:8], applicant.get('/app/courier/offers').text)
        self.assertEqual(applicant.post(f'/app/courier/offers/{oid}/accept').status_code, 303)
        self.assertIn('Picked up', applicant.get(f'/app/courier/orders/{oid}').text)
        self.assertEqual(applicant.post(f'/app/courier/orders/{oid}/picked-up').status_code, 303)
        self.assertIn('Blue gate near the pharmacy', applicant.get(f'/app/courier/orders/{oid}').text)
        self.assertEqual(applicant.post(f'/app/courier/orders/{oid}/delivered').status_code, 303)
        # Every side now shows the finished order.
        self.assertIn('Delivered', customer.get(f'/app/orders/{oid}').text)
        self.assertIn(oid[:8], owner.get('/app/restaurant/payouts').text)
        self.assertIn(oid[:8], applicant.get('/app/courier/earnings').text)
        self.assertEqual(self.one('SELECT status, payment_status FROM orders WHERE id=:i', i=oid), ('delivered', 'paid'))

    def test_list_applications_includes_the_sign_in_phone(self):
        b = self.applicant()
        with self.engine.begin() as c:
            rows = kyc.list_applications(c, 'admin-1', 'pending')
        mine = next(r for r in rows if r['user_id'] == b.uid)
        self.assertEqual(mine['phone'], self.one('SELECT phone FROM users WHERE id=:i', i=b.uid)[0])

    # --- backend pieces the restaurant screens rely on -------------------------------------------------------
    def test_earnings_service_uses_the_money_split_test_vectors(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('earn-owner','restaurant','+250788300201'),"
                              "('earn-cust','customer','+250788300202')"))
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) "
                              "VALUES ('earn-r','earn-owner','Earner',1500,NULL,NULL)"))
            c.execute(sa.text("INSERT INTO menu_items (id,restaurant_id,name,price_rwf) VALUES "
                              "('e1','earn-r','Big',5000),('e2','earn-r','Small',6000)"))
        ids = []
        for n, (item, qty) in enumerate((('e1', 2), ('e2', 1), ('e1', 1))):  # 10,000 / 6,000 / 5,000 food
            with self.engine.begin() as c:
                ids.append(place_order(c, 'earn-cust', 'earn-r', [{'item_id': item, 'quantity': qty}],
                                       'Kimironko market', 1300, 0, f'earn-key-{n:04d}', self.pricing, dropoff=NEAR)['id'])
        with self.engine.begin() as c:
            self.assertEqual(earnings.restaurant_earnings(c, 'earn-owner')['orders'], [])
            c.execute(sa.text("UPDATE orders SET status='delivered' WHERE id = ANY(:ids)"), {'ids': ids[:2]})
            report = earnings.restaurant_earnings(c, 'earn-owner')
            self.assertEqual((report['food_rwf'], report['commission_rwf'], report['receives_rwf']),
                             (16_000, 2_400, 13_600))
            self.assertEqual(report['commission_bps'], 1500)
            self.assertEqual({r['id']: (r['food_rwf'], r['commission_rwf'], r['receives_rwf']) for r in report['orders']},
                             {ids[0]: (10_000, 1_500, 8_500), ids[1]: (6_000, 900, 5_100)})
            self.assertEqual(set(report['orders'][0]), {'id', 'created_at', 'food_rwf', 'commission_rwf', 'receives_rwf'})
            with self.assertRaises(PermissionError):
                earnings.restaurant_earnings(c, 'earn-cust')

    def test_owned_restaurants_service(self):
        with self.engine.begin() as c:
            rows = restaurant_service.list_owned(c, 'owner-1')
            self.assertEqual([r['id'] for r in rows], ['r1', 'r2'])
            self.assertEqual(set(rows[0]), {'id', 'name', 'lat', 'lng'})
            self.assertEqual([r['id'] for r in restaurant_service.list_owned(c, 'owner-2')], ['r9'])
            with self.assertRaises(PermissionError):
                restaurant_service.list_owned(c, 'admin-1')

    def test_percent_formatting(self):
        self.assertEqual(fmt.percent(1500), '15%')
        self.assertEqual(fmt.percent(1050), '10.5%')
        self.assertEqual(fmt.percent(0), '0%')
        self.assertEqual(fmt.percent(10_000), '100%')

    # --- backend pieces the pages rely on ---------------------------------------------------------------------------------------------
    def test_customer_order_list_service(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('cx1','customer','+250788300101'),"
                              "('cx2','customer','+250788300102')"))

        def place(customer, item, qty, key):  # one transaction each, so each gets its own created_at
            with self.engine.begin() as c:
                return place_order(c, customer, 'r1', [{'item_id': item, 'quantity': qty}], 'Kimironko market',
                                   1300, 0, key, self.pricing, dropoff=NEAR)

        first = place('cx1', 'm1', 2, 'list-key-0001')
        second = place('cx1', 'm3', 1, 'list-key-0002')
        place('cx2', 'm3', 1, 'list-key-0003')
        with self.engine.begin() as c:
            rows = order_flow.list_customer_orders(c, 'cx1')
            self.assertEqual([r['id'] for r in rows], [second['id'], first['id']])  # newest first
            self.assertEqual(rows[1]['item_count'], 2)
            self.assertEqual(set(rows[0]), {'id', 'restaurant_name', 'status', 'payment_status', 'total_rwf',
                                            'item_count', 'created_at'})
            self.assertEqual(rows[1]['total_rwf'], first['total_rwf'])
            self.assertEqual(rows[0]['restaurant_name'], 'Imizi Kitchen')
            with self.assertRaises(PermissionError):
                order_flow.list_customer_orders(c, 'owner-1')

    def test_cart_lines_service_prices_from_the_menu(self):
        with self.engine.begin() as c:
            cart = quoting.cart_lines(c, 'r1', [{'item_id': 'm1', 'quantity': 2}, {'item_id': 'm2', 'quantity': 1},
                                                {'item_id': 'ghost', 'quantity': 1}, {'item_id': 'm4', 'quantity': 1}])
            self.assertEqual(cart['restaurant_name'], 'Imizi Kitchen')
            by_id = {line['item_id']: line for line in cart['lines']}
            self.assertEqual(set(by_id), {'m1', 'm2'})  # unknown and other-restaurant items are dropped
            self.assertEqual((by_id['m1']['unit_price_rwf'], by_id['m1']['line_rwf'], by_id['m1']['available']),
                             (4500, 9000, True))
            self.assertFalse(by_id['m2']['available'])
            self.assertEqual(cart['food_rwf'], 9000)  # sold-out lines are not charged
            with self.assertRaises(quoting.RestaurantNotFound):
                quoting.cart_lines(c, 'nope', [])

    # --- the redesign: dashboards, sidebars, live counts ------------------------------------------------------
    def test_the_restaurant_dashboard_is_for_owners_and_counts_real_orders(self):
        anon, cust = client(self.app), self.browser()
        r = anon.get('/app/restaurant/dashboard')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))
        self.assertEqual(cust.get('/app/restaurant/dashboard').status_code, 403)
        owner = self.owner_browser()
        before = int(self.stat(owner.get('/app/restaurant/dashboard').text, 'live'))
        oid = self.paid_order()
        page = owner.get('/app/restaurant/dashboard').text
        self.assertEqual(int(self.stat(page, 'live')), before + 1)  # paid and not yet delivered
        self.assertIn(f'#{oid[:8]}', page)  # in the recent orders
        self.assertRegex(page, r'<a class="side-link" href="/app/restaurant/dashboard" data-tip="Dashboard" aria-current="page">')
        new = re.search(r'(?s)href="/app/restaurant/orders" data-tip="Orders">.*?</a>', page).group(0)
        self.assertRegex(new, r'<span class="side-badge" aria-label="(\d+) waiting">')  # the paid order waits to be accepted
        self.assertIn('data-stat="on_time"', page)

    def test_on_time_share_shows_on_the_restaurant_dashboard_and_the_admin_overview(self):
        from app import stats as stats_module
        self.deliver(self.courier_browser(), self.ready_order())
        late = stats_module.load_operations_config().late_order_minutes
        with self.engine.connect() as c:
            every = stats_module.on_time(c, NOW, late)
        self.assertGreaterEqual(every['delivered'], 1)
        ops = self.admin_browser().get('/app/admin/operations').text
        self.assertEqual(self.stat(ops, 'on_time'), f"{every['percent']}%")
        self.assertIn(f"Delivered on time · {every['delivered']} in 30 days", ops)
        page = self.owner_browser().get('/app/restaurant/dashboard').text
        self.assertRegex(self.stat(page, 'on_time'), r'^(\d{1,3}%|–)$')

    def test_desk_pages_have_a_collapsible_sidebar_kept_by_a_small_script(self):
        for b, path in ((self.owner_browser(), '/app/restaurant/orders'), (self.admin_browser(), '/app/admin/operations')):
            page = b.get(path).text
            self.assertIn('<body class="desk">', page)
            self.assertRegex(page, r'<aside class="side" aria-label="(Restaurant|Admin) menu">')
            self.assertRegex(page, r'<button class="side-toggle" type="button" data-side-toggle aria-controls="shell" aria-expanded="true" aria-label="Collapse the menu" hidden>')
            self.assertIn('<script src="/app/static/shell.js"></script>', page)
            self.assertNotIn('<nav class="nav"', page)  # no phone bar on a desk page
        js = client(self.app).get('/app/static/shell.js')
        self.assertEqual(js.status_code, 200)
        for needle in ("'ke-sidebar'", 'is-collapsed', 'aria-expanded', 'localStorage'):
            self.assertIn(needle, js.text)

    def test_customer_orders_split_into_all_active_and_past(self):
        b = self.browser()
        live = self.placed_order_id(b)
        self.pay(b, live)
        done = self.delivered_order(b)
        everything = b.get('/app/orders').text
        self.assertIn(live[:8], everything)
        self.assertIn(done[:8], everything)
        active = b.get('/app/orders?view=active').text
        self.assertIn(live[:8], active)
        self.assertNotIn(done[:8], active)
        self.assertRegex(active, r'<a href="/app/orders\?view=active" aria-current="page">Active<span class="seg-count">1</span></a>')
        past = b.get('/app/orders?view=past').text
        self.assertIn(done[:8], past)
        self.assertNotIn(live[:8], past)
        self.assertEqual(b.get('/app/orders?view=nonsense').status_code, 200)  # an unknown tab shows everything

    def test_the_orders_tab_shows_a_dot_only_while_an_order_is_live(self):
        b = self.browser()
        self.assertNotIn('nav-dot', b.get('/app/').text)
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        orders_tab = [t for h, _, t in self._nav_links(b.get('/app/').text, 'Main') if h == '/app/orders'][0]
        self.assertIn('<span class="nav-dot" aria-hidden="true"></span>', orders_tab)
        self.assertIn('<span class="visually-hidden">, 1 active</span>', orders_tab)  # not a colour-only signal

    def test_the_admin_sidebar_badges_couriers_waiting_for_review(self):
        self.applicant()
        page = self.admin_browser().get('/app/admin/operations').text
        link = re.search(r'(?s)href="/app/admin/couriers" data-tip="Couriers">.*?</a>', page).group(0)
        self.assertRegex(link, r'<span class="side-badge" aria-label="\d+ waiting">')

    def test_the_courier_home_counts_todays_deliveries_and_pay(self):
        courier = self.courier_browser()
        oid = self.ready_order(tip='500')
        self.deliver(courier, oid)
        page = courier.get('/app/courier/offers').text
        self.assertRegex(page, r'<div class="head-stat" data-today-count="1">')
        self.assertIn(f'data-today="{self.earned(oid)}"', page)
        self.assertRegex(page, r'<h1>Good (morning|afternoon|evening), Jean!</h1>')


if __name__ == '__main__':
    unittest.main()
