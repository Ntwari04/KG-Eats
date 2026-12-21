"""Dish photos a restaurant owner uploads (migration 0024, app/dish_photos.py).

The photo is checked by its bytes (JPEG, PNG or WebP), capped by menu.json's photo_max_bytes, then shrunk to at most
photo_max_side_px on its longer side and saved as a JPEG without its metadata (no location from the phone). It replaces
any earlier photo of the dish, and is then shown wherever the dish appears. Its public address is served only from dish_photos,
so it can never hand out a courier's identity photo. Pure checks always run; the rest need Postgres.
"""
import io
import re
import sys
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import menu  # noqa: E402
from test_documents import JPEG, PNG  # noqa: E402
from test_web import NEAR, NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None


def picture(fmt='JPEG', size=(64, 48), mode='RGB', exif=None):
    """A real, decodable picture made on the spot."""
    out = io.BytesIO()
    colour = {'RGBA': (200, 80, 40, 0), 'L': 128}.get(mode, (200, 80, 40))
    Image.new(mode, size, colour).save(out, fmt, **({'exif': exif} if exif is not None else {}))
    return out.getvalue()


def opened(data):
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


class PureTests(unittest.TestCase):
    def test_the_photo_limit_comes_from_config(self):
        cfg = menu.load_menu_config()
        self.assertEqual(cfg.photo_max_bytes, 8_000_000)
        self.assertEqual(cfg.photo_max_side_px, 1200)
        self.assertEqual(cfg.photo_quality, 82)

    def test_shrinking_keeps_the_shape_caps_the_side_and_drops_the_metadata(self):
        from app import dish_photos
        exif = Image.Exif()
        exif[0x0110] = 'Phone model'  # any tag: none may survive
        exif[0x8825] = {2: (1.0, 57.0, 0.0)}  # GPS
        big = picture(size=(4000, 3000), exif=exif)
        small = opened(dish_photos.shrink(big, 1200, 82))
        self.assertEqual((small.format, small.size), ('JPEG', (1200, 900)))
        self.assertEqual(dict(small.getexif()), {})
        tall = opened(dish_photos.shrink(picture('PNG', size=(600, 2400)), 1200, 82))
        self.assertEqual(tall.size, (300, 1200))
        tiny = opened(dish_photos.shrink(picture(size=(40, 30)), 1200, 82))
        self.assertEqual(tiny.size, (40, 30))  # never blown up

    def test_a_phone_photo_turned_on_its_side_is_stood_upright(self):
        from app import dish_photos
        exif = Image.Exif()
        exif[0x0112] = 6  # the camera was turned: show it rotated 90 degrees
        upright = opened(dish_photos.shrink(picture(size=(400, 300), exif=exif), 1200, 82))
        self.assertEqual(upright.size, (300, 400))

    def test_see_through_parts_become_white_not_black(self):
        from app import dish_photos
        flat = opened(dish_photos.shrink(picture('PNG', size=(20, 20), mode='RGBA'), 1200, 82))
        self.assertEqual(flat.mode, 'RGB')
        self.assertGreater(min(flat.getpixel((10, 10))), 240)

    def test_unreadable_or_enormous_pictures_are_refused(self):
        from app import dish_photos, documents
        for label, data in {'cut short': picture()[:200], 'not a picture': b'\xff\xd8\xff' + b'x' * 50}.items():
            with self.subTest(label), self.assertRaises(documents.UnsupportedType):
                dish_photos.shrink(data, 1200, 82)
        with self.assertRaises(documents.UnsupportedType):  # a small file that opens into a huge image
            dish_photos.shrink(picture('PNG', size=(9000, 9000), mode='L'), 1200, 82)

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
        self.assertIn('JPEG, PNG or WebP, up to 8 MB', html)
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
        self.upload(self.owner_browser(), data=picture('PNG', size=(2400, 1800)), name='dish.png')
        r = client(self.app).get(f'/app/dish-photos/{self.photo_id()}')  # no sign-in: it is on a public menu
        self.assertEqual((r.status_code, r.headers['content-type']), (200, 'image/jpeg'))
        self.assertEqual(opened(r.content).size, (1200, 900))  # shrunk on the way in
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
        self.upload(owner, data=picture(), name='better.jpg')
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
        cases = {'too big': (PNG + b'\x00' * 8_000_000, 413, 'too large: the limit is 8 MB'),
                 'unreadable': (picture()[:200], 415, 'could not read that photo'),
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
                                    files={'file': ('d.png', PNG + b'\x00' * 8_000_000, 'image/png')})
        self.assertEqual(big.status_code, 413)
        listed = client(self.app).get('/restaurant/menu', headers={'Authorization': f'Bearer {token}'}).json()
        self.assertEqual({d['id']: d['photo_url'] for d in listed}['m1'], f'/app/dish-photos/{self.photo_id()}')


if __name__ == '__main__':
    unittest.main()
