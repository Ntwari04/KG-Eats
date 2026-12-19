"""Customers keep favourite restaurants (app/favourites.py, migration 0028) and order a past order again.

Favourites: a heart on the restaurant page and on each Home card, a Favourites filter on Home, and a list in More.
Reorder: the past order's dishes that are still on sale go into the cart at today's prices, replacing what was there,
and the cart says which dishes were left out. Nothing is priced here: checkout prices the cart as always.

Needs Postgres like the page tests.
"""
import json
import re
import sys
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app import favourites
    from app.api import create_app
except ImportError:
    sa = None


def cart_of(b):
    raw = b.cookies.get('ke_cart')
    return json.loads(unquote(raw)) if raw else None


@unittest.skipUnless(READY, SKIP)
class FavouriteTests(PageHarness, unittest.TestCase):
    def heart(self, html):
        """The favourite button's form on a page, or None."""
        m = re.search(r'(?s)<form[^>]*action="/app/favourites/r1"[^>]*>.*?</form>', html)
        return m.group(0) if m else None

    def rows(self, b):
        uid = self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT restaurant_id FROM favourite_restaurants WHERE customer_id = :u '
                                     'ORDER BY restaurant_id'), {'u': uid}).scalars().all()

    def test_the_restaurant_page_has_a_heart_that_adds_and_removes_the_favourite(self):
        b = self.browser()
        form = self.heart(b.get('/app/restaurants/r1').text)
        self.assertIsNotNone(form)
        self.assertIn('aria-pressed="false"', form)
        self.assertIn('Add Imizi Kitchen to favourites', form)
        r = b.post('/app/favourites/r1', data={'action': 'add', 'next': '/app/restaurants/r1'})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/restaurants/r1'))
        self.assertEqual(self.rows(b), ['r1'])
        form = self.heart(b.get('/app/restaurants/r1').text)
        self.assertIn('aria-pressed="true"', form)
        self.assertIn('Remove Imizi Kitchen from favourites', form)
        b.post('/app/favourites/r1', data={'action': 'remove', 'next': '/app/restaurants/r1'})
        self.assertEqual(self.rows(b), [])

    def test_adding_twice_keeps_one_and_removing_one_that_is_not_there_is_fine(self):
        b = self.browser()
        for _ in range(2):
            self.assertEqual(b.post('/app/favourites/r1', data={'action': 'add'}).status_code, 303)
        self.assertEqual(self.rows(b), ['r1'])
        b.post('/app/favourites/r1', data={'action': 'remove'})
        self.assertEqual(b.post('/app/favourites/r1', data={'action': 'remove'}).status_code, 303)
        self.assertEqual(self.rows(b), [])

    def test_an_unknown_restaurant_or_action_is_refused(self):
        b = self.browser()
        self.assertEqual(b.post('/app/favourites/nope', data={'action': 'add'}).status_code, 404)
        self.assertEqual(b.post('/app/favourites/r1', data={'action': 'toggle'}).status_code, 400)
        self.assertEqual(self.rows(b), [])

    def test_it_only_sends_you_back_to_a_page_of_this_site(self):
        b = self.browser()
        for bad in ('https://evil.example/', '//evil.example', '/app\\evil', 'javascript:alert(1)', '/elsewhere'):
            with self.subTest(bad):
                r = b.post('/app/favourites/r1', data={'action': 'add', 'next': bad})
                self.assertEqual(r.headers['location'], '/app/restaurants/r1')
        r = b.post('/app/favourites/r1', data={'action': 'add', 'next': '/app/?s=fav'})
        self.assertEqual(r.headers['location'], '/app/?s=fav')

    def test_home_cards_have_hearts_and_a_favourites_filter(self):
        b = self.browser()
        home = b.get('/app/').text
        self.assertIsNotNone(self.heart(home))
        self.assertIn('href="/app/?s=fav"', home)
        empty = b.get('/app/?s=fav').text
        self.assertIn('No favourites yet', empty)
        self.assertNotIn('Imizi Kitchen</span>', empty)
        b.post('/app/favourites/r1', data={'action': 'add'})
        fav = b.get('/app/?s=fav').text
        self.assertIn('Imizi Kitchen', fav)
        self.assertRegex(fav, r'href="/app/\?s=fav" aria-current="true"')

    def test_the_more_menu_lists_favourites_even_those_too_far_to_deliver(self):
        b = self.browser()
        self.assertIn('href="/app/favourites"', b.get('/app/more').text)
        self.assertIn('No favourites yet', b.get('/app/favourites').text)
        b.post('/app/favourites/r1', data={'action': 'add'})
        b.post('/app/favourites/r2', data={'action': 'add'})  # by the airport: too far from this pin
        page = b.get('/app/favourites').text
        self.assertIn('Imizi Kitchen', page)
        self.assertIn('Far Away Grill', page)
        self.assertIn('Does not deliver to', page)
        self.assertIn('href="/app/restaurants/r1"', page)
        r = b.post('/app/favourites/r2', data={'action': 'remove', 'next': '/app/favourites'})
        self.assertEqual(r.headers['location'], '/app/favourites')
        self.assertNotIn('Far Away Grill', b.get('/app/favourites').text)

    def test_one_customers_favourites_are_their_own(self):
        a, other = self.browser(), self.browser()
        a.post('/app/favourites/r1', data={'action': 'add'})
        self.assertIn('No favourites yet', other.get('/app/favourites').text)
        self.assertIn('aria-pressed="false"', self.heart(other.get('/app/restaurants/r1').text))

    def test_a_customer_can_keep_only_so_many(self):
        b = self.browser()
        uid = self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]
        with self.engine.begin() as c:
            ids = [f'cap{i}' for i in range(favourites.MAX_FAVOURITES)]
            for rid in ids:
                c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps) "
                                  "VALUES (:i, 'owner-1', :i, 1000) ON CONFLICT DO NOTHING"), {'i': rid})
                c.execute(sa.text('INSERT INTO favourite_restaurants (customer_id, restaurant_id) VALUES (:u, :r)'),
                          {'u': uid, 'r': rid})
        r = b.post('/app/favourites/r1', data={'action': 'add'})
        self.assertEqual(r.status_code, 409)
        self.assertIn(str(favourites.MAX_FAVOURITES), r.text)

    def test_the_api_lists_adds_and_removes_favourites(self):
        token = self.api_token(self.phone())
        self.assertEqual(self.api(token, 'GET', '/favourites').json(), {'restaurants': []})
        self.assertEqual(self.api(token, 'PUT', '/favourites/r1').status_code, 204)
        self.assertEqual(self.api(token, 'PUT', '/favourites/r1').status_code, 204)
        got = self.api(token, 'GET', '/favourites').json()['restaurants']
        self.assertEqual([(r['id'], r['name']) for r in got], [('r1', 'Imizi Kitchen')])
        self.assertEqual(self.api(token, 'PUT', '/favourites/nope').status_code, 404)
        self.assertEqual(self.api(token, 'DELETE', '/favourites/r1').status_code, 204)
        self.assertEqual(self.api(token, 'GET', '/favourites').json(), {'restaurants': []})
        owner = self.api_token('+250788300002')
        self.assertEqual(self.api(owner, 'GET', '/favourites').status_code, 403)

    def test_only_the_customer_site_serves_favourites(self):
        for site in ('restaurant', 'courier', 'admin'):
            app = create_app(self.engine, self.auth, provider=self.provider, surface=site)
            with self.subTest(site=site):
                self.assertEqual(client(app).get('/app/favourites').status_code, 404)
                self.assertEqual(client(app).get('/favourites').status_code, 404)


if __name__ == '__main__':
    unittest.main()
