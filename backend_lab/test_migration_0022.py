"""Migration 0022: profile fields, wallet tables, review comments, default address, new sign-in events.

The rules that protect money and identity live in the database itself, so a bug in the app cannot break them:
a balance can never go below zero, the wallet ledger can only grow, a person has one default address.
Needs Postgres.
"""
import unittest

import pg_testdb

try:
    import sqlalchemy as sa
    from sqlalchemy.exc import DBAPIError, IntegrityError
    HAVE = pg_testdb.AVAILABLE
except ImportError:  # pragma: no cover
    HAVE = False


@unittest.skipUnless(HAVE, 'needs sqlalchemy/alembic and KE_TEST_DATABASE_URL')
class Migration0022Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url)
        with cls.engine.begin() as c:
            c.execute(sa.text(
                "INSERT INTO users (id, role, phone) VALUES ('u1','customer','+250788100001'),"
                "('u2','customer','+250788100002'),('o1','restaurant','+250788100003')"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def refused(self, sql, **params):
        """True when the database refuses the statement."""
        try:
            with self.engine.begin() as c:
                c.execute(sa.text(sql), params)
        except (IntegrityError, DBAPIError):
            return True
        return False

    def run_sql(self, sql, **params):
        with self.engine.begin() as c:
            return c.execute(sa.text(sql), params)

    # --- users -------------------------------------------------------------------------------------------------
    def test_a_user_has_optional_profile_fields_and_english_by_default(self):
        with self.engine.connect() as c:
            row = c.execute(sa.text('SELECT email, date_of_birth, gender, whatsapp_phone, language FROM users WHERE id = :i'),
                            {'i': 'u1'}).one()
        self.assertEqual(tuple(row), (None, None, None, None, 'en'))

    def test_language_is_english_or_french(self):
        for good in ('en', 'fr'):
            self.run_sql('UPDATE users SET language = :l WHERE id = :i', l=good, i='u2')
        for bad in ('rw', 'de', '', 'EN'):
            self.assertTrue(self.refused('UPDATE users SET language = :l WHERE id = :i', l=bad, i='u2'), bad)
        self.assertTrue(self.refused('UPDATE users SET language = NULL WHERE id = :i', i='u2'))

    def test_gender_is_one_of_four_answers_or_empty(self):
        for good in ('female', 'male', 'other', 'prefer_not_to_say', None):
            self.run_sql('UPDATE users SET gender = :g WHERE id = :i', g=good, i='u2')
        self.assertTrue(self.refused("UPDATE users SET gender = 'x' WHERE id = :i", i='u2'))

    def test_the_whatsapp_number_has_the_same_shape_as_a_sign_in_number(self):
        self.run_sql("UPDATE users SET whatsapp_phone = '+250788555555' WHERE id = :i", i='u2')
        for bad in ('0788555555', '+250588555555', '+25078855555', 'abc'):
            self.assertTrue(self.refused('UPDATE users SET whatsapp_phone = :w WHERE id = :i', w=bad, i='u2'), bad)

    # --- sign-in trail -----------------------------------------------------------------------------------------
    def test_the_trail_accepts_the_new_events_and_still_refuses_unknown_ones(self):
        for event in ('code_confirmed', 'profile_updated', 'phone_changed'):
            self.run_sql("INSERT INTO auth_events (phone, user_id, event) VALUES ('+250788100001','u1',:e)", e=event)
        self.assertTrue(self.refused("INSERT INTO auth_events (phone, user_id, event) VALUES ('+250788100001','u1','nope')"))

    # --- reviews and addresses ---------------------------------------------------------------------------------
    def test_a_review_comment_is_optional_and_at_most_500_characters(self):
        cols = {r[0] for r in self.run_sql("SELECT column_name FROM information_schema.columns WHERE table_name = 'order_reviews'")}
        self.assertIn('comment', cols)
        constraints = self.run_sql("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_order_reviews_comment'").scalar()
        self.assertIn('500', constraints)

    def test_a_person_has_at_most_one_default_address(self):
        self.run_sql("INSERT INTO customer_addresses (id, user_id, label, lat, lng, is_default) VALUES ('a1','u1','Home',-1.94,30.06,true)")
        self.run_sql("INSERT INTO customer_addresses (id, user_id, label, lat, lng) VALUES ('a2','u1','Work',-1.95,30.07)")
        self.assertFalse(self.run_sql("SELECT is_default FROM customer_addresses WHERE id = 'a2'").scalar())
        self.assertTrue(self.refused("UPDATE customer_addresses SET is_default = true WHERE id = 'a2'"))
        self.run_sql("INSERT INTO customer_addresses (id, user_id, label, lat, lng, is_default) VALUES ('b1','u2','Home',-1.94,30.06,true)")

    # --- wallet ------------------------------------------------------------------------------------------------
    def test_a_balance_can_never_go_below_zero(self):
        self.run_sql("INSERT INTO wallet_accounts (user_id) VALUES ('u1')")
        row = self.run_sql("SELECT balance_rwf, pin_failed FROM wallet_accounts WHERE user_id = 'u1'").one()
        self.assertEqual(tuple(row), (0, 0))
        self.assertTrue(self.refused("UPDATE wallet_accounts SET balance_rwf = -1 WHERE user_id = 'u1'"))
        self.assertTrue(self.refused("UPDATE wallet_accounts SET pin_failed = -1 WHERE user_id = 'u1'"))

    def test_the_ledger_only_grows(self):
        self.run_sql("INSERT INTO wallet_accounts (user_id) VALUES ('u2') ON CONFLICT DO NOTHING")
        self.run_sql("INSERT INTO wallet_entries (id, user_id, kind, amount_rwf, balance_after_rwf, ref) "
                     "VALUES ('e1','u2','top_up',5000,5000,'t1')")
        self.assertTrue(self.refused("UPDATE wallet_entries SET amount_rwf = 9 WHERE id = 'e1'"))
        self.assertTrue(self.refused("DELETE FROM wallet_entries WHERE id = 'e1'"))
        self.assertTrue(self.refused('TRUNCATE wallet_entries'))

    def test_ledger_signs_and_kinds_are_enforced(self):
        self.run_sql("INSERT INTO wallet_accounts (user_id) VALUES ('o1') ON CONFLICT DO NOTHING")
        base = "INSERT INTO wallet_entries (id, user_id, kind, amount_rwf, balance_after_rwf, ref) VALUES (:i,'o1',:k,:a,:b,:r)"
        self.run_sql(base, i='x1', k='top_up', a=3000, b=3000, r='r1')
        self.run_sql(base, i='x2', k='order_payment', a=-1000, b=2000, r='r2')
        self.run_sql(base, i='x3', k='order_refund', a=1000, b=3000, r='r3')
        self.assertTrue(self.refused(base, i='y1', k='top_up', a=-5, b=1, r='r4'))          # a top-up adds
        self.assertTrue(self.refused(base, i='y2', k='order_payment', a=5, b=1, r='r5'))    # a payment takes
        self.assertTrue(self.refused(base, i='y3', k='order_refund', a=-5, b=1, r='r6'))    # a refund adds
        self.assertTrue(self.refused(base, i='y4', k='top_up', a=0, b=1, r='r7'))           # nothing moved
        self.assertTrue(self.refused(base, i='y5', k='gift', a=5, b=1, r='r8'))             # unknown kind
        self.assertTrue(self.refused(base, i='y6', k='top_up', a=5, b=-1, r='r9'))          # a balance below zero

    def test_the_same_thing_is_never_booked_twice(self):
        self.run_sql("INSERT INTO wallet_accounts (user_id) VALUES ('u2') ON CONFLICT DO NOTHING")
        sql = "INSERT INTO wallet_entries (id, user_id, kind, amount_rwf, balance_after_rwf, ref) VALUES (:i,'u2','order_payment',-10,5,:r)"
        self.run_sql("INSERT INTO wallet_entries (id, user_id, kind, amount_rwf, balance_after_rwf, ref) VALUES ('once','u2','top_up',15,15,'same-ref')")
        self.assertTrue(self.refused("INSERT INTO wallet_entries (id, user_id, kind, amount_rwf, balance_after_rwf, ref) VALUES ('twice','u2','top_up',15,30,'same-ref')"))
        self.run_sql(sql, i='pay1', r='order-1')
        self.assertTrue(self.refused(sql, i='pay2', r='order-1'))   # the same order is never charged twice

    def test_a_top_up_names_one_of_the_mobile_money_methods(self):
        base = ("INSERT INTO wallet_top_ups (id, user_id, amount_rwf, method, payer_phone, status, idempotency_key) "
                "VALUES (:i,'u1',5000,:m,'+250788100001',:s,:k)")
        self.run_sql(base, i='t1', m='mtn_momo', s='pending', k='k1')
        self.run_sql(base, i='t2', m='airtel_money', s='succeeded', k='k2')
        self.assertTrue(self.refused(base, i='t3', m='visa', s='pending', k='k3'))          # no card processor yet
        self.assertTrue(self.refused(base, i='t4', m='mtn_momo', s='maybe', k='k4'))
        self.assertTrue(self.refused(base, i='t5', m='mtn_momo', s='pending', k='k1'))      # same key twice
        self.assertTrue(self.refused(
            "INSERT INTO wallet_top_ups (id, user_id, amount_rwf, method, payer_phone, status, idempotency_key) "
            "VALUES ('t6','u1',0,'mtn_momo','+250788100001','pending','k6')"))
        self.assertTrue(self.refused(
            "INSERT INTO wallet_top_ups (id, user_id, amount_rwf, method, payer_phone, status, idempotency_key) "
            "VALUES ('t7','u1',5000,'mtn_momo','0788','pending','k7')"))

    def test_every_new_table_has_row_security_on(self):
        rows = self.run_sql("SELECT relname FROM pg_class WHERE relname IN ('wallet_accounts','wallet_entries','wallet_top_ups') "
                            "AND NOT relrowsecurity").all()
        self.assertEqual(rows, [])


if __name__ == '__main__':
    unittest.main()
