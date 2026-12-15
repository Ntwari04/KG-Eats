"""Dish details (the kit's Food Details screen): description, ingredients, prep time and real ratings.

- A dish's description and ingredients are written by the restaurant that owns it, and nobody else.
- Prep time belongs to the restaurant (5 to 180 minutes, the limit 0019 already enforces).
- A rating is never made up: it is the average of the stars customers gave after a delivered order, and a
  restaurant with no reviews shows none. One review per order, only by that order's customer, only once delivered.
The pure tests always run; the database tests need Postgres (see pg_testdb.py).
"""
import sys
import unittest
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import dish_details  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app.delivery import DeliveryConfig
    from app.placement import place_order
    from app.pricing import load_pricing_config


class IngredientParsingTests(unittest.TestCase):
    def test_commas_and_new_lines_split_and_spaces_are_trimmed(self):
        self.assertEqual(dish_details.parse_ingredients(' Lettuce, onion ,\nCheese\r\n, tomato '),
                         ['Lettuce', 'onion', 'Cheese', 'tomato'])

    def test_empty_means_none(self):
        for raw in ('', '   ', ',,', None):
            self.assertEqual(dish_details.parse_ingredients(raw), [])

    def test_duplicates_are_dropped_ignoring_case_and_the_first_spelling_wins(self):
        self.assertEqual(dish_details.parse_ingredients('Onion, onion, ONION, Salt'), ['Onion', 'Salt'])

    def test_limits(self):
        self.assertEqual(len(dish_details.parse_ingredients(','.join(f'i{n}' for n in range(12)))), 12)
        with self.assertRaises(ValueError):
            dish_details.parse_ingredients(','.join(f'i{n}' for n in range(13)))
        self.assertEqual(dish_details.parse_ingredients('x' * 30), ['x' * 30])
        with self.assertRaises(ValueError):
            dish_details.parse_ingredients('x' * 31)

    def test_control_characters_are_refused(self):
        for raw in ('salt\x00', 'a\x07b', 'salt\ttab'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                dish_details.parse_ingredients(raw)

    def test_description_rules(self):
        self.assertEqual(dish_details.check_description('  Tender goat.  '), 'Tender goat.')
        self.assertEqual(dish_details.check_description(''), '')
        self.assertEqual(dish_details.check_description('x' * 400), 'x' * 400)
        for bad in ('x' * 401, 'a\x00b', 5, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dish_details.check_description(bad)

    def test_category_rules(self):
        self.assertEqual(dish_details.check_category('  Chicken  '), 'Chicken')
        self.assertEqual(dish_details.check_category('Fast Food'), 'Fast Food')
        self.assertEqual(dish_details.check_category('x' * 30), 'x' * 30)
        for bad in ('', '   ', 'x' * 31, 'a\x00b', 5, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dish_details.check_category(bad)

    def test_prep_time_rules(self):
        for ok in (5, 25, 180):
            self.assertEqual(dish_details.check_prep_time(ok), ok)
        for bad in (4, 181, 0, -5, 12.5, True, '25', None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dish_details.check_prep_time(bad)

    def test_stars_rules(self):
        for ok in (1, 2, 3, 4, 5):
            self.assertEqual(dish_details.check_stars(ok), ok)
        for bad in (0, 6, -1, 4.5, True, '5', None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dish_details.check_stars(bad)

    def test_average_in_tenths_rounds_half_up_and_stays_in_range(self):
        self.assertEqual(dish_details.average_tenths(0, 0), None)
        self.assertEqual(dish_details.average_tenths(5, 1), 50)
        self.assertEqual(dish_details.average_tenths(9, 2), 45)   # 4.5
        self.assertEqual(dish_details.average_tenths(14, 3), 47)  # 4.666...
        self.assertEqual(dish_details.average_tenths(10, 3), 33)  # 3.333...
        self.assertEqual(dish_details.average_tenths(1, 1), 10)
        self.assertGreaterEqual(dish_details.average_tenths(1, 1), 10)

    def test_a_rating_reads_as_one_decimal(self):
        self.assertEqual(dish_details.rating_text(47), '4.7')
        self.assertEqual(dish_details.rating_text(50), '5.0')
        self.assertEqual(dish_details.rating_text(None), None)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class DishDetailsDbTests(unittest.TestCase):
    CITY = (-1.9441, 30.0619)

    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        cls.pricing = load_pricing_config()
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role) VALUES ('c1','customer'),('c2','customer'),('c3','customer'),"
                              "('o1','restaurant'),('o2','restaurant')"))
            c.execute(sa.text("INSERT INTO restaurants (id, owner_id, name, commission_bps, lat, lng) VALUES "
                              "('r1','o1','Imizi Kitchen',1500,:a,:b),('r2','o2','Other Place',1500,:a,:b)"),
                      {'a': cls.CITY[0], 'b': cls.CITY[1]})

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            for t in ('order_reviews', 'order_items', 'order_events', 'orders', 'menu_items'):
                c.execute(sa.text(f'DELETE FROM {t}'))
            c.execute(sa.text('UPDATE restaurants SET rating_tenths = NULL, prep_time_minutes = 25'))
            c.execute(sa.text("INSERT INTO menu_items (id, restaurant_id, name, price_rwf, available) VALUES "
                              "('m1','r1','Isombe',4500,true),('m2','r2','Burger',6500,true)"))

    def deliver(self, customer='c1', key='review-key-1', status='delivered'):
        with self.engine.begin() as c:
            order = place_order(c, customer, 'r1', [{'item_id': 'm1', 'quantity': 1}], 'Kimironko market', 1300, 0,
                                key, self.pricing)
            oid = order['id']
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text('UPDATE orders SET status = :s WHERE id = :i'), {'s': status, 'i': oid})
        return oid

    def review(self, user, order, stars):
        with self.engine.begin() as c:
            return dish_details.review_order(c, user, order, stars)

    def get(self, rid='r1', item='m1'):
        with self.engine.connect() as c:
            return dish_details.get_dish(c, rid, item)

    # --- what the customer sees ---------------------------------------------------------------------------
    def test_a_fresh_dish_has_no_rating_no_description_no_ingredients_and_the_default_prep_time(self):
        d = self.get()
        self.assertEqual((d['name'], d['price_rwf'], d['available'], d['restaurant_name']),
                         ('Isombe', 4500, True, 'Imizi Kitchen'))
        self.assertEqual((d['description'], d['ingredients'], d['rating_tenths'], d['review_count']), ('', [], None, 0))
        self.assertEqual(d['prep_time_minutes'], 25)

    def test_a_dish_must_belong_to_that_restaurant(self):
        for rid, item in (('r1', 'm2'), ('r2', 'm1'), ('r1', 'nope'), ('nope', 'm1')):
            with self.subTest(rid=rid, item=item), self.assertRaises(dish_details.DishNotFound):
                self.get(rid, item)

    # --- owner edits --------------------------------------------------------------------------------------
    def test_the_owner_writes_description_and_ingredients(self):
        with self.engine.begin() as c:
            dish_details.update_details(c, 'o1', 'm1', 'Cassava leaves with aubergine.', 'Cassava leaves, Onion, aubergine')
        d = self.get()
        self.assertEqual(d['description'], 'Cassava leaves with aubergine.')
        self.assertEqual(d['ingredients'], ['Cassava leaves', 'Onion', 'aubergine'])

    def test_another_owner_or_a_customer_cannot_edit_and_gets_the_same_answer_as_a_missing_dish(self):
        for who in ('o2', 'c1'):
            with self.subTest(who=who), self.assertRaises((dish_details.DishNotFound, PermissionError)), self.engine.begin() as c:
                dish_details.update_details(c, who, 'm1', 'hacked', 'x')
        with self.assertRaises(dish_details.DishNotFound), self.engine.begin() as c:
            dish_details.update_details(c, 'o1', 'nope', 'x', 'x')
        self.assertEqual(self.get()['description'], '')

    def test_a_bad_edit_changes_nothing(self):
        with self.engine.begin() as c:
            dish_details.update_details(c, 'o1', 'm1', 'Keep me', 'Salt')
        for desc, ing in (('x' * 401, 'Salt'), ('fine', ','.join(f'i{n}' for n in range(13))), ('fine', 'a\x00')):
            with self.subTest(desc=desc[:5], ing=ing[:5]), self.assertRaises(ValueError), self.engine.begin() as c:
                dish_details.update_details(c, 'o1', 'm1', desc, ing)
        d = self.get()
        self.assertEqual((d['description'], d['ingredients']), ('Keep me', ['Salt']))

    def test_the_owner_sets_prep_time_for_their_own_restaurant_only(self):
        with self.engine.begin() as c:
            dish_details.set_prep_time(c, 'o1', 'r1', 40)
        self.assertEqual(self.get()['prep_time_minutes'], 40)
        for who, rid, minutes in (('o2', 'r1', 10), ('c1', 'r1', 10)):
            with self.subTest(who=who), self.assertRaises((dish_details.DishNotFound, PermissionError)), self.engine.begin() as c:
                dish_details.set_prep_time(c, who, rid, minutes)
        with self.assertRaises(ValueError), self.engine.begin() as c:
            dish_details.set_prep_time(c, 'o1', 'r1', 3)
        self.assertEqual(self.get()['prep_time_minutes'], 40)

    # --- reviews ------------------------------------------------------------------------------------------
    def test_a_review_sets_the_restaurants_rating_as_the_average(self):
        a, b, c3 = self.deliver('c1', 'review-key-1'), self.deliver('c2', 'review-key-2'), self.deliver('c3', 'review-key-3')
        self.assertEqual(self.review('c1', a, 5), {'stars': 5, 'rating_tenths': 50, 'review_count': 1})
        self.assertEqual(self.review('c2', b, 4)['rating_tenths'], 45)
        out = self.review('c3', c3, 4)
        self.assertEqual((out['rating_tenths'], out['review_count']), (43, 3))  # 13/3 = 4.33
        d = self.get()
        self.assertEqual((d['rating_tenths'], d['review_count']), (43, 3))
        self.assertEqual(self.get('r2', 'm2')['rating_tenths'], None)  # another restaurant is untouched

    def test_one_review_per_order(self):
        oid = self.deliver()
        self.review('c1', oid, 5)
        with self.assertRaises(dish_details.AlreadyReviewed):
            self.review('c1', oid, 1)
        self.assertEqual(self.get()['rating_tenths'], 50)

    def test_only_the_orders_customer_can_review_and_only_when_delivered(self):
        oid = self.deliver()
        with self.assertRaises(dish_details.OrderNotReviewable):
            self.review('c2', oid, 5)  # somebody else's order: same answer as a missing one
        with self.assertRaises(dish_details.OrderNotReviewable):
            self.review('c1', 'no-such-order', 5)
        for status in ('placed', 'accepted', 'preparing', 'ready', 'picked_up', 'cancelled'):
            with self.subTest(status=status):
                other = self.deliver('c1', f'review-key-{status}', status)
                with self.assertRaises(dish_details.OrderNotReviewable):
                    self.review('c1', other, 5)
        self.assertEqual(self.get()['review_count'], 0)

    def test_bad_stars_are_refused_and_nothing_is_stored(self):
        oid = self.deliver()
        for bad in (0, 6, 3.5, True, '5', None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.review('c1', oid, bad)
        self.assertEqual(self.get()['review_count'], 0)
        self.assertEqual(self.review('c1', oid, 3)['rating_tenths'], 30)  # still reviewable

    def test_the_review_status_of_an_order(self):
        oid = self.deliver()
        with self.engine.connect() as c:
            self.assertEqual(dish_details.order_review(c, 'c1', oid), None)
        self.review('c1', oid, 4)
        with self.engine.connect() as c:
            self.assertEqual(dish_details.order_review(c, 'c1', oid), 4)
            self.assertEqual(dish_details.order_review(c, 'c2', oid), None)


if __name__ == '__main__':
    unittest.main()
