"""Each role has its own logo: the same indigo tile, a different symbol.

The website's files are checked by name and pixel size; the two phone apps must not ship the same launcher icon.
"""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

STATIC = ROOT / 'app' / 'web' / 'static'
STAFF = ('courier', 'restaurant', 'admin')


def png(path):
    """(width, height, has_alpha) read from the header, so the test needs no image library."""
    head = path.read_bytes()[:26]
    assert head[:8] == b'\x89PNG\r\n\x1a\n', path
    return int.from_bytes(head[16:20], 'big'), int.from_bytes(head[20:24], 'big'), head[25] in (4, 6)


class FileTests(unittest.TestCase):
    def test_every_role_has_its_own_complete_set(self):
        seen = set()
        for suffix in ('', '-courier', '-restaurant', '-admin'):
            with self.subTest(suffix or 'customer'):
                drawing = (STATIC / f'icon{suffix}.svg').read_text(encoding='utf-8')
                self.assertNotIn(drawing, seen)
                seen.add(drawing)
                for size in (192, 512):
                    self.assertEqual(png(STATIC / f'icon{suffix}-{size}.png')[:2], (size, size))
                self.assertEqual(png(STATIC / f'icon{suffix}-maskable-512.png'), (512, 512, False))
                self.assertEqual(png(STATIC / f'icon{suffix}-touch.png'), (180, 180, False))  # the phone rounds it

    def test_the_two_apps_do_not_share_a_launcher_icon(self):
        for name in ('android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.png',
                     'ios/Runner/Assets.xcassets/AppIcon.appiconset/Icon-App-1024x1024@1x.png', 'assets/brand.png'):
            with self.subTest(name):
                self.assertNotEqual((ROOT / 'customer_app' / name).read_bytes(), (ROOT / 'courier_app' / name).read_bytes())

    def test_iphone_icons_have_no_transparency(self):
        for app in ('customer_app', 'courier_app'):
            for path in (ROOT / app / 'ios/Runner/Assets.xcassets/AppIcon.appiconset').glob('*.png'):
                with self.subTest(app=app, icon=path.name):
                    self.assertFalse(png(path)[2])  # App Store refuses an icon with an alpha channel


@unittest.skipUnless(READY, SKIP)
class PageTests(PageHarness, unittest.TestCase):
    def html(self, surface):
        from app.api import create_app
        site = create_app(self.engine, self.auth, lambda: NOW, surface=surface)
        return site, client(site).get('/app/sign-in').text

    def test_each_site_shows_its_own_logo(self):
        for surface in ('customer',) + STAFF:
            with self.subTest(surface):
                suffix = '' if surface == 'customer' else f'-{surface}'
                _, html = self.html(surface)
                self.assertIn(f'<link rel="icon" href="/app/static/icon{suffix}.svg" type="image/svg+xml">', html)
                self.assertIn(f'<image href="/app/static/icon{suffix}.svg"', html)

    def test_each_installable_site_has_its_own_icons(self):
        for role in ('courier', 'restaurant'):
            with self.subTest(role):
                site, _ = self.html(role)
                manifest = json.loads(client(site).get(f'/app/{role}/manifest.webmanifest').text)
                for icon in manifest['icons']:
                    self.assertRegex(icon['src'], re.escape(f'/app/static/icon-{role}-'))
                    self.assertEqual(client(site).get(icon['src']).status_code, 200)


if __name__ == '__main__':
    unittest.main()
