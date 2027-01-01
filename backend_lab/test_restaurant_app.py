"""The restaurant site as a web app: a manifest and icons so it can go on a phone or tablet's home screen and open
full screen. Page tests; they need Postgres like the other page tests.
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import test_web  # noqa: E402  (the module, so its own tests are not collected here again)

MANIFEST = '/app/restaurant/manifest.webmanifest'
OWNER = '+250788300002'


@unittest.skipUnless(test_web.READY, test_web.SKIP)
class RestaurantInstallTests(test_web.PageHarness, unittest.TestCase):
    def site(self, surface):
        from app.api import create_app
        return test_web.client(create_app(self.engine, self.auth, lambda: test_web.NOW, surface=surface))

    def test_the_restaurant_site_has_a_manifest_anyone_can_fetch(self):
        restaurant = self.site('restaurant')
        r = restaurant.get(MANIFEST)  # browsers fetch it without cookies
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers['content-type'].startswith('application/manifest+json'))
        m = json.loads(r.text)
        self.assertEqual((m['start_url'], m['display']), ('/app/restaurant/orders', 'standalone'))
        self.assertEqual(m['scope'], '/app/')  # sign-in is at /app/sign-in and must stay inside the app
        self.assertEqual(m['theme_color'], '#191927')
        self.assertIn('Restaurant', m['name'])
        self.assertTrue({'192x192', '512x512'} <= {i['sizes'] for i in m['icons']})
        for icon in m['icons']:
            self.assertEqual(restaurant.get(icon['src']).status_code, 200, icon['src'])
        self.assertEqual(self.site('customer').get(MANIFEST).status_code, 404)

    def test_restaurant_pages_link_it_and_not_the_courier_one(self):
        b = test_web.client(self.app)
        b.cookies.set('ke_session', self.known_token(OWNER))
        for path in ('/app/restaurant/orders', '/app/restaurant/dashboard', '/app/restaurant/menu'):
            with self.subTest(path=path):
                page = b.get(path).text
                self.assertIn(f'<link rel="manifest" href="{MANIFEST}">', page)
                self.assertIn('<meta name="apple-mobile-web-app-title" content="KE Restaurant">', page)
                self.assertIn('<link rel="apple-touch-icon" href="/app/static/icon-restaurant-touch.png">', page)
                self.assertNotIn('/app/courier/manifest', page)
        self.assertNotIn('rel="manifest"', self.browser().get('/app/').text)


if __name__ == '__main__':
    unittest.main()
