"""The wallet screens under More: balance and history, top-up, the PIN, and paying an order from the wallet.

Pages only; the money rules themselves are in test_wallet.py. Every page here is for signed-in customers, every POST
checks where it came from, and nothing shows a PIN, a hash or anyone else's numbers.
"""
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import wallet  # noqa: E402
from test_web import NOW, PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

WALLET = '/app/more/wallet'
TOP_UP = WALLET + '/top-up'
PIN = WALLET + '/pin'
CFG = wallet.load_wallet_config()


def visible(html):
    return re.sub(r'<[^>]+>', ' ', html).replace('&#39;', "'").replace('&amp;', '&')


@unittest.skipUnless(READY, SKIP)
class WalletPageTests(PageHarness, unittest.TestCase):
    def user_id(self, b):
        return self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]

    def fund(self, b, amount, ref=None):
        uid = self.user_id(b)
        with self.engine.begin() as c:
            wallet.credit(c, uid, 'top_up', amount, ref or f'seed-{uid}-{amount}')

    def balance(self, b):
        with self.engine.begin() as c:
            return wallet.balance(c, self.user_id(b))

    def stepped(self, b, target='reset'):
        """Confirm identity with the SMS code, as the person would."""
        r = b.post(WALLET + '/verify/send')
        self.assertEqual(r.status_code, 200, r.text)
        r = b.post(WALLET + '/verify', data={'code': self.sender.last(b.phone), 'next': target})
        self.assertEqual(r.status_code, 303, r.text)
        return r

    def with_pin(self, pin='4821', balance=0):
        b = self.browser()
        uid = self.user_id(b)
        with self.engine.begin() as c:
            wallet.set_pin(c, uid, pin, self.auth.pin_secret(), CFG, NOW)
        if balance:
            self.fund(b, balance)
        return b

    # --- the overview -----------------------------------------------------------------------------------------
    def test_the_overview_shows_the_balance_the_history_and_the_actions(self):
        b = self.browser()
        self.fund(b, 12_500)
        html = b.get(WALLET).text
        text = visible(html)
        self.assertIn('Wallet', text)
        self.assertRegex(text, r'12,?500\s*RWF|RWF\s*12,?500')
        self.assertIn('Top up', text)
        self.assertIn(TOP_UP, html)
        self.assertIn('Create PIN', text)  # no PIN yet
        self.assertIn('History', text)
        self.assertIn('Top-up', text)
        self.assertRegex(html, r'<a class="link" href="/app/more">Back to More</a>')

    def test_a_new_wallet_shows_zero_and_an_empty_history(self):
        b = self.browser()
        text = visible(b.get(WALLET).text)
        self.assertRegex(text, r'\b0\s*RWF|RWF\s*0\b')
        self.assertIn('No activity yet', text)

    def test_a_pin_changes_the_actions_to_change_and_reset(self):
        b = self.with_pin()
        text = visible(b.get(WALLET).text)
        self.assertIn('Change PIN', text)
        self.assertIn('Reset PIN', text)
        self.assertNotIn('Create PIN', text)

    def test_history_lists_newest_first_with_signs_and_the_order_for_a_payment(self):
        b = self.with_pin(balance=40_000)
        self.add(b, 'm1')
        oid = self.place(b, method='wallet', pin='4821')[0].headers['location'].rsplit('/', 1)[1]
        html = b.get(WALLET).text
        first_payment = html.index('Order payment')
        first_top_up = html.index('Top-up')
        self.assertLess(first_payment, first_top_up)
        self.assertRegex(visible(html), r'-\s*[0-9,]+\s*RWF')  # a payment takes money away
        self.assertRegex(visible(html), r'\+\s*40,?000\s*RWF')
        self.assertIn(oid[:8], html)

    def test_one_persons_wallet_never_shows_anothers(self):
        a, b = self.browser(), self.browser()
        self.fund(a, 77_777)
        self.assertNotIn('77,777', b.get(WALLET).text)

    def test_the_page_never_contains_a_pin_a_hash_or_a_secret(self):
        b = self.with_pin('4821', balance=9000)
        html = b.get(WALLET).text
        for needle in ('scrypt', 'pin_hash', 'wallet_accounts', '4821'):
            self.assertNotIn(needle, html, needle)

    def test_every_wallet_page_needs_a_signed_in_customer(self):
        anon = client(self.app)
        for path in (WALLET, TOP_UP, PIN, PIN + '/reset', WALLET + '/verify'):
            with self.subTest(path):
                r = anon.get(path)
                self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))
        r = anon.post(TOP_UP, data={})
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/sign-in'))
        courier = client(self.app)
        courier.cookies.set('ke_session', self.courier_token())
        self.assertEqual(courier.get(WALLET).status_code, 403)

    def test_posts_from_another_site_are_refused(self):
        b = self.with_pin(balance=5000)
        for path, data in ((TOP_UP, {'amount': '5000'}), (PIN, {'pin': '7305'}), (WALLET + '/verify/send', {}),
                           (PIN + '/reset', {'pin': '7305'})):
            with self.subTest(path):
                r = b.post(path, data=data, headers={'Origin': 'https://evil.example'})
                self.assertEqual(r.status_code, 403)

    # --- the top-up form ----------------------------------------------------------------------------------------
    def test_the_top_up_form_offers_the_four_methods_and_a_payer_number(self):
        b = self.browser()
        html = b.get(TOP_UP).text
        self.assertRegex(html, r'<input[^>]*name="amount"[^>]*inputmode="numeric"')
        self.assertRegex(html, r'<select[^>]*name="method"')
        for value, label in (('mtn_momo', 'MTN MoMo'), ('airtel_money', 'Airtel Money')):
            self.assertRegex(html, rf'<option value="{value}"[^>]*>\s*{label}')
        for label in ('Visa card', 'Mastercard'):
            self.assertRegex(html, rf'<option[^>]*disabled[^>]*>\s*{label}[^<]*coming soon')
        self.assertRegex(html, r'<input[^>]*type="tel"[^>]*name="payer_phone"')
        self.assertRegex(html, r'name="key" value="[0-9a-f]{32}"')
        self.assertIn(f'{CFG.min_top_up_rwf:,}', html)  # the limits come from config, not the page
        self.assertIn(f'{CFG.max_top_up_rwf:,}', html)

    def test_the_contact_picker_is_offered_only_through_a_small_script_that_asks_the_browser(self):
        html = self.browser().get(TOP_UP).text
        self.assertIn('<script src="/app/static/pick-contact.js"></script>', html)
        script = (Path(__file__).resolve().parent.parent / 'app' / 'web' / 'static' / 'pick-contact.js').read_text(
            encoding='utf-8')
        self.assertIn('navigator.contacts', script)
        self.assertRegex(html, r'<button[^>]*id="pick-contact"[^>]*hidden')  # shown only where the browser has it
        self.assertEqual(re.findall(r'<script[^>]+src="([^"]+)"', html),  # our own files only
                         ['/app/static/pick-contact.js', '/app/static/app.js'])

    def top_up(self, b, **over):
        key = re.search(r'name="key" value="([^"]+)"', b.get(TOP_UP).text).group(1)
        data = {'amount': '5000', 'method': 'mtn_momo', 'payer_phone': '0788123456', 'key': key, **over}
        return b.post(TOP_UP, data=data), key

    def test_a_top_up_goes_to_a_status_page_and_adds_nothing_until_it_succeeds(self):
        b = self.browser()
        r, _ = self.top_up(b)
        self.assertEqual(r.status_code, 303, r.text)
        status = r.headers['location']
        self.assertRegex(status, rf'^{TOP_UP}/[0-9a-f-]{{36}}$')
        page = b.get(status)
        self.assertIn('Waiting for mobile money', visible(page.text))
        self.assertIn('http-equiv="refresh"', page.text)
        self.assertEqual(self.balance(b), 0)

    def test_the_demo_button_completes_a_top_up_once_and_the_page_says_so(self):
        b = self.browser()
        status = self.top_up(b)[0].headers['location']
        self.assertIn('Demo: approve', b.get(status).text)
        r = b.post(status + '/demo-approve')
        self.assertEqual((r.status_code, r.headers['location']), (303, status))
        self.assertEqual(self.balance(b), 5000)
        page = visible(b.get(status).text)
        self.assertIn('added to your wallet', page)
        self.assertNotIn('http-equiv="refresh"', b.get(status).text)
        b.post(status + '/demo-approve')  # pressing again changes nothing
        self.assertEqual(self.balance(b), 5000)

    def test_a_failed_top_up_says_nothing_was_charged_and_offers_a_retry(self):
        b = self.browser()
        status = self.top_up(b)[0].headers['location']
        tid = status.rsplit('/', 1)[1]
        with self.engine.begin() as c:
            wallet.apply_top_up_outcome(c, tid, 'failed', NOW)
        page = visible(b.get(status).text)
        self.assertIn('did not go through', page)
        self.assertIn('not been charged', page)
        self.assertRegex(b.get(status).text, rf'href="{TOP_UP}"')
        self.assertEqual(self.balance(b), 0)

    def test_the_same_submit_twice_is_one_top_up(self):
        b = self.browser()
        r1, key = self.top_up(b)
        count = len(self.provider.charges)
        r2 = b.post(TOP_UP, data={'amount': '5000', 'method': 'mtn_momo', 'payer_phone': '0788123456', 'key': key})
        self.assertEqual(r1.headers['location'], r2.headers['location'])
        self.assertEqual(len(self.provider.charges), count)

    def test_bad_top_ups_are_refused_with_a_message_beside_the_form_and_keep_what_was_typed(self):
        b = self.browser()
        cases = {'too small': {'amount': '999'}, 'too big': {'amount': str(CFG.max_top_up_rwf + 1)},
                 'not a number': {'amount': 'abc'}, 'decimal': {'amount': '1500.5'}, 'negative': {'amount': '-5000'},
                 'empty': {'amount': ''}, 'a card': {'method': 'visa'}, 'mastercard': {'method': 'mastercard'},
                 'no method': {'method': ''}, 'bad phone': {'payer_phone': '123'}, 'no phone': {'payer_phone': ''}}
        for label, over in cases.items():
            with self.subTest(label):
                r, _ = self.top_up(b, **over)
                self.assertEqual(r.status_code, 400, r.text)
                self.assertRegex(r.text, r'class="(?:field-)?error"')
                self.assertRegex(r.text, r'name="key" value="[0-9a-f]{32}"')
        self.assertEqual(self.balance(b), 0)
        r, _ = self.top_up(b, amount='999')
        self.assertIn('value="999"', r.text)
        self.assertNotIn('999 RWF', visible(self.browser().get(TOP_UP).text))  # nothing leaked to others

    def test_cards_say_coming_soon_when_forced_through(self):
        b = self.browser()
        r, _ = self.top_up(b, method='visa')
        self.assertIn('Cards are not available yet', visible(r.text))

    def test_another_persons_top_up_page_is_not_found(self):
        a, b = self.browser(), self.browser()
        status = self.top_up(a)[0].headers['location']
        self.assertEqual(b.get(status).status_code, 404)
        self.assertEqual(b.post(status + '/demo-approve').status_code, 404)
        self.assertEqual(b.get(TOP_UP + '/no-such-id').status_code, 404)
        self.assertEqual(self.balance(a), 0)

    def test_a_stale_pending_top_up_is_timed_out_when_the_page_is_opened(self):
        b = self.browser()
        status = self.top_up(b)[0].headers['location']
        with self.engine.begin() as c:  # the app's clock is fixed at NOW, so age the row instead
            c.execute(sa.text("UPDATE wallet_top_ups SET created_at = :t WHERE id = :i"),
                      {'t': NOW - timedelta(seconds=999), 'i': status.rsplit('/', 1)[1]})
        self.assertIn('did not go through', visible(b.get(status).text))

    # --- the PIN ------------------------------------------------------------------------------------------------
    def test_creating_a_pin_needs_a_fresh_sms_code_first(self):
        b = self.browser()
        r = b.get(PIN)
        self.assertEqual((r.status_code, r.headers['location']), (303, WALLET + '/verify?next=pin'))
        r = b.post(PIN, data={'pin': '7305', 'pin_again': '7305'})
        self.assertEqual(r.status_code, 303)
        with self.engine.begin() as c:
            self.assertFalse(wallet.has_pin(c, self.user_id(b)))

    def test_the_code_page_sends_a_code_and_a_right_code_leads_to_the_pin_form(self):
        b = self.browser()
        self.assertIn('Text me a code', visible(b.get(WALLET + '/verify?next=pin').text))
        sent = b.post(WALLET + '/verify/send', data={'next': 'pin'})
        self.assertEqual(sent.status_code, 200)
        self.assertRegex(sent.text, r'name="code"[^>]*inputmode="numeric"|inputmode="numeric"[^>]*name="code"')
        self.assertRegex(sent.text, r'name="next" value="pin"')
        code = self.sender.last(b.phone)
        self.assertNotIn(code, sent.text)
        r = b.post(WALLET + '/verify', data={'code': code, 'next': 'pin'})
        self.assertEqual((r.status_code, r.headers['location']), (303, PIN))
        self.assertIn('ke_stepup', r.headers['set-cookie'])
        self.assertEqual(b.get(PIN).status_code, 200)

    def test_a_wrong_code_is_refused_and_the_next_page_is_only_ever_one_of_two(self):
        b = self.browser()
        b.post(WALLET + '/verify/send')
        r = b.post(WALLET + '/verify', data={'code': '000000' if self.sender.last(b.phone) != '000000' else '111111',
                                             'next': 'pin'})
        self.assertEqual(r.status_code, 401)
        self.assertIn('Invalid or expired code', r.text)
        self.assertNotIn('ke_stepup', r.headers.get('set-cookie', ''))
        for bad in ('https://evil.example', '/app/admin/', '//evil.example', ''):
            person = self.browser()  # a fresh number each time: one number may ask for only a few codes an hour
            person.post(WALLET + '/verify/send')
            r = person.post(WALLET + '/verify', data={'code': self.sender.last(person.phone), 'next': bad})
            self.assertEqual(r.headers['location'], PIN + '/reset', bad)  # anything else means "reset"


    def test_with_the_code_proven_a_pin_is_created_and_the_wallet_says_so(self):
        b = self.browser()
        self.stepped(b, 'pin')
        r = b.post(PIN, data={'pin': '7305', 'pin_again': '7305'})
        self.assertEqual((r.status_code, r.headers['location']), (303, WALLET + '?saved=pin'))
        with self.engine.begin() as c:
            self.assertEqual(wallet.check_pin(c, self.user_id(b), '7305', self.auth.pin_secret(), CFG, NOW), 'ok')
        self.assertIn('PIN saved', visible(b.get(WALLET + '?saved=pin').text))
        self.assertNotIn('PIN saved', visible(b.get(WALLET).text))

    def test_weak_or_mismatched_pins_are_refused_with_a_message_and_nothing_is_saved(self):
        b = self.browser()
        self.stepped(b, 'pin')
        for label, data in {'weak': ('1234', '1234'), 'repeat': ('1111', '1111'), 'short': ('123', '123'),
                            'letters': ('abcd', 'abcd'), 'mismatch': ('7305', '7306'), 'empty': ('', '')}.items():
            with self.subTest(label):
                r = b.post(PIN, data={'pin': data[0], 'pin_again': data[1]})
                self.assertEqual(r.status_code, 400)
                self.assertRegex(r.text, r'class="(?:field-)?error"')
                self.assertNotIn(data[0] + '"', r.text.replace('inputmode', '')) if data[0] else None  # never echoed back
        with self.engine.begin() as c:
            self.assertFalse(wallet.has_pin(c, self.user_id(b)))

    def test_the_pin_boxes_hide_what_is_typed_and_ask_for_numbers(self):
        b = self.browser()
        self.stepped(b, 'pin')
        html = b.get(PIN).text
        for name in ('pin', 'pin_again'):
            self.assertRegex(html, rf'<input[^>]*type="password"[^>]*name="{name}"[^>]*inputmode="numeric"')
        self.assertRegex(html, r'autocomplete="new-password"|autocomplete="off"')

    def test_changing_the_pin_needs_the_current_one_and_counts_wrong_tries(self):
        b = self.with_pin('4821')
        html = b.get(PIN).text
        self.assertIn('Change PIN', visible(html))
        self.assertRegex(html, r'name="current_pin"')
        r = b.post(PIN, data={'current_pin': '0000', 'pin': '7305', 'pin_again': '7305'})
        self.assertEqual(r.status_code, 401)
        self.assertIn('That PIN is not right', visible(r.text))
        r = b.post(PIN, data={'current_pin': '4821', 'pin': '7305', 'pin_again': '7305'})
        self.assertEqual((r.status_code, r.headers['location']), (303, WALLET + '?saved=pin'))
        with self.engine.begin() as c:
            self.assertEqual(wallet.check_pin(c, self.user_id(b), '7305', self.auth.pin_secret(), CFG, NOW), 'ok')

    def test_five_wrong_pins_lock_the_wallet_and_the_page_points_to_reset(self):
        b = self.with_pin('4821')
        for _ in range(CFG.pin_max_attempts - 1):
            self.assertEqual(b.post(PIN, data={'current_pin': '0000', 'pin': '7305', 'pin_again': '7305'}).status_code, 401)
        r = b.post(PIN, data={'current_pin': '0000', 'pin': '7305', 'pin_again': '7305'})
        self.assertEqual(r.status_code, 429)
        self.assertIn('Too many wrong PINs', visible(r.text))
        self.assertIn('Reset PIN', visible(r.text))
        r = b.post(PIN, data={'current_pin': '4821', 'pin': '7305', 'pin_again': '7305'})  # even the right one
        self.assertEqual(r.status_code, 429)

    def test_a_reset_needs_the_sms_code_and_then_unlocks_a_locked_wallet(self):
        b = self.with_pin('4821')
        r = b.get(PIN + '/reset')
        self.assertEqual((r.status_code, r.headers['location']), (303, WALLET + '/verify?next=reset'))
        for _ in range(CFG.pin_max_attempts):
            b.post(PIN, data={'current_pin': '0000', 'pin': '7305', 'pin_again': '7305'})
        self.stepped(b, 'reset')
        page = b.get(PIN + '/reset')
        self.assertEqual(page.status_code, 200)
        self.assertNotRegex(page.text, r'name="current_pin"')  # that is the point of a reset
        r = b.post(PIN + '/reset', data={'pin': '9150', 'pin_again': '9150'})
        self.assertEqual((r.status_code, r.headers['location']), (303, WALLET + '?saved=pin'))
        with self.engine.begin() as c:
            self.assertEqual(wallet.check_pin(c, self.user_id(b), '9150', self.auth.pin_secret(), CFG, NOW), 'ok')

    def test_the_old_pin_stops_working_after_a_change_or_reset(self):
        b = self.with_pin('4821')
        self.stepped(b, 'reset')
        b.post(PIN + '/reset', data={'pin': '9150', 'pin_again': '9150'})
        with self.engine.begin() as c:
            self.assertEqual(wallet.check_pin(c, self.user_id(b), '4821', self.auth.pin_secret(), CFG, NOW), 'wrong')

    def test_the_sms_confirmation_belongs_to_one_person(self):
        a, b = self.browser(), self.browser()
        self.stepped(a, 'pin')
        b.cookies.set('ke_stepup', a.cookies.get('ke_stepup'))
        r = b.get(PIN)
        self.assertEqual((r.status_code, r.headers['location']), (303, WALLET + '/verify?next=pin'))

    def test_a_reset_page_for_a_wallet_with_no_pin_sends_the_person_to_create_one(self):
        b = self.browser()
        self.stepped(b, 'reset')
        r = b.get(PIN + '/reset')
        self.assertEqual((r.status_code, r.headers['location']), (303, PIN))

    # --- paying an order from the wallet ----------------------------------------------------------------------
    def checkout_html(self, b):
        self.add(b, 'm1')
        return b.get('/app/checkout').text

    def test_checkout_offers_the_wallet_with_its_balance_when_it_covers_the_total(self):
        b = self.with_pin(balance=50_000)
        html = self.checkout_html(b)
        self.assertRegex(html, r'<input[^>]*type="radio"[^>]*name="method"[^>]*value="momo"[^>]*checked')
        self.assertRegex(html, r'<input[^>]*type="radio"[^>]*name="method"[^>]*value="wallet"(?![^>]*disabled)')
        self.assertIn('50,000', visible(html))
        self.assertRegex(html, r'<input[^>]*type="password"[^>]*name="pin"[^>]*inputmode="numeric"')

    def test_checkout_disables_the_wallet_when_it_is_too_low_and_links_to_adding_money(self):
        b = self.with_pin(balance=100)
        html = self.checkout_html(b)
        self.assertRegex(html, r'<input[^>]*name="method"[^>]*value="wallet"[^>]*disabled')
        self.assertIn(TOP_UP, html)
        self.assertIn('Not enough', visible(html))

    def test_checkout_asks_for_a_pin_first_when_there_is_none(self):
        b = self.browser()
        self.fund(b, 50_000)
        html = self.checkout_html(b)
        self.assertRegex(html, r'<input[^>]*name="method"[^>]*value="wallet"[^>]*disabled')
        self.assertIn(WALLET + '/verify?next=pin', html)
        self.assertIn('Create a PIN', visible(html))

    def test_paying_from_the_wallet_places_the_order_paid_and_takes_exactly_the_total(self):
        b = self.with_pin('4821', balance=50_000)
        self.add(b, 'm1')
        r, _ = self.place(b, method='wallet', pin='4821')
        self.assertEqual(r.status_code, 303, r.text)
        oid = r.headers['location'].rsplit('/', 1)[1]
        self.assertEqual(r.headers['location'], f'/app/orders/{oid}')
        total, status = self.one('SELECT total_rwf, payment_status FROM orders WHERE id = :o', o=oid)
        self.assertEqual(status, 'paid')
        self.assertEqual(self.balance(b), 50_000 - total)
        self.assertEqual(self.one("SELECT provider FROM payments WHERE order_id = :o", o=oid)[0], 'wallet')
        self.assertEqual(b.get(f'/app/orders/{oid}').status_code, 200)
        self.assertEqual(b.get('/app/cart').text.count('class="nav-badge"'), 0)  # the cart was emptied

    def test_a_wrong_pin_places_nothing_charges_nothing_and_keeps_the_cart(self):
        b = self.with_pin('4821', balance=50_000)
        self.add(b, 'm1')
        before = self.one('SELECT COUNT(*) FROM orders WHERE customer_id = :u', u=self.user_id(b))[0]
        r, _ = self.place(b, method='wallet', pin='0000')
        self.assertEqual(r.status_code, 401, r.text)
        self.assertIn('That PIN is not right', visible(r.text))
        self.assertEqual(self.one('SELECT COUNT(*) FROM orders WHERE customer_id = :u', u=self.user_id(b))[0], before)
        self.assertEqual(self.balance(b), 50_000)
        self.assertIn('Isombe', b.get('/app/cart').text)

    def test_wrong_pins_at_checkout_count_towards_the_lock(self):
        b = self.with_pin('4821', balance=50_000)
        self.add(b, 'm1')
        for _ in range(CFG.pin_max_attempts - 1):
            self.assertEqual(self.place(b, method='wallet', pin='0000')[0].status_code, 401)
        r, _ = self.place(b, method='wallet', pin='0000')
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.place(b, method='wallet', pin='4821')[0].status_code, 429)
        self.assertEqual(self.balance(b), 50_000)

    def test_not_enough_money_places_no_order_and_says_so(self):
        b = self.with_pin('4821', balance=100)
        self.add(b, 'm1')
        before = self.one('SELECT COUNT(*) FROM orders WHERE customer_id = :u', u=self.user_id(b))[0]
        r, _ = self.place(b, method='wallet', pin='4821')
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn('Not enough money in your wallet', visible(r.text))
        self.assertEqual(self.one('SELECT COUNT(*) FROM orders WHERE customer_id = :u', u=self.user_id(b))[0], before)
        self.assertEqual(self.balance(b), 100)

    def test_no_pin_set_means_no_wallet_payment(self):
        b = self.browser()
        self.fund(b, 50_000)
        self.add(b, 'm1')
        r, _ = self.place(b, method='wallet', pin='4821')
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('Create a wallet PIN first', visible(r.text))
        self.assertEqual(self.balance(b), 50_000)

    def test_the_same_checkout_twice_takes_the_money_once(self):
        b = self.with_pin('4821', balance=50_000)
        self.add(b, 'm1')
        first, key = self.place(b, method='wallet', pin='4821')
        data = {'key': key, 'tip': '0', 'landmark': 'Blue gate near the pharmacy', 'payer_phone': '0788123456',
                'method': 'wallet', 'pin': '4821'}
        again = b.post('/app/checkout', data=data)  # the cart is empty by now: the second tap finds the order
        self.assertEqual(first.status_code, 303)
        self.assertIn(again.status_code, (303,))
        total = self.one('SELECT total_rwf FROM orders WHERE id = :o', o=first.headers['location'].rsplit('/', 1)[1])[0]
        self.assertEqual(self.balance(b), 50_000 - total)

    def test_an_unknown_method_is_refused(self):
        b = self.with_pin('4821', balance=50_000)
        self.add(b, 'm1')
        r, _ = self.place(b, method='bitcoin')
        self.assertEqual(r.status_code, 400)

    def test_mobile_money_checkout_is_unchanged(self):
        b = self.browser()
        oid = self.placed_order_id(b)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid)[0], 'pending')
        self.assertEqual(self.one("SELECT provider FROM payments WHERE order_id = :o", o=oid)[0], 'simulated')

    def test_the_paying_page_offers_the_wallet_while_mobile_money_is_pending(self):
        b = self.with_pin('4821', balance=50_000)
        oid = self.placed_order_id(b)
        html = b.get(f'/app/orders/{oid}/pay').text
        self.assertRegex(html, rf'<form[^>]*action="/app/orders/{oid}/pay-wallet"')
        self.assertRegex(html, r'<input[^>]*type="password"[^>]*name="pin"')
        self.assertIn('Pay from your wallet instead', visible(html))

    def test_paying_from_the_wallet_instead_ends_the_mobile_money_attempt_safely(self):
        b = self.with_pin('4821', balance=50_000)
        oid = self.placed_order_id(b)
        r = b.post(f'/app/orders/{oid}/pay-wallet', data={'pin': '4821'})
        self.assertEqual((r.status_code, r.headers['location']), (303, f'/app/orders/{oid}'))
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid)[0], 'paid')
        rows = {p: s for p, s in self.provider_rows(oid)}
        self.assertEqual(rows['simulated'], 'timed_out')  # a late mobile money success would be flagged for refund
        self.assertEqual(rows['wallet'], 'succeeded')

    def provider_rows(self, oid):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT provider, status FROM payments WHERE order_id = :o'), {'o': oid}).all()

    def test_a_late_mobile_money_success_after_a_wallet_payment_is_marked_refund_due(self):
        from app.payments import service as payments
        b = self.with_pin('4821', balance=50_000)
        oid = self.placed_order_id(b)
        b.post(f'/app/orders/{oid}/pay-wallet', data={'pin': '4821'})
        momo = self.one("SELECT id FROM payments WHERE order_id = :o AND provider = 'simulated'", o=oid)[0]
        with self.engine.begin() as c:
            self.assertEqual(payments.apply_outcome(c, momo, 'succeeded', NOW)['status'], 'refund_due')
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid)[0], 'paid')

    def test_a_wrong_pin_on_the_paying_page_changes_nothing(self):
        b = self.with_pin('4821', balance=50_000)
        oid = self.placed_order_id(b)
        r = b.post(f'/app/orders/{oid}/pay-wallet', data={'pin': '0000'})
        self.assertEqual(r.status_code, 401)
        self.assertIn('That PIN is not right', visible(r.text))
        self.assertEqual(self.balance(b), 50_000)
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid)[0], 'pending')

    def test_too_little_money_on_the_paying_page_keeps_the_mobile_money_attempt_alive(self):
        b = self.with_pin('4821', balance=100)
        oid = self.placed_order_id(b)
        r = b.post(f'/app/orders/{oid}/pay-wallet', data={'pin': '4821'})
        self.assertEqual(r.status_code, 409)
        self.assertIn('Not enough money in your wallet', visible(r.text))
        self.assertEqual(dict(self.provider_rows(oid))['simulated'], 'pending')  # not ended: the wallet did not pay

    def test_nobody_pays_someone_elses_order_from_their_own_wallet(self):
        owner = self.browser()
        oid = self.placed_order_id(owner)
        thief = self.with_pin('4821', balance=50_000)
        self.assertEqual(thief.post(f'/app/orders/{oid}/pay-wallet', data={'pin': '4821'}).status_code, 404)
        self.assertEqual(self.balance(thief), 50_000)

    # --- cancelling ---------------------------------------------------------------------------------------------
    def test_cancelling_a_wallet_paid_order_returns_the_money_and_the_wallet_shows_it(self):
        b = self.with_pin('4821', balance=50_000)
        self.add(b, 'm1')
        r, _ = self.place(b, method='wallet', pin='4821')
        oid = r.headers['location'].rsplit('/', 1)[1]
        r = b.post(f'/app/orders/{oid}/cancel')
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(self.balance(b), 50_000)
        self.assertIn('Refund', visible(b.get(WALLET).text))
        self.assertEqual(self.one('SELECT payment_status FROM orders WHERE id = :o', o=oid)[0], 'refunded')


if __name__ == '__main__':
    unittest.main()
