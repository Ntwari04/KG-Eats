"""The customer's bottom bar (Home, Orders, Cart, More) and the More page.

More replaces Account: it shows the customer's profile, an Account section (personal info, wallet,
default delivery address, rating and review), an App settings section (language, WhatsApp number,
about us) and Log out. These tests need Postgres, like the other page tests.
"""
import html
import re
import unittest

from test_web import PageHarness, READY, SKIP, STYLE, client

try:
    import sqlalchemy as sa
except ImportError:
    sa = None


def tab_links(html, label='Main'):
    nav = re.search(rf'<nav class="nav[^"]*" aria-label="{label}">(.*?)</nav>', html, re.S).group(1)
    return re.findall(r'<a href="([^"]+)"([^>]*)>(.*?)</a>', nav, re.S)


def visible(fragment):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', fragment))).strip()


@unittest.skipUnless(READY, SKIP)
class BottomBarTests(PageHarness, unittest.TestCase):
    def test_the_bar_is_home_dishes_cart_orders_more_with_the_cart_in_the_middle(self):
        links = tab_links(self.browser().get('/app/').text)
        self.assertEqual([(h, visible(t)) for h, _, t in links],
                         [('/app/', 'Home'), ('/app/discover', 'Dishes'), ('/app/cart', 'Cart'), ('/app/orders', 'Orders'),
                          ('/app/more', 'More')])
        self.assertIn('nav-cart-bubble', links[2][2])  # the raised cart action
        for _, _, inner in links:
            self.assertRegex(inner, r'<svg class="nav-icon" [^>]*aria-hidden="true"')
            self.assertIn('stroke="currentColor"', inner)
            self.assertNotRegex(inner, r'#[0-9A-Fa-f]{3,8}')

    def test_there_is_no_account_tab_any_more(self):
        html = self.browser().get('/app/').text
        self.assertNotIn('href="/app/account"', html)
        self.assertNotIn('Account', [visible(t) for _, _, t in tab_links(html)])

    def test_an_empty_cart_has_no_badge(self):
        html = self.browser().get('/app/').text
        self.assertNotIn('nav-badge', html)

    def test_the_cart_tab_counts_every_item_not_every_line(self):
        b = self.browser()
        self.add(b, 'm1')
        self.add(b, 'm1')
        self.add(b, 'm3')
        html = b.get('/app/').text
        self.assertRegex(html, r'<span class="nav-badge" aria-label="3 items">3</span>')
        self.assertEqual(len(re.findall('class="nav-badge"', html)), 1)
        self.assertTrue(visible(tab_links(html)[2][2]).startswith('Cart'))

    def test_a_single_item_reads_item_not_items(self):
        b = self.browser()
        self.add(b, 'm1')
        self.assertRegex(b.get('/app/').text, r'aria-label="1 item">1</span>')

    def test_the_badge_stops_at_nine_plus(self):
        b = self.browser()
        for _ in range(12):
            self.add(b, 'm1')
        self.assertRegex(b.get('/app/').text, r'aria-label="12 items">9\+</span>')

    def test_the_cart_tab_is_current_on_the_cart_and_checkout_pages(self):
        b = self.browser()
        self.add(b, 'm1')
        for path in ('/app/cart', '/app/checkout'):
            with self.subTest(path=path):
                links = tab_links(b.get(path).text)
                current = [visible(t) for _, attrs, t in links if 'aria-current="page"' in attrs]
                self.assertEqual(len(current), 1)
                self.assertTrue(current[0].startswith('Cart'), current)

    def test_the_cart_page_of_an_empty_cart_still_marks_cart_current(self):
        links = tab_links(self.browser().get('/app/cart').text)
        self.assertEqual([visible(t)[:4] for _, a, t in links if 'aria-current="page"' in a], ['Cart'])

    def test_the_more_tab_is_current_on_the_more_page(self):
        links = tab_links(self.browser().get('/app/more').text)
        self.assertEqual([visible(t) for _, a, t in links if 'aria-current="page"' in a], ['More'])

    def test_the_old_account_address_leads_to_more(self):
        b = self.browser()
        r = b.get('/app/account')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/more'))
        r = client(self.app).get('/app/account')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))

    def test_the_badge_is_not_the_only_signal_and_has_a_readable_pair_of_colours(self):
        css = STYLE.read_text(encoding='utf-8')
        rule = re.search(r'\.nav-badge\s*\{([^}]*)\}', css).group(1)
        self.assertIn('background: var(--lime)', rule)
        self.assertIn('color: var(--ink)', rule)  # ink on lime is 13.6:1; white on lime would be unreadable


@unittest.skipUnless(READY, SKIP)
class MorePageTests(PageHarness, unittest.TestCase):
    ACCOUNT = [('/app/more/personal', 'Personal info'), ('/app/more/wallet', 'Wallet'),
               ('/app/notifications', 'Notifications'), ('/app/favourites', 'Favourite restaurants'), ('/app/more/address', 'Default delivery address'), ('/app/more/reviews', 'Rating & review')]
    SETTINGS = [('/app/more/language', 'Language'), ('/app/more/whatsapp', 'WhatsApp number'),
                ('/app/more/about', 'About us')]

    @staticmethod
    def rows(section_html):
        return [(h, visible(l)) for h, l in re.findall(
            r'<a class="menu-row" href="([^"]+)">.*?<span class="menu-label">(.*?)</span>', section_html, re.S)]

    def sections(self, html):
        found = re.findall(r'(?s)<section class="menu-section"[^>]*>\s*<h3 class="menu-title"[^>]*>(.*?)</h3>(.*?)</section>', html)
        return [(visible(t), body) for t, body in found]

    def test_the_page_has_an_account_section_then_an_app_settings_section(self):
        parts = self.sections(self.browser().get('/app/more').text)
        self.assertEqual([t for t, _ in parts], ['Account', 'App settings'])
        self.assertEqual(self.rows(parts[0][1]), self.ACCOUNT)
        self.assertEqual(self.rows(parts[1][1]), self.SETTINGS)

    def test_every_row_has_an_icon_and_a_chevron_and_no_colour_of_its_own(self):
        parts = self.sections(self.browser().get('/app/more').text)
        for _, body in parts:
            for row in re.findall(r'(?s)<a class="menu-row".*?</a>', body):
                self.assertRegex(row, r'<span class="menu-icon" aria-hidden="true">\s*<svg')
                self.assertRegex(row, r'<svg class="menu-chevron" [^>]*aria-hidden="true"')
                self.assertNotRegex(row, r'#[0-9A-Fa-f]{3,8}')

    def test_log_out_is_the_last_thing_on_the_page(self):
        html = self.browser().get('/app/more').text
        after_settings = html.split('</section>')[-1]
        self.assertRegex(after_settings, r'(?s)<form method="post" action="/app/sign-out">\s*<button class="btn btn-destructive btn-pill" type="submit"><svg.*?</svg>Log out</button>')
        self.assertLess(html.index('App settings'), html.index('Log out'))

    def test_the_profile_shows_the_phone_when_no_name_is_known(self):
        b = self.browser()
        html = b.get('/app/more').text
        head = re.search(r'(?s)<div class="profile-head">(.*?)</div>', html).group(1)
        self.assertRegex(head, r'<span class="avatar-lg" aria-hidden="true">\s*<svg')
        self.assertIn(b.phone[:4] + ' 788', visible(head))
        self.assertNotIn('<h2>None</h2>', html)

    def test_the_profile_shows_the_name_and_the_phone_when_a_name_is_known(self):
        b = self.browser()
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE users SET full_name = :n WHERE phone = :p'), {'n': 'Aline Uwase', 'p': b.phone})
        head = re.search(r'(?s)<div class="profile-head">(.*?)</div>', b.get('/app/more').text).group(1)
        self.assertIn('<h2>Aline Uwase</h2>', head)
        self.assertIn(b.phone[:4] + ' 788', visible(head))

    def test_a_name_with_markup_is_escaped(self):
        b = self.browser()
        with self.engine.begin() as c:
            c.execute(sa.text('UPDATE users SET full_name = :n WHERE phone = :p'), {'n': '<script>x()</script>', 'p': b.phone})
        html = b.get('/app/more').text
        self.assertNotIn('<script>x()', html)
        self.assertIn('&lt;script&gt;', html)

    def test_log_out_ends_the_session(self):
        b = self.browser()
        out = b.post('/app/sign-out')
        self.assertEqual((out.status_code, out.headers['location']), (303, '/app/sign-in'))
        b.cookies.clear()
        self.assertEqual(b.get('/app/more').headers['location'], '/app/sign-in')

    def test_the_courier_invitation_is_still_offered_and_sign_out_everywhere_moved_to_security(self):
        html = self.browser().get('/app/more').text
        self.assertIn('/app/courier/apply', html)
        self.assertNotIn('/app/sign-out-everywhere', html)

    def test_a_signed_out_visitor_is_sent_to_sign_in(self):
        r = client(self.app).get('/app/more')
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))


class MenuRowStyleTests(unittest.TestCase):
    def test_rows_are_at_least_56_px_tall_and_have_hover_focus_and_active_states(self):
        css = STYLE.read_text(encoding='utf-8')
        row = re.search(r'\.menu-row\s*\{([^}]*)\}', css).group(1)
        self.assertRegex(row, r'min-height:\s*(5[6-9]|[6-9]\d)px')
        self.assertIn('.menu-row:hover', css)
        self.assertIn('.menu-row:focus-visible', css)
        self.assertIn('.menu-row:active', css)


if __name__ == '__main__':
    unittest.main()
