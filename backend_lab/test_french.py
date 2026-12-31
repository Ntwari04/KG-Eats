"""The customer's screens in French. Phrases are looked up by their English sentence (i18n.phrases), so these tests
check that every sentence a customer screen asks for has French, and that no screen holds English outside a lookup."""
import html
import re
import unittest
from pathlib import Path

import sys

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import addresses, i18n, notifications, profile  # noqa: E402
from app.web import routes  # noqa: E402
from test_web import PageHarness, READY, SKIP, client  # noqa: E402

TEMPLATES = Path(__file__).resolve().parent.parent / 'app' / 'web' / 'templates'
SCREENS = ('delete_account', 'sign_in_email', 'personal_email', 'start', 'welcome', 'sign_in', 'code', 'home', 'location', 'restaurant', 'dish', 'discover', 'favourites', 'cart',
           'checkout', 'paying', 'tracking', 'orders', 'notifications', 'error', '_favourite', '_rating', '_notes',
           'reviews', 'address_new')
SAME_IN_BOTH = {'Kigali Eats', 'Kigali', 'Eats', 'MTN and Airtel', 'min', 'x', 'km'}
CALL = re.compile(r'''\btr\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')''')


def source(name):
    return (TEMPLATES / f'{name}.html').read_text(encoding='utf-8')


def bare_text(html):
    """What is left once tags, scripts, pictures and template code are gone: text nobody can translate."""
    html = re.sub(r'\{#.*?#\}', ' ', html, flags=re.S)
    # the restaurant, courier and admin variants of shared screens stay English
    html = re.sub(r"\{% if surface == 'restaurant' %\}.*?\{% else %\}", ' ', html, flags=re.S)
    html = re.sub(r'\{% if rtab %\}\s*<div class="page-title">.*?\{% else %\}', ' ', html, flags=re.S)
    html = re.sub(r'<(svg|script|style)\b.*?</\1>', ' ', html, flags=re.S)
    html = re.sub(r'\{\{.*?\}\}|\{%.*?%\}', '\x01', html, flags=re.S)  # template code first: it has quotes and <>
    attributes = re.findall(r'(?:aria-label|placeholder|data-empty-on-way)=["\']([^"\']*)["\']', html)
    nodes = re.sub(r'<(?:"[^"]*"|\'[^\']*\'|[^<>"\'])*>', '\x01', html).split('\x01')
    nodes += [n for a in attributes for n in a.split('\x01')]
    cleaned = (re.sub(r'&\w+;', ' ', n).strip(' \n·.,:!()#×−') for n in nodes)
    return sorted({n for n in cleaned if re.search(r'[A-Za-z]', n) and n not in SAME_IN_BOTH})


# what a customer can be refused with, beyond the words the screens hold
REFUSALS = [*profile.MESSAGES.values(), *addresses.MESSAGES.values(),
    'You can save up to 10 addresses. Delete one first.', 'The minimum order is 3000 RWF of food',
    'That address is too far from this restaurant', 'This order can no longer be paid',
    'A payment for this order is already under way', 'This order was already paid from the wallet',
    'Nothing was ordered or charged. Check the total and place the order again.',
    'Choose one of the listed areas.', 'That location is not valid. Choose an area or try again.',
    'Choose an area or share your current location.', 'That request came from another site, so it was refused.',
    'These screens are for customer accounts.', 'We could not find that restaurant.', 'We could not find that dish.',
    'We could not find that order.', 'We could not find that page.', 'We could not find that address.',
    'That dish is sold out right now.', 'Something went wrong.', 'That is too large to send. Choose smaller photos.',
    'This order is still on its way. You can order it again once it has arrived.',
    'None of the dishes from this order are on sale right now.', 'This order is already cancelled.',
    'This order was already delivered, so it can no longer be cancelled.',
    'This order is already being prepared, so it can no longer be cancelled.', 'Choose 1 to 5 stars.',
    'You already rated this order. Each order can be rated once.', 'Keep the feedback to 500 characters or fewer.',
    'The code could not be sent.', 'Too many codes requested. Try again later.',
    'Too many wrong codes. Try again later.', 'Enter a Rwandan mobile number such as 0788 123 456',
    'Add an email address first.', 'That email address is already confirmed on another account.',
    'Enter an email address like name@example.com.', "That number can't be used for this account.",
    'This account cannot sign in here. Use the Kigali Eats site for your account type.',
    'We do not know that promo code. Check it and try again.', 'You have already used this promo code.',
    'This promo code has been used up.', 'This promo code is no longer available.',
    'This promo code is not valid yet.', 'This promo code has expired.', 'This promo code is only for your first order.',
    'The promo code on this order can no longer be used. Place the order again without it.']
ERRORS_SHOWN = re.compile(r'\{\{\s*(?:page_error|error|errors\.\w+|errors\[\w+\])\s*\}\}')


class CatalogTests(unittest.TestCase):
    def test_every_refusal_a_customer_can_read_has_french(self):
        fr = i18n.phrases('fr')
        self.assertEqual([m for m in REFUSALS if fr(m) == m], [])

    def test_no_customer_screen_prints_an_error_without_looking_it_up(self):
        for name in SCREENS + ('personal_edit', 'personal_phone', 'personal_verify'):
            with self.subTest(name):
                self.assertEqual(ERRORS_SHOWN.findall(source(name)), [])

    def test_dates_read_in_french(self):
        self.assertEqual(i18n.date_words('fr')('05 Feb 2026, 14:30'), '05 févr. 2026, 14:30')
        self.assertEqual(i18n.date_words('fr')('31 Dec, 09:00'), '31 déc., 09:00')
        self.assertEqual(i18n.date_words('en')('05 Feb 2026'), '05 Feb 2026')

    def test_the_french_privacy_notice_says_what_the_english_one_says(self):
        english, french = source('privacy'), source('privacy_fr')
        for tag in ('<h2>', '<li>', '<p', '<code>'):
            self.assertEqual(french.count(tag), english.count(tag), tag)
        blank = re.compile(r'\{\{\s*(?:days|hours)?\(?([\w.]+)')
        self.assertEqual(sorted(set(blank.findall(french))), sorted(set(blank.findall(english))))
    def test_every_sentence_a_screen_asks_for_has_french(self):
        asked = {(a or b).replace("\\'", "'") for n in SCREENS + ('base',) for a, b in CALL.findall(source(n))}
        self.assertGreater(len(asked), 100)
        self.assertEqual(sorted(asked - set(i18n.FRENCH_TEXT)), [])

    def test_no_customer_screen_holds_english_outside_a_lookup(self):
        for name in SCREENS:
            with self.subTest(name):
                self.assertEqual(bare_text(source(name)), [])

    def test_the_words_built_in_python_have_french_too(self):
        words = (list(routes.STEPS) + list(routes.STATUS_LABEL.values()) + list(routes.HOME_SORTS.values())
                 + ['Good morning', 'Good afternoon', 'Good evening', routes.MAP_WAITING, routes.MAP_ON_THE_WAY,
                    routes.SOLD_OUT_MESSAGE, 'Invalid or expired code'])
        self.assertEqual([w for w in words if w not in i18n.FRENCH_TEXT], [])

    def test_french_keeps_the_same_blanks_as_english(self):
        for english, french in i18n.FRENCH_TEXT.items():
            with self.subTest(english):
                self.assertEqual(sorted(re.findall(r'\{\w+\}', english)), sorted(re.findall(r'\{\w+\}', french)))

    def test_the_lookup(self):
        fr, en = i18n.phrases('fr'), i18n.phrases('en')
        self.assertEqual(en('Your cart is empty'), 'Your cart is empty')
        self.assertNotEqual(fr('Your cart is empty'), 'Your cart is empty')
        self.assertEqual(fr('A sentence nobody translated'), 'A sentence nobody translated')
        self.assertIn('Isombe', fr('{name} was removed from your cart because it sold out.', name='Isombe'))
        self.assertEqual(fr('Some {weird} text from a database'), 'Some {weird} text from a database')


@unittest.skipUnless(READY, SKIP)
class FrenchPageTests(PageHarness, unittest.TestCase):
    def french(self, **kw):
        b = self.browser(**kw)
        b.post('/app/more/language', data={'language': 'fr'})
        return b

    def read(self, b, path):
        r = b.get(path)
        self.assertEqual(r.status_code, 200, path)
        text = html.unescape(r.text)
        self.assertTrue('<html lang="fr">' in text, f'{path} is not marked as French')
        return text

    def has(self, page, *french):
        for words in french:
            self.assertIn(words, page)

    def test_browsing_and_checkout_are_in_french(self):
        b = self.french()
        self.has(self.read(b, '/app/'), 'Restaurants près de vous', 'Voir les plats', 'Rechercher un restaurant')
        self.has(self.read(b, '/app/restaurants/r1'), 'Ajouter Isombe au panier', 'Avis', 'Épuisé')
        self.has(self.read(b, '/app/restaurants/r1/dishes/m1'), 'Ajouter au panier', 'Pas encore d’avis', 'Retour à Imizi Kitchen')
        self.has(self.read(b, '/app/discover'), 'Trouvez votre plat', 'Tous les plats')
        self.has(self.read(b, '/app/favourites'), 'Aucun favori pour le moment')
        self.has(self.read(b, '/app/cart'), 'Votre panier est vide')
        self.add(b, 'm1')
        self.has(self.read(b, '/app/cart'), 'Passer au paiement', '4,500 RWF pièce', 'Un Isombe de moins')
        self.has(self.read(b, '/app/checkout'), 'Moyen de paiement', 'Pourboire pour votre coursier', 'Commander ·')
        self.has(self.read(b, '/app/checkout?tip=abc'), 'Saisissez le pourboire en nombre entier')
        self.has(self.read(b, '/app/checkout?promo=NOPE1'), 'Code promo inconnu')
        self.has(self.read(b, '/app/location'), 'Où devons-nous livrer ?', 'data-off="La localisation est désactivée')

    def test_paying_tracking_and_orders_are_in_french(self):
        b = self.french()
        oid = self.placed_order_id(b)
        self.has(self.read(b, f'/app/orders/{oid}/pay'), 'En attente du paiement mobile money', 'Annuler le paiement')
        self.pay(b, oid)
        self.has(self.read(b, f'/app/orders/{oid}'), 'Commande passée', 'Annuler la commande', 'Votre commande')
        self.has(self.read(b, '/app/orders'), 'En cours', 'Suivre la commande', '1 article ·')
        self.has(self.read(b, '/app/notifications'), 'Notifications')

    def test_signing_in_is_in_french_once_the_browser_has_chosen_it(self):
        b = client(self.app)
        b.cookies.set('ke_lang', 'fr')
        self.has(self.read(b, '/app/welcome'), 'Commencer', 'Payez par mobile money')
        self.has(self.read(b, '/app/sign-in'), 'Numéro de téléphone', 'Continuer')

    def test_the_privacy_notice_and_the_inbox_are_in_french(self):
        b = self.french()
        self.has(self.read(b, '/app/privacy'), 'Avis de confidentialité', 'Brouillon', 'Ce que nous recueillons')
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        with self.engine.begin() as c:
            customer = c.execute(text('SELECT customer_id FROM orders WHERE id = :o'), {'o': oid}).scalar()
            notifications.refund_sent(c, customer, oid, 4500)
        self.has(self.read(b, '/app/notifications'), 'Remboursement envoyé', '4,500 RWF')

    def test_english_pages_stay_english(self):
        b = self.browser()
        self.add(b, 'm1')
        page = html.unescape(b.get('/app/cart').text)
        self.has(page, '<html lang="en">', 'Go to checkout', '4,500 RWF each', 'One less Isombe')


if __name__ == '__main__':
    unittest.main()
