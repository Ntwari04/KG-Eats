"""The courier site as an installable app: a web app manifest and icons so it can go on the home screen and open full
screen, the service worker registered on courier pages, the screen kept awake while a delivery is being shared, and
sharing resumed as soon as the app is opened again. A browser cannot share a location while the app is closed or
the phone is locked, so the maps say "location paused" when a courier has not been heard from for a minute.

The manifest and script checks need no database; the page checks need Postgres like the other page tests.
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import tracking  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

STATIC = ROOT / 'app' / 'web' / 'static'


class ScriptTests(unittest.TestCase):
    def test_sharing_keeps_the_screen_awake_and_resumes_when_the_app_comes_back(self):
        js = (STATIC / 'courier-share.js').read_text(encoding='utf-8')
        self.assertIn("navigator.wakeLock.request('screen')", js)
        self.assertIn('visibilitychange', js)
        self.assertIn('getCurrentPosition', js)  # back in view: send a fresh position at once

    def test_courier_pages_register_the_service_worker(self):
        js = (STATIC / 'install.js').read_text(encoding='utf-8')
        self.assertIn("navigator.serviceWorker.register('/app/sw.js'", js)
        self.assertNotIn('serviceWorker', (STATIC / 'app.js').read_text(encoding='utf-8'))  # only the courier app

    def test_a_courier_not_heard_from_for_a_minute_is_shown_as_paused(self):
        self.assertEqual(tracking.FRESH_SECONDS, 60)
        js = (STATIC / 'tracking-map.js').read_text(encoding='utf-8')
        self.assertIn('location paused', js)


@unittest.skipUnless(READY, SKIP)
class InstallTests(PageHarness, unittest.TestCase):
    def test_the_courier_site_has_a_manifest_anyone_can_fetch(self):
        from app.api import create_app
        courier_site = create_app(self.engine, self.auth, lambda: NOW, surface='courier')
        r = client(courier_site).get('/app/courier/manifest.webmanifest')  # browsers fetch it without cookies
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers['content-type'].startswith('application/manifest+json'))
        m = json.loads(r.text)
        self.assertEqual((m['start_url'], m['scope'], m['display']), ('/app/courier/offers', '/app/courier/', 'standalone'))
        self.assertEqual(m['theme_color'], '#191927')
        self.assertIn('Courier', m['name'])
        sizes = {(i['sizes'], i.get('purpose', 'any')) for i in m['icons']}
        self.assertTrue({('192x192', 'any'), ('512x512', 'any'), ('512x512', 'maskable')} <= sizes)
        for icon in m['icons']:
            with self.subTest(icon=icon['src']):
                self.assertEqual(client(courier_site).get(icon['src']).status_code, 200)
        customer_site = create_app(self.engine, self.auth, lambda: NOW, surface='customer')
        self.assertEqual(client(customer_site).get('/app/courier/manifest.webmanifest').status_code, 404)

    def test_courier_pages_link_the_manifest_and_other_pages_do_not(self):
        token = self.courier_token()
        b = client(self.app)
        b.cookies.set('ke_session', token)
        for path in ('/app/courier/offers', '/app/courier/earnings', '/app/courier/profile'):
            with self.subTest(path=path):
                page = b.get(path).text
                self.assertIn('<link rel="manifest" href="/app/courier/manifest.webmanifest">', page)
                self.assertIn('<link rel="apple-touch-icon" href="/app/static/icon-192.png">', page)
                self.assertIn('<script src="/app/static/install.js" defer></script>', page)
        customer = self.browser().get('/app/').text
        self.assertNotIn('rel="manifest"', customer)
        self.assertNotIn('install.js', customer)

    def test_the_admin_map_calls_a_quiet_courier_paused(self):
        admin = client(self.app)
        admin.cookies.set('ke_session', self.known_token('+250788300001'))
        page = admin.get('/app/admin/map').text
        self.assertIn('Location paused', page)
        self.assertNotIn('Not heard from lately', page)


if __name__ == '__main__':
    unittest.main()
