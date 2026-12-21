"""Restaurant ratings in public: the average and the number of ratings on Home, the restaurant page and Favourites,
a Top rated filter, and the customers' comments (first name only) on the restaurant page.

A restaurant shows "New" until it has enough ratings (config/reviews.json), so one early rating cannot sink or lift
it. Admins can hide a comment; its stars still count. Restaurants read every comment about them on a Reviews page.

Needs Postgres like the page tests.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
    from app import dish_details, reviews
except ImportError:
    sa = None


@unittest.skipUnless(READY, SKIP)
class RatingTests(PageHarness, unittest.TestCase):
    def setUp(self):
        with self.engine.begin() as c:  # every test starts with no ratings at all
            c.execute(sa.text('DELETE FROM order_reviews'))
            c.execute(sa.text('UPDATE restaurants SET rating_tenths = NULL'))

    def rate(self, stars, comment=None, name='Aline Uwase', restaurant='r1', item='m1'):
        """A customer named `name` orders, gets it delivered and rates it. Returns the order id."""
        b = self.browser()
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE users SET full_name = :n WHERE phone = :p'), {'n': name, 'p': b.phone})
        self.add(b, item, restaurant)
        r, _ = self.place(b)
        self.assertEqual(r.status_code, 303, r.text)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.pay(b, oid)
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status = 'delivered' WHERE id = :o"), {'o': oid})
            uid = c.execute(sa.text('SELECT id FROM users WHERE phone = :p'), {'p': b.phone}).scalar()
            dish_details.review_order(c, uid, oid, stars, comment)
        return oid

    def card(self, html, restaurant='r1'):
        return re.search(rf'(?s)<a class="kit-card" href="/app/restaurants/{restaurant}">.*?</a>', html).group(0)

    def admin_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        return b

    def owner_browser(self, phone='+250788300002'):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token(phone))
        return b

    # --- the threshold ----------------------------------------------------------------------------------
    def test_the_config_sets_how_many_ratings_before_an_average_shows(self):
        cfg = reviews.load_reviews_config()
        self.assertEqual((cfg.min_ratings_shown, cfg.comments_shown), (3, 10))
        self.assertEqual(reviews.shown(45, 2, cfg), None)
        self.assertEqual(reviews.shown(45, 3, cfg), '4.5')
        self.assertEqual(reviews.shown(None, 0, cfg), None)

    def test_a_restaurant_with_few_ratings_shows_new_then_its_average(self):
        b = self.browser()
        self.assertIn('>New<', self.card(b.get('/app/').text))
        self.rate(5)
        self.rate(4)
        self.assertIn('>New<', self.card(b.get('/app/').text))
        self.rate(4)  # 13 stars over 3: 4.3
        card = self.card(b.get('/app/').text)
        self.assertNotIn('>New<', card)
        self.assertRegex(card, r'<span class="kit-rating" role="img" aria-label="Rated 4\.3 out of 5 from 3 ratings">')
        self.assertIn('4.3', card)
        self.assertIn('(3)', card)

    def test_the_restaurant_page_shows_the_rating(self):
        for stars in (5, 5, 4):
            self.rate(stars)
        html = self.browser().get('/app/restaurants/r1').text
        self.assertRegex(html, r'aria-label="Rated 4\.7 out of 5 from 3 ratings"')

    def test_favourites_show_the_rating(self):
        for stars in (3, 3, 3):
            self.rate(stars)
        b = self.browser()
        b.post('/app/favourites/r1', data={'action': 'add', 'next': '/app/'})
        self.assertRegex(b.get('/app/favourites').text, r'aria-label="Rated 3\.0 out of 5 from 3 ratings"')

    def test_top_rated_puts_the_best_rated_first_and_the_new_ones_after(self):
        with self.engine.begin() as c:  # a second restaurant near the customer, rated higher
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) "
                              "SELECT 'r5', 'owner-1', 'Top Spot', 1500, lat, lng FROM restaurants WHERE id = 'r1' "
                              "ON CONFLICT (id) DO NOTHING"))
            c.execute(sa.text("INSERT INTO menu_items (id, restaurant_id, name, price_rwf, available) "
                              "VALUES ('m5', 'r5', 'Sambaza', 4000, true) ON CONFLICT (id) DO NOTHING"))
        self.addCleanup(self.drop_r5)
        for stars in (4, 4, 4):
            self.rate(stars)
        for stars in (5, 5, 5):
            self.rate(stars, restaurant='r5', item='m5')
        b = self.browser()
        html = b.get('/app/?s=top').text
        self.assertIn('aria-current="true">Top rated</a>', html)
        order = re.findall(r'<a class="kit-card" href="/app/restaurants/([^"]+)">', html)
        self.assertEqual(order[:2], ['r5', 'r1'])
        with self.engine.begin() as c:
            c.execute(sa.text("DELETE FROM order_reviews WHERE restaurant_id = 'r1'"))
            c.execute(sa.text("UPDATE restaurants SET rating_tenths = NULL WHERE id = 'r1'"))
        order = re.findall(r'<a class="kit-card" href="/app/restaurants/([^"]+)">', b.get('/app/?s=top').text)
        self.assertEqual(order[0], 'r5')  # rated before new

    def drop_r5(self):
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))  # audit rows are append-only
            for table in ('order_reviews', 'payments', 'order_items', 'order_events'):
                c.execute(sa.text(f"DELETE FROM {table} WHERE order_id IN (SELECT id FROM orders WHERE restaurant_id = 'r5')"))
            c.execute(sa.text("DELETE FROM orders WHERE restaurant_id = 'r5'"))
            c.execute(sa.text("DELETE FROM menu_items WHERE restaurant_id = 'r5'"))
            c.execute(sa.text("DELETE FROM restaurants WHERE id = 'r5'"))

    # --- comments ---------------------------------------------------------------------------------------
    def test_the_restaurant_page_lists_comments_with_first_names_newest_first(self):
        self.rate(5, 'Lovely isombe, still hot.', name='Aline Uwase')
        self.rate(4)  # stars only: not listed
        self.rate(2, 'Took an hour.', name='Eric Mugisha')
        html = self.browser().get('/app/restaurants/r1').text
        section = re.search(r'(?s)<section class="reviews"[^>]*>.*?</section>', html).group(0)
        self.assertIn('Lovely isombe, still hot.', section)
        self.assertIn('Took an hour.', section)
        self.assertLess(section.index('Took an hour.'), section.index('Lovely isombe'))
        self.assertIn('Aline', section)
        self.assertNotIn('Uwase', section)
        self.assertNotIn('Mugisha', section)
        self.assertEqual(section.count('class="review"'), 2)

    def test_a_customer_with_no_name_is_shown_as_a_customer(self):
        self.rate(5, 'Great.', name=None)
        section = re.search(r'(?s)<section class="reviews"[^>]*>.*?</section>',
                            self.browser().get('/app/restaurants/r1').text).group(0)
        self.assertIn('A customer', section)

    def test_comments_are_escaped(self):
        self.rate(1, '<script>alert(1)</script>')
        html = self.browser().get('/app/restaurants/r1').text
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;', html)

    def test_a_restaurant_with_no_comments_says_so(self):
        html = self.browser().get('/app/restaurants/r1').text
        self.assertIn('No reviews yet', html)

    def test_only_the_newest_comments_show(self):
        for n in range(12):
            self.rate(4, f'Comment number {n}.')
        section = re.search(r'(?s)<section class="reviews"[^>]*>.*?</section>',
                            self.browser().get('/app/restaurants/r1').text).group(0)
        self.assertEqual(section.count('class="review"'), 10)
        self.assertIn('Comment number 11.', section)
        self.assertNotIn('Comment number 0.', section)

    # --- admin moderation -------------------------------------------------------------------------------
    def test_an_admin_can_hide_a_comment_and_its_stars_still_count(self):
        oid = self.rate(1, 'Rude words here.')
        self.rate(5)
        self.rate(5)
        admin = self.admin_browser()
        page = admin.get('/app/admin/reviews').text
        self.assertIn('Rude words here.', page)
        self.assertIn(f'action="/app/admin/reviews/{oid}/hide"', page)
        self.assertEqual(admin.post(f'/app/admin/reviews/{oid}/hide').status_code, 303)
        html = self.browser().get('/app/restaurants/r1').text
        self.assertNotIn('Rude words here.', html)
        self.assertRegex(html, r'aria-label="Rated 3\.7 out of 5 from 3 ratings"')
        self.assertIn(f'action="/app/admin/reviews/{oid}/show"', admin.get('/app/admin/reviews').text)
        self.assertEqual(admin.post(f'/app/admin/reviews/{oid}/show').status_code, 303)
        self.assertIn('Rude words here.', self.browser().get('/app/restaurants/r1').text)

    def test_only_admins_moderate(self):
        oid = self.rate(1, 'Bad.')
        self.assertIn(self.owner_browser().post(f'/app/admin/reviews/{oid}/hide').status_code, (303, 403))
        self.assertIsNone(self.one('SELECT hidden_at FROM order_reviews WHERE order_id = :o', o=oid)[0])
        self.assertEqual(self.admin_browser().post('/app/admin/reviews/nope/hide').status_code, 404)

    # --- the restaurant's own view ----------------------------------------------------------------------
    def test_the_restaurant_reads_every_comment_about_it_including_hidden_ones(self):
        oid = self.rate(2, 'Cold food.')
        self.rate(5, 'Perfect.')
        self.admin_browser().post(f'/app/admin/reviews/{oid}/hide')
        html = self.owner_browser().get('/app/restaurant/reviews').text
        self.assertRegex(html, r'side-link" href="/app/restaurant/reviews"')
        self.assertIn('Cold food.', html)
        self.assertIn('Perfect.', html)
        self.assertIn('Hidden by Kigali Eats', html)
        self.assertNotIn('Cold food.', self.owner_browser('+250788300003').get('/app/restaurant/reviews').text)

    # --- the API ----------------------------------------------------------------------------------------
    def test_the_api_gives_the_rating_and_the_public_comments(self):
        for stars, comment in ((4, 'Good.'), (4, None), (5, None)):
            self.rate(stars, comment)
        token = self.api_token(self.phone())
        from test_web import NEAR
        rows = self.api(token, 'GET', f'/restaurants?lat={NEAR[0]}&lng={NEAR[1]}').json()
        r1 = next(r for r in rows if r['id'] == 'r1')
        self.assertEqual((r1['rating_tenths'], r1['review_count']), (43, 3))
        body = self.api(token, 'GET', '/restaurants/r1/reviews').json()
        self.assertEqual([(c['stars'], c['comment'], c['name']) for c in body['reviews']], [(4, 'Good.', 'Aline')])
        self.assertEqual((body['rating_tenths'], body['review_count']), (43, 3))
        self.assertEqual(self.api(token, 'GET', '/restaurants/nope/reviews').status_code, 404)

    def test_below_the_threshold_the_api_gives_no_average(self):
        self.rate(5)
        token = self.api_token(self.phone())
        from test_web import NEAR
        r1 = next(r for r in self.api(token, 'GET', f'/restaurants?lat={NEAR[0]}&lng={NEAR[1]}').json()
                  if r['id'] == 'r1')
        self.assertEqual((r1['rating_tenths'], r1['review_count']), (None, 1))


if __name__ == '__main__':
    unittest.main()
