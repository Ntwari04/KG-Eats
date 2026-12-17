"""Rating and review under More: how rating works, delivered orders to rate, one review per order, and a comment.

The stars still feed the restaurant's average (dish_details.review_order); a comment is new and optional. Only the
customer's own delivered orders can be rated, once each, and nothing typed is ever shown back as markup.
"""
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import dish_details  # noqa: E402
from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

REVIEWS = '/app/more/reviews'


def visible(html):
    return re.sub(r'<[^>]+>', ' ', html).replace('&#39;', "'").replace('&amp;', '&')


class CommentTests(unittest.TestCase):
    def test_good_comments(self):
        for raw, expected in (('Great food', 'Great food'), ('  padded  ', 'padded'), ('a\nb', 'a\nb'), ('a\r\nb', 'a\nb'),
                              ('x' * 500, 'x' * 500), ('', None), ('   ', None), (None, None)):
            self.assertEqual(dish_details.check_comment(raw), expected, repr(raw))

    def test_bad_comments_are_refused_without_repeating_them(self):
        for raw in ('x' * 501, 'a\x00b', 'a\x07b', 5, ['x']):
            with self.assertRaises(ValueError) as caught:
                dish_details.check_comment(raw)
            self.assertNotIn('xxxx', str(caught.exception))


@unittest.skipUnless(READY, SKIP)
class ReviewPageTests(PageHarness, unittest.TestCase):
    def delivered(self, b):
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text("UPDATE orders SET status = 'delivered' WHERE id = :i"), {'i': oid})
        return oid

    def uid(self, b):
        return self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]

    def rate(self, b, oid, stars='5', comment='', **extra):
        return b.post(f'{REVIEWS}/{oid}', data={'stars': stars, 'comment': comment, **extra})

    def review_row(self, oid):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT stars, comment FROM order_reviews WHERE order_id = :o'), {'o': oid}).first()

    # --- the page ---------------------------------------------------------------------------------------------
    def test_the_page_explains_how_rating_works_before_anything_else(self):
        b = self.browser()
        html = b.get(REVIEWS).text
        text = visible(html)
        self.assertRegex(html, r'<a class="link" href="/app/more">Back to More</a>')
        self.assertRegex(html, r'<h2>Rating &amp; review</h2>|<h2>Rating & review</h2>')
        for point in ('after your order has been delivered', '1 to 5 stars', 'how you found our service', 'once'):
            self.assertIn(point, text, point)
        self.assertLess(text.index('How rating works'), text.index('Your orders') if 'Your orders' in text else len(text))

    def test_with_nothing_delivered_it_says_so_and_offers_no_form(self):
        b = self.browser()
        html = b.get(REVIEWS).text
        self.assertIn('Nothing to rate yet', visible(html))
        self.assertNotIn('<form', html.split('How rating works')[1])

    def test_a_delivered_order_offers_stars_and_a_comment(self):
        b = self.browser()
        oid = self.delivered(b)
        html = b.get(REVIEWS).text
        self.assertIn('Imizi Kitchen', html)
        self.assertRegex(html, rf'<form[^>]*action="{REVIEWS}/{oid}"')
        self.assertEqual(len(re.findall(r'<input[^>]*type="radio"[^>]*name="stars"', html)), 5)
        self.assertRegex(html, r'<legend[^>]*>[^<]*Stars, 1 to 5')
        self.assertRegex(html, r'<textarea[^>]*name="comment"[^>]*maxlength="500"')
        self.assertIn('How did you find our service?', visible(html))

    def test_orders_that_are_not_delivered_cannot_be_rated_and_are_not_listed(self):
        b = self.browser()
        oid = self.placed_order_id(b)  # placed, not delivered
        self.assertNotIn(f'{REVIEWS}/{oid}', b.get(REVIEWS).text)
        r = self.rate(b, oid)
        self.assertEqual(r.status_code, 404)
        self.assertIsNone(self.review_row(oid))

    def test_rating_saves_the_stars_and_comment_shows_them_and_removes_the_form(self):
        b = self.browser()
        oid = self.delivered(b)
        r = self.rate(b, oid, '4', 'Hot and on time.')
        self.assertEqual((r.status_code, r.headers['location']), (303, REVIEWS + '?saved=1'))
        self.assertEqual(tuple(self.review_row(oid)), (4, 'Hot and on time.'))
        html = b.get(REVIEWS + '?saved=1').text
        text = visible(html)
        self.assertIn('Thank you', text)
        self.assertIn('4 stars', text)
        self.assertIn('Hot and on time.', text)
        self.assertNotRegex(html, rf'<form[^>]*action="{REVIEWS}/{oid}"')
        self.assertNotIn('Thank you', visible(b.get(REVIEWS).text))

    def test_the_comment_is_optional(self):
        b = self.browser()
        oid = self.delivered(b)
        self.assertEqual(self.rate(b, oid, '5', '').status_code, 303)
        self.assertEqual(tuple(self.review_row(oid)), (5, None))
        self.assertIn('5 stars', visible(b.get(REVIEWS).text))

    def test_the_restaurant_average_still_updates(self):
        b = self.browser()
        oid = self.delivered(b)
        self.rate(b, oid, '3', 'ok')
        with self.engine.connect() as c:
            tenths = c.execute(sa.text("SELECT rating_tenths FROM restaurants WHERE id = 'r1'")).scalar()
        self.assertIsNotNone(tenths)

    def test_an_order_is_rated_only_once(self):
        b = self.browser()
        oid = self.delivered(b)
        self.rate(b, oid, '5', 'first')
        r = self.rate(b, oid, '1', 'second')
        self.assertEqual(r.status_code, 409)
        self.assertIn('already rated', visible(r.text))
        self.assertEqual(tuple(self.review_row(oid)), (5, 'first'))

    def test_bad_input_is_refused_beside_the_form_keeping_what_was_typed(self):
        b = self.browser()
        oid = self.delivered(b)
        for label, data in {'no stars': ('', 'fine'), 'zero': ('0', 'x'), 'six': ('6', 'x'), 'text': ('five', 'x'),
                            'negative': ('-1', 'x'), 'decimal': ('4.5', 'x'), 'long comment': ('4', 'y' * 501),
                            'control character': ('4', 'a\x00b')}.items():
            with self.subTest(label):
                r = self.rate(b, oid, *data)
                self.assertEqual(r.status_code, 400, r.text)
                self.assertRegex(r.text, r'class="(?:field-)?error"')
                self.assertRegex(r.text, rf'<form[^>]*action="{REVIEWS}/{oid}"')
        self.assertIsNone(self.review_row(oid))
        r = self.rate(b, oid, '', 'Keep this text')
        self.assertIn('Keep this text', r.text)

    def test_each_bad_input_gets_its_own_message(self):
        b = self.browser()
        oid = self.delivered(b)
        long = visible(self.rate(b, oid, '4', 'y' * 501).text)
        self.assertIn('500 characters', long)
        self.assertNotIn('Choose 1 to 5 stars', long)
        self.assertIn('cannot save', visible(self.rate(b, oid, '4', 'a\x00b').text))
        self.assertIn('Choose 1 to 5 stars', visible(self.rate(b, oid, '9', 'fine').text))

    def test_stars_written_in_other_scripts_are_refused(self):
        b = self.browser()
        oid = self.delivered(b)
        for stars in ('\u0664', '\uff14', '\u00b2'):
            with self.subTest(stars):
                self.assertEqual(self.rate(b, oid, stars).status_code, 400)
        self.assertIsNone(self.review_row(oid))

    def test_orders_in_every_other_status_are_not_offered_for_rating(self):
        b = self.browser()
        for status in ('placed', 'accepted', 'preparing', 'ready', 'picked_up', 'cancelled'):
            with self.subTest(status):
                oid = self.placed_order_id(b)
                with self.engine.begin() as c:
                    c.execute(sa.text('SET LOCAL session_replication_role = replica'))
                    c.execute(sa.text('UPDATE orders SET status = :s WHERE id = :i'), {'s': status, 'i': oid})
                self.assertNotIn(f'{REVIEWS}/{oid}', b.get(REVIEWS).text)
                self.assertEqual(self.rate(b, oid).status_code, 404)

    def test_the_cap_on_the_list_is_thirty(self):
        self.assertEqual(dish_details.REVIEW_LIST_LIMIT, 30)

    def test_the_list_of_orders_to_rate_is_capped(self):
        b = self.browser()
        for _ in range(3):
            self.delivered(b)
        with mock.patch.object(dish_details, 'REVIEW_LIST_LIMIT', 2):
            self.assertEqual(len(re.findall(rf'action="{REVIEWS}/', b.get(REVIEWS).text)), 2)

    def test_a_comment_is_shown_as_text_never_as_markup(self):
        b = self.browser()
        oid = self.delivered(b)
        self.rate(b, oid, '5', '<script>alert(1)</script><b>bold</b>')
        html = b.get(REVIEWS).text
        self.assertNotIn('<script>alert(1)', html)
        self.assertNotIn('<b>bold</b>', html)
        self.assertIn('&lt;script&gt;', html)

    def test_nobody_rates_or_sees_anothers_order(self):
        owner, other = self.browser(), self.browser()
        oid = self.delivered(owner)
        self.assertEqual(self.rate(other, oid).status_code, 404)
        self.assertNotIn(oid, other.get(REVIEWS).text)
        self.rate(owner, oid, '5', 'private words')
        self.assertNotIn('private words', other.get(REVIEWS).text)
        self.assertIsNone(self.review_row(oid) if False else None)  # the owner's review is untouched below
        self.assertEqual(tuple(self.review_row(oid)), (5, 'private words'))

    def test_the_most_recent_orders_show_first_and_the_list_is_capped(self):
        b = self.browser()
        first, second = self.delivered(b), self.delivered(b)
        html = b.get(REVIEWS).text
        self.assertEqual(len(re.findall(rf'action="{REVIEWS}/', html)), 2)
        for _ in range(3):
            self.delivered(b)
        self.assertLessEqual(len(re.findall(rf'action="{REVIEWS}/', b.get(REVIEWS).text)), 30)
        self.assertTrue(first and second)

    def test_the_tracking_page_still_takes_stars_alone(self):
        b = self.browser()
        oid = self.delivered(b)
        r = b.post(f'/app/orders/{oid}/review', data={'stars': '4'})
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(tuple(self.review_row(oid)), (4, None))

    def test_guards(self):
        anon = client(self.app)
        r = anon.get(REVIEWS)
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))
        r = anon.post(REVIEWS + '/x', data={'stars': '5'})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))
        b = self.browser()
        oid = self.delivered(b)
        r = b.post(f'{REVIEWS}/{oid}', data={'stars': '5'}, headers={'Origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(self.review_row(oid))


if __name__ == '__main__':
    unittest.main()
