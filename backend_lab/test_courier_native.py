"""What the native courier app (courier_app/) needs from the server.

- GET /courier/online tells the app whether the courier is online and may go online, so its switch shows the truth
  after the courier changed it on the site, or an admin suspended them.
- The courier site, opened inside the app, does not share the location itself or offer to be installed: the app
  shares it in the background. The app says who it is in its user agent (APP_AGENT).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_web import PageHarness, READY, SKIP, client  # noqa: E402

APP_AGENT = 'Mozilla/5.0 (Linux; Android 14) KigaliEatsCourierApp/1.0'


@unittest.skipUnless(READY, SKIP)
class CourierNativeTest(PageHarness, unittest.TestCase):
    def test_the_app_reads_the_online_state(self):
        token = self.courier_token(located=False)
        r = self.api(token, 'GET', '/courier/online')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {'online': True, 'may_go_online': True, 'status': 'approved', 'on_delivery': False})
        self.assertEqual(self.api(token, 'PATCH', '/courier/online', json={'online': False}).status_code, 200)
        self.assertFalse(self.api(token, 'GET', '/courier/online').json()['online'])

    def test_only_couriers_have_an_online_state(self):
        customer = self.api_token(self.phone())
        self.assertEqual(self.api(customer, 'GET', '/courier/online').status_code, 403)
        self.assertEqual(client(self.app).get('/courier/online').status_code, 401)

    def courier_page(self, agent=None):
        token = self.courier_token(located=False)
        b = client(self.app)
        b.cookies.set('ke_session', token)
        headers = {'User-Agent': agent} if agent else {}
        r = b.get('/app/courier/offers', headers=headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.text

    def test_in_the_browser_the_site_shares_the_location_and_can_be_installed(self):
        page = self.courier_page()
        self.assertIn('id="share-location"', page)
        self.assertIn('/app/static/courier-share.js', page)
        self.assertIn('rel="manifest"', page)

    def test_inside_the_app_the_site_leaves_sharing_to_the_app(self):
        page = self.courier_page(APP_AGENT)
        self.assertNotIn('id="share-location"', page)
        self.assertNotIn('/app/static/courier-share.js', page)
        self.assertNotIn('rel="manifest"', page)
        self.assertNotIn('/app/static/install.js', page)
        self.assertIn('data-in-app', page)  # says the app is sharing, in words


if __name__ == '__main__':
    unittest.main()
