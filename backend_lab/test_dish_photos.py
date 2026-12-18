"""Dish photos a restaurant owner uploads (migration 0024, app/dish_photos.py).

The photo is checked by its bytes (JPEG, PNG or WebP), capped by menu.json's photo_max_bytes, replaces any earlier
photo of the dish, and is then shown wherever the dish appears. Its public address is served only from dish_photos,
so it can never hand out a courier's identity photo. Pure checks always run; the rest need Postgres.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import menu  # noqa: E402
from test_documents import JPEG, PNG  # noqa: E402
from test_web import NEAR, NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None


class PureTests(unittest.TestCase):
    def test_the_photo_limit_comes_from_config(self):
        self.assertEqual(menu.load_menu_config().photo_max_bytes, 1_500_000)

    def test_the_photo_limit_must_be_sensible(self):
        for bad in (0, -1, 1.5, 30_000_000):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                menu.MenuConfig(price_step_rwf=100, min_price_rwf=500, max_price_rwf=1_000_000, photo_max_bytes=bad)


@unittest.skipUnless(READY, SKIP)
class DishPhotoTests(PageHarness, unittest.TestCase):
    def owner_browser(self, phone='+250788300002'):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token(phone))
        return b

    def upload(self, b, item='m1', data=PNG, name='dish.png'):
        return b.post(f'/app/restaurant/menu/{item}/photo', files={'photo': (name, data, 'image/png')})

    def photo_id(self, item='m1'):
        with self.engine.connect() as c:
            found = c.execute(sa.text('SELECT id FROM dish_photos WHERE item_id = :i'), {'i': item}).scalar()
        return str(found) if found else None

    def tearDown(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM dish_photos'))

    def test_the_menu_card_has_a_photo_form_that_says_the_rules(self):
        html = self.owner_browser().get('/app/restaurant/menu').text
        form = re.search(r'(?s)<form[^>]*action="/app/restaurant/menu/m1/photo".*?</form>', html).group(0)
        self.assertIn('enctype="multipart/form-data"', form)
        self.assertRegex(form, r'<input[^>]*type="file"[^>]*name="photo"[^>]*accept="image/jpeg,image/png,image/webp"')
        self.assertIn('JPEG, PNG or WebP, up to 1.5 MB', html)
        self.assertIn('Add a photo', html)

    def test_an_uploaded_photo_shows_everywhere_the_dish_does(self):
        owner = self.owner_browser()
        r = self.upload(owner)
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/restaurant/menu#dish-m1'))
        pid = self.photo_id()
        url = f'/app/dish-photos/{pid}'
        menu_page = owner.get('/app/restaurant/menu').text
        self.assertIn(f'src="{url}"', menu_page)
        self.assertIn('Change photo', menu_page)
        b = self.browser()
        self.assertIn(f'src="{url}"', b.get('/app/restaurants/r1').text)
        self.assertIn(f'src="{url}"', b.get('/app/restaurants/r1/dishes/m1').text)
        self.assertIn(f'alt="Isombe"', b.get('/app/restaurants/r1/dishes/m1').text)
        self.assertIn(f'src="{url}"', b.get('/app/discover').text)
        b.post('/app/cart/add', data={'restaurant_id': 'r1', 'item_id': 'm1'})
        self.assertIn(f'src="{url}"', b.get('/app/cart').text)
        # Brochettes still has its matched photo, and a dish with neither keeps its letter tile
        self.assertIn('src="/app/static/food/promo-skewers.jpg"', b.get('/app/restaurants/r1').text)

    def test_the_photo_is_served_as_a_picture_and_cached_for_good(self):
        self.upload(self.owner_browser(), data=JPEG, name='dish.jpg')
        r = client(self.app).get(f'/app/dish-photos/{self.photo_id()}')  # no sign-in: it is on a public menu
        self.assertEqual((r.status_code, r.content, r.headers['content-type']), (200, JPEG, 'image/jpeg'))
        self.assertEqual(r.headers['x-content-type-options'], 'nosniff')
        self.assertIn('immutable', r.headers['cache-control'])
        self.assertIn('public', r.headers['cache-control'])

    def test_the_photo_address_works_on_every_site(self):
        self.upload(self.owner_browser())
        from app.api import create_app
        for surface in ('customer', 'restaurant', 'courier', 'admin'):
            site = create_app(self.engine, self.auth, lambda: NOW, surface=surface)
            with self.subTest(surface=surface):
                self.assertEqual(client(site).get(f'/app/dish-photos/{self.photo_id()}').status_code, 200)

    def test_a_new_photo_replaces_the_old_one_under_a_new_address(self):
        owner = self.owner_browser()
        self.upload(owner)
        first = self.photo_id()
        self.upload(owner, data=JPEG, name='better.jpg')
        second = self.photo_id()
        self.assertNotEqual(first, second)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(sa.text("SELECT count(*) FROM dish_photos WHERE item_id = 'm1'")).scalar(), 1)
        self.assertEqual(client(self.app).get(f'/app/dish-photos/{first}').status_code, 404)

    def test_the_owner_can_remove_the_photo(self):
        owner = self.owner_browser()
        self.upload(owner)
        r = owner.post('/app/restaurant/menu/m1/photo/remove')
        self.assertEqual(r.status_code, 303)
        self.assertIsNone(self.photo_id())
        self.assertIn('<span class="menu-letter" aria-hidden="true">I</span>', owner.get('/app/restaurant/menu').text)

    def test_bad_photos_are_refused_with_a_clear_message(self):
        owner = self.owner_browser()
        cases = {'too big': (PNG + b'\x00' * 1_500_000, 413, 'too large: the limit is 1.5 MB'),
                 'not a picture': (b'<html><script>alert(1)</script>', 415, 'JPEG, PNG or WebP'),
                 'renamed page': (b'GIF89a not allowed', 415, 'JPEG, PNG or WebP')}
        for label, (data, status, words) in cases.items():
            with self.subTest(label):
                r = self.upload(owner, data=data)
                self.assertEqual(r.status_code, status)
                self.assertIn(words, r.text)
                self.assertIsNone(self.photo_id())
        r = owner.post('/app/restaurant/menu/m1/photo', files={'photo': ('', b'', 'application/octet-stream')})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Choose a photo', r.text)

    def test_nobody_changes_the_photo_of_someone_elses_dish(self):
        other = self.owner_browser('+250788300003')
        self.assertEqual(self.upload(other, item='m1').status_code, 404)
        self.assertEqual(self.upload(other, item='nope').status_code, 404)
        self.assertEqual(self.upload(self.browser(), item='m1').status_code, 403)
        self.assertIsNone(self.photo_id())
        self.upload(self.owner_browser())
        self.assertEqual(other.post('/app/restaurant/menu/m1/photo/remove').status_code, 404)
        self.assertIsNotNone(self.photo_id())

    def test_the_change_is_recorded(self):
        self.upload(self.owner_browser())
        with self.engine.connect() as c:
            events = c.execute(sa.text("SELECT event FROM catalog_events WHERE subject_id = 'm1' "
                                       "AND event LIKE 'photo%' ORDER BY id")).scalars().all()
        self.assertEqual(events[-1], 'photo_changed')

    def test_a_courier_document_is_never_served_as_a_dish_photo(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('ph-c', 'customer', '+250788399999') "
                              'ON CONFLICT DO NOTHING'))
            doc = c.execute(sa.text("INSERT INTO uploaded_files (owner_id, kind, content_type, size_bytes, sha256, data, "
                                    "uploaded_at) VALUES ('ph-c', 'id', 'image/png', :s, 'x', :d, :n) RETURNING id"),
                            {'s': len(PNG), 'd': PNG, 'n': NOW}).scalar()
        self.assertEqual(client(self.app).get(f'/app/dish-photos/{doc}').status_code, 404)
        self.assertEqual(client(self.app).get('/app/dish-photos/not-a-uuid').status_code, 404)

    def test_the_api_takes_a_photo_too(self):
        token = self.known_token('+250788300002')
        r = client(self.app).post('/restaurant/menu/m1/photo', headers={'Authorization': f'Bearer {token}'},
                                  files={'file': ('d.png', PNG, 'image/png')})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()['url'], f'/app/dish-photos/{self.photo_id()}')
        big = client(self.app).post('/restaurant/menu/m1/photo', headers={'Authorization': f'Bearer {token}'},
                                    files={'file': ('d.png', PNG + b'\x00' * 1_500_000, 'image/png')})
        self.assertEqual(big.status_code, 413)
        listed = client(self.app).get('/restaurant/menu', headers={'Authorization': f'Bearer {token}'}).json()
        self.assertEqual({d['id']: d['photo_url'] for d in listed}['m1'], f'/app/dish-photos/{self.photo_id()}')


if __name__ == '__main__':
    unittest.main()
