"""Admin search: one box in the admin top bar finds orders (by the start of their id), restaurants, couriers and
promo codes, and an order result opens an admin order page with its dishes, money and timeline. Customers are not
searchable and the order page leaves out the customer's address and phone, as the live board does.

These are page tests; they need Postgres like the other page tests.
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
except ImportError:
    sa = None


@unittest.skipUnless(READY, SKIP)
class AdminSearchTests(PageHarness, unittest.TestCase):
    def admin_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300001'))
        return b

    def owner_browser(self):
        b = client(self.app)
        b.cookies.set('ke_session', self.known_token('+250788300002'))
        return b

    def search(self, q):
        return self.admin_browser().get('/app/admin/search', params={'q': q})

    def paid_order(self):
        b = self.browser()
        self.add(b, 'm1')
        r, _ = self.place(b)
        oid = re.search(r'/app/orders/([^/]+)/pay', r.headers['location']).group(1)
        self.pay(b, oid)
        return oid

    # --- who may ---------------------------------------------------------------------------------------------
    def test_only_admins_can_search_or_open_an_order(self):
        oid = self.paid_order()
        for path in ('/app/admin/search?q=imizi', f'/app/admin/orders/{oid}'):
            anon = client(self.app).get(path)
            self.assertEqual((anon.status_code, anon.headers['location']), (303, '/app/sign-in'))
            self.assertEqual(self.browser().get(path).status_code, 403)
            self.assertEqual(self.owner_browser().get(path).status_code, 403)

    def test_the_admin_top_bar_has_the_search_box_and_the_restaurant_one_does_not(self):
        page = self.admin_browser().get('/app/admin/operations').text
        self.assertRegex(page, r'<form class="topbar-search" role="search" action="/app/admin/search" method="get">')
        self.assertIn('<input id="topbar-q" type="search" name="q"', page)
        self.assertNotIn('topbar-search', self.owner_browser().get('/app/restaurant/dashboard').text)

    # --- what it finds ---------------------------------------------------------------------------------------
    def test_an_empty_or_short_query_just_shows_the_box(self):
        for q in ('', ' ', 'a'):
            with self.subTest(q=q):
                r = self.search(q)
                self.assertEqual(r.status_code, 200)
                self.assertIn('Type at least 2 characters', r.text)
                self.assertNotIn('class="search-group"', r.text)

    def test_an_order_is_found_by_the_start_of_its_id_and_opens_its_page(self):
        oid = self.paid_order()
        for q in (oid[:8], oid[:8].upper(), f'#{oid[:8]}'):
            with self.subTest(q=q):
                page = self.search(q).text
                self.assertIn(f'href="/app/admin/orders/{oid}"', page)
                self.assertIn('Imizi Kitchen', page)

    def test_restaurants_are_found_by_any_part_of_their_name(self):
        page = self.search('mizi').text
        self.assertIn('Imizi Kitchen', page)
        self.assertNotIn('Far Away Grill', page)
        self.assertIn('href="/app/admin/settings#commissions"', page)

    def test_couriers_are_found_by_name_or_phone(self):
        token = self.courier_token()
        uid = self.api(token, 'GET', '/me').json()['id']
        phone = self.one('SELECT phone FROM users WHERE id = :i', i=uid)[0]
        for q in ('jean cl', phone[-6:]):
            with self.subTest(q=q):
                self.assertIn(f'href="/app/admin/couriers/{uid}"', self.search(q).text)

    def test_promo_codes_are_found_by_code(self):
        with self.engine.begin() as c:
            c.execute(sa.text("DELETE FROM promo_codes WHERE code = 'SEARCHME20'"))
            c.execute(sa.text(
                "INSERT INTO promo_codes (id, code, kind, percent_bps, max_discount_rwf, starts_at, ends_at, max_uses, "
                "created_by) VALUES ('promo-search','SEARCHME20','percent',2000,3000,now() - interval '1 day', "
                "now() + interval '9 days',10,'admin-1')"))
        page = self.search('searchme').text
        self.assertIn('SEARCHME20', page)
        self.assertIn('href="/app/admin/promos"', page)

    def test_customers_are_not_searchable(self):
        b = self.browser()
        uid = self.api(b.cookies.get('ke_session'), 'GET', '/me').json()['id']
        phone = self.one('SELECT phone FROM users WHERE id = :i', i=uid)[0]
        page = self.search(phone[-7:]).text
        self.assertNotIn(phone, page)
        self.assertIn('Nothing matches', page)

    def test_like_wildcards_are_plain_characters(self):
        for q in ('%%', '__', '_mizi', 'Imi%'):
            with self.subTest(q=q):
                page = self.search(q).text
                self.assertNotIn('Imizi Kitchen', page)

    def test_odd_input_is_refused_without_a_server_error(self):
        nul = self.search('imizi\x00')  # the app refuses a NUL anywhere in an address before any page runs
        self.assertIn(nul.status_code, (400, 404))
        for q in ('imizi\x07', 'x' * 61):
            with self.subTest(q=repr(q)[:20]):
                r = self.search(q)
                self.assertEqual(r.status_code, 400)
                self.assertIn('role="alert"', r.text)

    # --- the order page --------------------------------------------------------------------------------------
    def test_the_order_page_shows_dishes_money_and_timeline_but_not_the_customer(self):
        oid = self.paid_order()
        owner = self.owner_browser()
        self.assertEqual(owner.post(f'/app/restaurant/orders/{oid}/accept').status_code, 303)
        page = self.admin_browser().get(f'/app/admin/orders/{oid}')
        self.assertEqual(page.status_code, 200)
        html = page.text
        self.assertIn(f'#{oid[:8]}', html)
        self.assertIn('Imizi Kitchen', html)
        self.assertIn('Isombe', html)
        total, commission = self.one('SELECT total_rwf, commission_rwf FROM orders WHERE id = :i', i=oid)
        self.assertIn(f'{total:,} RWF', html)
        self.assertIn(f'{commission:,} RWF', html)
        self.assertIn('Accepted', html)  # the timeline
        self.assertNotIn('Blue gate', html)  # the customer's delivery note
        self.assertNotRegex(html, r'\+2507\d{8}')

    def test_an_unknown_order_is_not_found(self):
        self.assertEqual(self.admin_browser().get('/app/admin/orders/no-such-order').status_code, 404)


if __name__ == '__main__':
    unittest.main()
