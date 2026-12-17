"""The wallet: a ledger of whole-RWF changes, a PIN, top-ups from mobile money, paying an order, and refunds.

Money rules (CLAUDE.md): whole RWF integers, every limit from config/wallet.json, the server decides every number.
Every change of a balance is one ledger row written in the same transaction, one row per kind and reference, so a
top-up or an order is never booked twice. A balance never goes below zero, even under racing requests.
"""
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import wallet  # noqa: E402
from test_web import NOW, NEAR, PageHarness, READY, SKIP  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

CFG = wallet.WalletConfig(min_top_up_rwf=1000, max_top_up_rwf=500_000, max_balance_rwf=1_000_000, pin_length=4,
                          pin_max_attempts=5, pin_lockout_seconds=900)
SECRET = b'w' * 32


class ConfigTests(unittest.TestCase):
    def write(self, data):
        folder = Path(tempfile.mkdtemp())
        path = folder / 'wallet.json'
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    GOOD = {'min_top_up_rwf': 1000, 'max_top_up_rwf': 500000, 'max_balance_rwf': 1000000, 'pin_length': 4,
            'pin_max_attempts': 5, 'pin_lockout_seconds': 900, 'enabled': False}

    def test_the_shipped_file_loads_with_the_wallet_off_until_it_is_ready(self):
        cfg = wallet.load_wallet_config()
        self.assertEqual(set(vars(cfg)), set(self.GOOD))
        self.assertTrue(all(type(v) is int for k, v in vars(cfg).items() if k != 'enabled'))
        self.assertIs(cfg.enabled, False)

    def test_a_config_built_in_code_has_the_wallet_on(self):
        self.assertIs(wallet.WalletConfig(1000, 500_000, 600_000, 4, 5, 900).enabled, True)

    def test_a_good_file_loads(self):
        self.assertEqual(vars(wallet.load_wallet_config(self.write(self.GOOD))), self.GOOD)

    def test_bad_files_are_refused(self):
        bad = [{**self.GOOD, 'min_top_up_rwf': 0}, {**self.GOOD, 'min_top_up_rwf': 600000},
               {**self.GOOD, 'max_balance_rwf': 400000}, {**self.GOOD, 'pin_length': 3}, {**self.GOOD, 'pin_length': 9},
               {**self.GOOD, 'pin_max_attempts': 0}, {**self.GOOD, 'pin_lockout_seconds': 0},
               {**self.GOOD, 'min_top_up_rwf': 1000.5}, {**self.GOOD, 'min_top_up_rwf': True},
               {**self.GOOD, 'enabled': 'yes'}, {**self.GOOD, 'enabled': 1}, {**self.GOOD, 'enabled': None},
               {k: v for k, v in self.GOOD.items() if k != 'enabled'},
               {k: v for k, v in self.GOOD.items() if k != 'pin_length'}, {**self.GOOD, 'extra': 1}, [], 'x']
        for data in bad:
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    wallet.load_wallet_config(self.write(data))


class PinHashTests(unittest.TestCase):
    def test_the_hash_never_contains_the_pin_and_is_salted(self):
        a, b = wallet.hash_pin(SECRET, '4821'), wallet.hash_pin(SECRET, '4821')
        self.assertNotEqual(a, b)
        self.assertNotIn('4821', a)
        self.assertTrue(wallet.pin_matches(SECRET, '4821', a))
        self.assertFalse(wallet.pin_matches(SECRET, '4822', a))

    def test_a_stolen_database_is_not_enough_to_guess_pins(self):
        stored = wallet.hash_pin(SECRET, '4821')
        self.assertFalse(wallet.pin_matches(b'x' * 32, '4821', stored))  # the server secret is part of the hash

    def test_junk_hashes_never_match_and_never_crash(self):
        for junk in (None, '', 'x', 'a$b', 'scrypt$$', 'scrypt$zz$zz', 5):
            self.assertFalse(wallet.pin_matches(SECRET, '4821', junk), junk)


class PinFormatTests(unittest.TestCase):
    def test_good_pins(self):
        for pin in ('4821', '0739', '9150'):
            self.assertEqual(wallet.check_pin_format(pin, CFG), pin)

    def test_bad_pins_are_refused(self):
        for pin in ('123', '48213', 'abcd', '48 1', '', None, 4821, '0000', '1111', '1234', '4321', '9876', '0123'):
            with self.subTest(pin=pin):
                with self.assertRaises(ValueError):
                    wallet.check_pin_format(pin, CFG)


@unittest.skipUnless(READY, SKIP)
class LedgerTests(PageHarness, unittest.TestCase):
    def user(self):
        phone = self.phone()
        with self.engine.begin() as c:
            uid = 'w-' + phone[-6:]
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i,'customer',:p)"), {'i': uid, 'p': phone})
        return uid

    def bal(self, uid):
        with self.engine.begin() as c:
            return wallet.balance(c, uid)

    def credit(self, uid, amount, ref, kind='top_up'):
        with self.engine.begin() as c:
            return wallet.credit(c, uid, kind, amount, ref)

    def debit(self, uid, amount, ref, kind='order_payment'):
        with self.engine.begin() as c:
            return wallet.debit(c, uid, kind, amount, ref)

    def entries(self, uid):
        with self.engine.begin() as c:
            return wallet.history(c, uid, 50)

    def test_a_new_wallet_is_empty_and_looking_creates_nothing(self):
        uid = self.user()
        self.assertEqual(self.bal(uid), 0)
        self.assertEqual(self.entries(uid), [])
        self.assertEqual(self.one('SELECT COUNT(*) FROM wallet_accounts WHERE user_id = :u', u=uid)[0], 0)

    def test_a_credit_adds_and_writes_one_ledger_row_with_the_new_balance(self):
        uid = self.user()
        self.assertTrue(self.credit(uid, 5000, 't1'))
        self.assertEqual(self.bal(uid), 5000)
        row = self.entries(uid)[0]
        self.assertEqual((row['kind'], row['amount_rwf'], row['balance_after_rwf'], row['ref']), ('top_up', 5000, 5000, 't1'))

    def test_the_same_credit_twice_is_booked_once(self):
        uid = self.user()
        self.assertTrue(self.credit(uid, 5000, 't1'))
        self.assertFalse(self.credit(uid, 5000, 't1'))
        self.assertEqual(self.bal(uid), 5000)
        self.assertEqual(len(self.entries(uid)), 1)

    def test_a_debit_takes_exactly_the_amount_and_can_empty_the_wallet(self):
        uid = self.user()
        self.credit(uid, 5000, 't1')
        self.assertTrue(self.debit(uid, 2000, 'o1'))
        self.assertEqual(self.bal(uid), 3000)
        self.assertTrue(self.debit(uid, 3000, 'o2'))
        self.assertEqual(self.bal(uid), 0)
        self.assertEqual([e['balance_after_rwf'] for e in self.entries(uid)], [0, 3000, 5000])  # newest first

    def test_a_debit_beyond_the_balance_is_refused_and_changes_nothing(self):
        uid = self.user()
        self.credit(uid, 1000, 't1')
        with self.assertRaises(wallet.InsufficientFunds):
            self.debit(uid, 1001, 'o1')
        self.assertEqual(self.bal(uid), 1000)
        self.assertEqual(len(self.entries(uid)), 1)
        with self.assertRaises(wallet.InsufficientFunds):  # a wallet that never existed holds nothing
            self.debit(self.user(), 1, 'o1')

    def test_the_same_debit_twice_takes_the_money_once(self):
        uid = self.user()
        self.credit(uid, 5000, 't1')
        self.assertTrue(self.debit(uid, 2000, 'o1'))
        self.assertFalse(self.debit(uid, 2000, 'o1'))
        self.assertEqual(self.bal(uid), 3000)

    def test_amounts_must_be_whole_positive_numbers_of_rwf(self):
        uid = self.user()
        for bad in (0, -5, 5.5, '5', None, True):
            with self.subTest(amount=bad):
                with self.assertRaises(ValueError):
                    self.credit(uid, bad, 'x')
                with self.assertRaises(ValueError):
                    self.debit(uid, bad, 'x')
        with self.assertRaises(ValueError):
            self.credit(uid, 5, 'x', kind='gift')

    def test_the_ledger_always_adds_up_to_the_balance(self):
        uid = self.user()
        for i, amount in enumerate((5000, 7000, 1200)):
            self.credit(uid, amount, f't{i}')
        self.debit(uid, 4300, 'o1')
        rows = self.entries(uid)
        self.assertEqual(sum(r['amount_rwf'] for r in rows), self.bal(uid))
        self.assertEqual(rows[0]['balance_after_rwf'], self.bal(uid))

    def test_racing_debits_can_never_overdraw(self):
        uid = self.user()
        self.credit(uid, 1000, 't1')
        outcomes = []

        def go(n):
            try:
                self.debit(uid, 400, f'race-{n}')
                outcomes.append('ok')
            except wallet.InsufficientFunds:
                outcomes.append('no')

        threads = [threading.Thread(target=go, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(outcomes), ['no'] * 4 + ['ok'] * 2)
        self.assertEqual(self.bal(uid), 200)

    def test_history_is_newest_first_and_limited(self):
        uid = self.user()
        for i in range(5):
            self.credit(uid, 1000, f't{i}')
        with self.engine.begin() as c:
            rows = wallet.history(c, uid, 3)
        self.assertEqual([r['ref'] for r in rows], ['t4', 't3', 't2'])

    def test_one_persons_history_never_shows_anothers(self):
        a, b = self.user(), self.user()
        self.credit(a, 1000, 'mine')
        self.assertEqual(self.entries(b), [])

    # --- the PIN ------------------------------------------------------------------------------------------------
    def pin(self, fn, *args):
        with self.engine.begin() as c:
            return fn(c, *args)

    def test_a_pin_is_set_checked_and_never_stored_as_typed(self):
        uid = self.user()
        self.assertFalse(self.pin(wallet.has_pin, uid))
        self.assertEqual(self.pin(wallet.check_pin, uid, '4821', SECRET, CFG, NOW), 'unset')
        self.pin(wallet.set_pin, uid, '4821', SECRET, CFG, NOW)
        self.assertTrue(self.pin(wallet.has_pin, uid))
        self.assertEqual(self.pin(wallet.check_pin, uid, '4821', SECRET, CFG, NOW), 'ok')
        self.assertEqual(self.pin(wallet.check_pin, uid, '4822', SECRET, CFG, NOW), 'wrong')
        stored = self.one('SELECT pin_hash FROM wallet_accounts WHERE user_id = :u', u=uid)[0]
        self.assertNotIn('4821', stored)

    def test_a_weak_or_malformed_pin_cannot_be_set(self):
        uid = self.user()
        for bad in ('1234', '0000', '12', 'abcd', '48215'):
            with self.assertRaises(ValueError):
                self.pin(wallet.set_pin, uid, bad, SECRET, CFG, NOW)
        self.assertFalse(self.pin(wallet.has_pin, uid))

    def test_five_wrong_pins_lock_it_even_for_the_right_pin_until_the_lock_ends(self):
        uid = self.user()
        self.pin(wallet.set_pin, uid, '4821', SECRET, CFG, NOW)
        for _ in range(4):
            self.assertEqual(self.pin(wallet.check_pin, uid, '0000', SECRET, CFG, NOW), 'wrong')
        self.assertEqual(self.pin(wallet.check_pin, uid, '0000', SECRET, CFG, NOW), 'locked')
        self.assertEqual(self.pin(wallet.check_pin, uid, '4821', SECRET, CFG, NOW + timedelta(seconds=899)), 'locked')
        self.assertEqual(self.pin(wallet.check_pin, uid, '4821', SECRET, CFG, NOW + timedelta(seconds=900)), 'ok')

    def test_a_right_pin_clears_the_count_of_wrong_ones(self):
        uid = self.user()
        self.pin(wallet.set_pin, uid, '4821', SECRET, CFG, NOW)
        for _ in range(4):
            self.pin(wallet.check_pin, uid, '0000', SECRET, CFG, NOW)
        self.assertEqual(self.pin(wallet.check_pin, uid, '4821', SECRET, CFG, NOW), 'ok')
        for _ in range(4):
            self.assertEqual(self.pin(wallet.check_pin, uid, '0000', SECRET, CFG, NOW), 'wrong')

    def test_changing_the_pin_needs_the_old_one_and_counts_wrong_tries(self):
        uid = self.user()
        self.pin(wallet.set_pin, uid, '4821', SECRET, CFG, NOW)
        self.assertEqual(self.pin(wallet.change_pin, uid, '0000', '7305', SECRET, CFG, NOW), 'wrong')
        self.assertEqual(self.pin(wallet.check_pin, uid, '4821', SECRET, CFG, NOW), 'ok')
        self.assertEqual(self.pin(wallet.change_pin, uid, '4821', '7305', SECRET, CFG, NOW), 'ok')
        self.assertEqual(self.pin(wallet.check_pin, uid, '7305', SECRET, CFG, NOW), 'ok')
        self.assertEqual(self.pin(wallet.check_pin, uid, '4821', SECRET, CFG, NOW), 'wrong')
        with self.assertRaises(ValueError):
            self.pin(wallet.change_pin, uid, '7305', '1234', SECRET, CFG, NOW)
        self.assertEqual(self.pin(wallet.change_pin, self.user(), '4821', '7305', SECRET, CFG, NOW), 'unset')

    def test_resetting_the_pin_after_confirming_by_sms_unlocks_the_wallet(self):
        uid = self.user()
        self.pin(wallet.set_pin, uid, '4821', SECRET, CFG, NOW)
        for _ in range(5):
            self.pin(wallet.check_pin, uid, '0000', SECRET, CFG, NOW)
        self.assertEqual(self.pin(wallet.check_pin, uid, '4821', SECRET, CFG, NOW), 'locked')
        self.pin(wallet.set_pin, uid, '7305', SECRET, CFG, NOW)
        self.assertEqual(self.pin(wallet.check_pin, uid, '7305', SECRET, CFG, NOW), 'ok')

    # --- top-ups ------------------------------------------------------------------------------------------------
    def top_up(self, uid, amount=5000, method='mtn_momo', phone='0788123456', key='k1', cfg=CFG, provider=None):
        with self.engine.begin() as c:
            return wallet.start_top_up(c, provider or self.provider, uid, amount, method, phone, key, cfg, NOW)

    def outcome(self, top_up_id, result):
        with self.engine.begin() as c:
            return wallet.apply_top_up_outcome(c, top_up_id, result, NOW)

    def test_a_top_up_starts_pending_asks_the_provider_once_and_adds_nothing_yet(self):
        uid = self.user()
        before = len(self.provider.charges)
        t = self.top_up(uid)
        self.assertEqual((t['status'], t['amount_rwf'], t['method'], t['payer_phone']), ('pending', 5000, 'mtn_momo', '+250788123456'))
        self.assertEqual(self.provider.charges[before:], [('+250788123456', 5000, t['id'])])  # the number as we store it
        self.assertEqual(self.bal(uid), 0)

    def test_an_airtel_top_up_works_the_same(self):
        self.assertEqual(self.top_up(self.user(), method='airtel_money')['method'], 'airtel_money')

    def test_amounts_outside_the_limits_or_not_whole_numbers_are_refused(self):
        uid = self.user()
        for amount in (999, 500_001, 0, -1000, 1500.5, '5000', None, True):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    self.top_up(uid, amount=amount, key=f'a-{amount}')
        self.assertEqual(self.top_up(uid, amount=1000, key='lo')['amount_rwf'], 1000)
        self.assertEqual(self.top_up(uid, amount=500_000, key='hi')['amount_rwf'], 500_000)

    def test_only_mobile_money_methods_are_accepted_for_now(self):
        uid = self.user()
        for method in ('visa', 'mastercard', 'cash', '', None):
            with self.assertRaises(ValueError):
                self.top_up(uid, method=method, key=f'm-{method}')

    def test_a_bad_payer_phone_is_refused(self):
        uid = self.user()
        for phone in ('', '123', 'abc', None):
            with self.assertRaises(ValueError):
                self.top_up(uid, phone=phone, key=f'p-{phone}')

    def test_a_top_up_that_would_pass_the_balance_cap_is_refused(self):
        uid = self.user()
        small = wallet.WalletConfig(1000, 500_000, 600_000, 4, 5, 900)
        self.credit(uid, 450_000, 'big')
        with self.assertRaises(ValueError):
            self.top_up(uid, amount=200_000, key='over', cfg=small)
        self.assertEqual(self.top_up(uid, amount=150_000, key='fits', cfg=small)['amount_rwf'], 150_000)

    def test_the_same_request_again_is_the_same_top_up_and_one_charge(self):
        uid = self.user()
        first = self.top_up(uid, key='same')
        count = len(self.provider.charges)
        again = self.top_up(uid, key='same')
        self.assertEqual(first['id'], again['id'])
        self.assertEqual(len(self.provider.charges), count)
        with self.assertRaises(ValueError):
            self.top_up(uid, amount=9000, key='same')  # a changed request under the same key

    def test_a_key_only_means_something_to_its_own_person(self):
        a, b = self.user(), self.user()
        self.assertNotEqual(self.top_up(a, key='shared')['id'], self.top_up(b, key='shared')['id'])

    def test_a_successful_top_up_adds_its_amount_once(self):
        uid = self.user()
        t = self.top_up(uid)
        first = self.outcome(t['id'], 'succeeded')
        self.assertEqual((first['status'], first['applied']), ('succeeded', True))
        self.assertEqual(self.bal(uid), 5000)
        again = self.outcome(t['id'], 'succeeded')
        self.assertEqual((again['status'], again['applied']), ('succeeded', False))
        self.assertEqual(self.bal(uid), 5000)
        self.assertEqual(self.entries(uid)[0]['ref'], t['id'])

    def test_a_failed_or_timed_out_top_up_adds_nothing(self):
        for result in ('failed', 'timed_out'):
            uid = self.user()
            t = self.top_up(uid)
            self.assertEqual(self.outcome(t['id'], result)['status'], result)
            self.assertEqual(self.bal(uid), 0)

    def test_a_success_after_a_timeout_is_real_money_and_is_added(self):
        uid = self.user()
        t = self.top_up(uid)
        self.outcome(t['id'], 'timed_out')
        self.assertEqual(self.outcome(t['id'], 'succeeded')['status'], 'succeeded')
        self.assertEqual(self.bal(uid), 5000)

    def test_a_failure_after_a_success_changes_nothing(self):
        uid = self.user()
        t = self.top_up(uid)
        self.outcome(t['id'], 'succeeded')
        self.assertFalse(self.outcome(t['id'], 'failed')['applied'])
        self.assertEqual(self.bal(uid), 5000)

    def test_an_unknown_top_up_or_outcome_is_refused(self):
        with self.assertRaises(wallet.WalletError):
            self.outcome('nope', 'succeeded')
        t = self.top_up(self.user())
        with self.assertRaises(ValueError):
            self.outcome(t['id'], 'maybe')

    def test_stale_pending_top_ups_time_out_and_fresh_ones_do_not(self):
        uid = self.user()
        t = self.top_up(uid)
        with self.engine.begin() as c:
            self.assertEqual(wallet.expire_stale_top_ups(c, NOW + timedelta(seconds=119), 120), [])
            self.assertIn(t['id'], wallet.expire_stale_top_ups(c, NOW + timedelta(seconds=120), 120))  # others may be stale too
        with self.engine.begin() as c:
            self.assertEqual(wallet.get_top_up(c, uid, t['id'])['status'], 'timed_out')

    def test_the_payment_sweep_times_out_stale_top_ups_and_leaves_fresh_ones_and_the_result_shape_alone(self):
        from app import sweep
        from app.payments.service import PaymentsConfig
        cfg = PaymentsConfig(payment_timeout_seconds=120)
        uid = self.user()
        old, fresh = self.top_up(uid, key='old'), self.top_up(uid, key='fresh')
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE wallet_top_ups SET created_at = :t WHERE id = :i"),
                      {'t': NOW - timedelta(seconds=500), 'i': old['id']})
        result = sweep.sweep_once(self.engine, NOW, cfg)
        self.assertEqual(set(result), {'timed_out', 'errors'})
        self.assertEqual(result['errors'], 0)
        with self.engine.begin() as c:
            self.assertEqual(wallet.get_top_up(c, uid, old['id'])['status'], 'timed_out')
            self.assertEqual(wallet.get_top_up(c, uid, fresh['id'])['status'], 'pending')
        self.assertEqual(self.bal(uid), 0)

    def test_a_top_up_can_only_be_read_by_its_owner(self):
        a, b = self.user(), self.user()
        t = self.top_up(a)
        with self.engine.begin() as c:
            self.assertIsNotNone(wallet.get_top_up(c, a, t['id']))
            self.assertIsNone(wallet.get_top_up(c, b, t['id']))
            self.assertIsNone(wallet.get_top_up(c, a, 'nope'))


@unittest.skipUnless(READY, SKIP)
class OrderPaymentTests(PageHarness, unittest.TestCase):
    """Paying an order from the wallet, and the refund when it is cancelled."""

    def setUp(self):
        from app import order_flow  # noqa: F401
        from app.payments import service as payments
        self.payments = payments

    def customer(self, balance=0):
        phone = self.phone()
        uid = 'c-' + phone[-6:]
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i,'customer',:p)"), {'i': uid, 'p': phone})
            if balance:
                wallet.credit(c, uid, 'top_up', balance, 'seed-' + uid)
        return uid

    def order(self, uid, item='m1', key=None):
        from app.placement import place_order
        with self.engine.begin() as c:
            return place_order(c, uid, 'r1', [{'item_id': item, 'quantity': 1}], 'Blue gate', 1200, 0,
                               key or ('k-' + uid), self.pricing, dropoff=NEAR)

    def pay(self, uid, order_id):
        with self.engine.begin() as c:
            return self.payments.pay_with_wallet(c, uid, order_id, NOW)

    def bal(self, uid):
        with self.engine.begin() as c:
            return wallet.balance(c, uid)

    def row(self, sql, **kw):
        return self.one(sql, **kw)

    def test_paying_takes_the_total_marks_the_order_paid_and_records_a_wallet_payment(self):
        uid = self.customer(50_000)
        order = self.order(uid)
        payment = self.pay(uid, order['id'])
        self.assertEqual((payment['status'], payment['amount_rwf']), ('succeeded', order['total_rwf']))
        self.assertEqual(self.bal(uid), 50_000 - order['total_rwf'])
        self.assertEqual(self.row('SELECT payment_status FROM orders WHERE id = :o', o=order['id'])[0], 'paid')
        provider, ref = self.row('SELECT provider, provider_ref FROM payments WHERE order_id = :o', o=order['id'])
        self.assertEqual(provider, 'wallet')
        with self.engine.begin() as c:
            entry = wallet.history(c, uid, 1)[0]
        self.assertEqual((entry['kind'], entry['amount_rwf'], entry['ref']), ('order_payment', -order['total_rwf'], order['id']))

    def test_paying_twice_takes_the_money_once(self):
        uid = self.customer(50_000)
        order = self.order(uid)
        first = self.pay(uid, order['id'])
        second = self.pay(uid, order['id'])
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(self.bal(uid), 50_000 - order['total_rwf'])
        self.assertEqual(self.row('SELECT COUNT(*) FROM payments WHERE order_id = :o', o=order['id'])[0], 1)

    def test_not_enough_money_pays_nothing_and_leaves_the_order_unpaid(self):
        uid = self.customer(100)
        order = self.order(uid)
        with self.assertRaises(wallet.InsufficientFunds):
            self.pay(uid, order['id'])
        self.assertEqual(self.bal(uid), 100)
        self.assertEqual(self.row('SELECT payment_status FROM orders WHERE id = :o', o=order['id'])[0], 'unpaid')
        self.assertEqual(self.row('SELECT COUNT(*) FROM payments WHERE order_id = :o', o=order['id'])[0], 0)

    def test_someone_elses_order_cannot_be_paid(self):
        from app.order_flow import OrderNotFound
        owner, stranger = self.customer(), self.customer(50_000)
        order = self.order(owner)
        with self.assertRaises(OrderNotFound):
            self.pay(stranger, order['id'])
        self.assertEqual(self.bal(stranger), 50_000)

    def test_an_order_that_is_no_longer_open_cannot_be_paid(self):
        uid = self.customer(50_000)
        order = self.order(uid)
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE orders SET status = 'cancelled' WHERE id = :o"), {'o': order['id']})
        with self.assertRaises(self.payments.PaymentStateError):
            self.pay(uid, order['id'])
        self.assertEqual(self.bal(uid), 50_000)

    def test_an_order_with_a_mobile_money_payment_under_way_cannot_also_be_paid_from_the_wallet(self):
        uid = self.customer(50_000)
        order = self.order(uid)
        with self.engine.begin() as c:
            self.payments.start_payment(c, self.provider, uid, order['id'], '0788123456', NOW)
        with self.assertRaises(self.payments.PaymentStateError):
            self.pay(uid, order['id'])
        self.assertEqual(self.bal(uid), 50_000)

    def test_a_failed_mobile_money_payment_can_be_retried_from_the_wallet(self):
        uid = self.customer(50_000)
        order = self.order(uid)
        with self.engine.begin() as c:
            p = self.payments.start_payment(c, self.provider, uid, order['id'], '0788123456', NOW)
            self.payments.apply_outcome(c, p['id'], 'failed', NOW)
        self.assertEqual(self.pay(uid, order['id'])['status'], 'succeeded')
        self.assertEqual(self.row('SELECT payment_status FROM orders WHERE id = :o', o=order['id'])[0], 'paid')

    def cancel(self, uid, order_id):
        from app import order_flow
        with self.engine.begin() as c:
            order_flow.move_order(c, uid, order_id, 'cancelled')

    def test_cancelling_a_wallet_paid_order_gives_the_money_back_once(self):
        uid = self.customer(50_000)
        order = self.order(uid)
        self.pay(uid, order['id'])
        self.cancel(uid, order['id'])
        self.assertEqual(self.bal(uid), 50_000)
        self.assertEqual(self.row('SELECT payment_status FROM orders WHERE id = :o', o=order['id'])[0], 'refunded')
        with self.engine.begin() as c:
            entry = wallet.history(c, uid, 1)[0]
            self.assertEqual((entry['kind'], entry['amount_rwf'], entry['ref']), ('order_refund', order['total_rwf'], order['id']))
            self.assertFalse(wallet.refund_wallet_order(c, order['id']))  # asking again books nothing
        self.assertEqual(self.bal(uid), 50_000)

    def test_cancelling_an_order_paid_by_mobile_money_does_not_touch_the_wallet(self):
        uid = self.customer(7000)
        order = self.order(uid)
        with self.engine.begin() as c:
            p = self.payments.start_payment(c, self.provider, uid, order['id'], '0788123456', NOW)
            self.payments.apply_outcome(c, p['id'], 'succeeded', NOW)
        self.cancel(uid, order['id'])
        self.assertEqual(self.bal(uid), 7000)
        self.assertEqual(self.row('SELECT payment_status FROM orders WHERE id = :o', o=order['id'])[0], 'refund_pending')

    def test_cancelling_an_unpaid_order_books_no_refund(self):
        uid = self.customer(7000)
        order = self.order(uid)
        self.cancel(uid, order['id'])
        self.assertEqual(self.bal(uid), 7000)
        with self.engine.begin() as c:
            self.assertEqual([e['kind'] for e in wallet.history(c, uid, 10)], ['top_up'])


if __name__ == '__main__':
    unittest.main()
