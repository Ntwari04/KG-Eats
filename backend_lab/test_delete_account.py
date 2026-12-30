"""A customer deleting their own account: identity is removed, the money records stay (decided 30 Dec 2026)."""
import html
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_web import PageHarness, READY, SKIP, client  # noqa: E402

try:
    import sqlalchemy as sa
except ImportError:
    sa = None

PAGE, SEND = '/app/more/delete', '/app/more/delete/send'


@unittest.skipUnless(READY, SKIP)
class DeleteAccountTests(PageHarness, unittest.TestCase):
    def sql(self, sql, **kw):
        with self.engine.begin() as c:
            r = c.execute(sa.text(sql), kw)
            return r.fetchall() if r.returns_rows else None

    def user(self, b):
        return self.one('SELECT id FROM users WHERE phone = :p', p=b.phone)[0]

    def code_for(self, b):
        self.assertEqual(b.post(SEND).status_code, 200)
        return self.sender.last(b.phone)

    def delete(self, b):
        return b.post(PAGE, data={'code': self.code_for(b)})

    def delivered(self, b):
        oid = self.placed_order_id(b)
        self.pay(b, oid)
        self.sql("UPDATE orders SET status = 'delivered' WHERE id = :o", o=oid)
        return oid

    def filled(self):
        """A customer with something of every kind that names them, and one finished order."""
        b = self.browser()
        oid = self.delivered(b)
        uid = self.user(b)
        self.sql("UPDATE users SET full_name='Aline Test', email='aline@example.test', date_of_birth='1990-01-02', "
                 "gender='female', whatsapp_phone=phone, preferred_payer_phone=phone WHERE id=:u", u=uid)
        self.sql("INSERT INTO customer_addresses (id,user_id,label,landmark,lat,lng,created_at,is_default) "
                 "VALUES ('a-'||:u,:u,'Home','Blue gate',-1.95,30.06,now(),true)", u=uid)
        self.sql("INSERT INTO favourite_restaurants (customer_id,restaurant_id,created_at) VALUES (:u,'r1',now())", u=uid)
        self.sql("INSERT INTO order_reviews (order_id,restaurant_id,user_id,stars,created_at,comment) "
                 "VALUES (:o,'r1',:u,4,now(),'I live by the pharmacy')", o=oid, u=uid)
        self.sql("INSERT INTO wallet_accounts (user_id,balance_rwf,pin_hash,pin_failed,updated_at) "
                 "VALUES (:u,0,'x',0,now())", u=uid)
        return b, uid, oid

    def test_the_page_says_what_is_erased_and_kept_and_is_linked_from_security(self):
        b = self.browser()
        page = html.unescape(b.get(PAGE).text)
        for words in ('Delete my account', 'cannot be undone', 'Order and payment records are kept', 'Text me a code'):
            self.assertIn(words, page)
        self.assertIn(f'href="{PAGE}"', b.get('/app/more/personal/security').text)

    def test_identity_goes_and_the_money_records_stay(self):
        b, uid, oid = self.filled()
        money = self.one('SELECT total_rwf, commission_rwf, status, payment_status FROM orders WHERE id=:o', o=oid)
        r = self.delete(b)
        self.assertEqual((r.status_code, r.headers['location']), (303, '/app/welcome?deleted=1'))
        self.assertEqual(tuple(self.one(
            'SELECT phone, full_name, email, date_of_birth, gender, whatsapp_phone, preferred_payer_phone '
            'FROM users WHERE id=:u', u=uid)), (None,) * 7)
        o = self.one('SELECT address, customer_name, delivery_instructions, dropoff_lat, dropoff_lng '
                     'FROM orders WHERE id=:o', o=oid)
        self.assertEqual(tuple(o), ('Removed', 'Deleted customer', '', None, None))
        self.assertEqual(money, self.one(
            'SELECT total_rwf, commission_rwf, status, payment_status FROM orders WHERE id=:o', o=oid))
        self.assertEqual(tuple(self.one('SELECT payer_phone, status FROM payments WHERE order_id=:o', o=oid)),
                         (None, 'succeeded'))
        self.assertEqual(tuple(self.one('SELECT stars, comment FROM order_reviews WHERE order_id=:o', o=oid)), (4, None))
        for table, column in (('customer_addresses', 'user_id'), ('favourite_restaurants', 'customer_id'),
                              ('notifications', 'user_id'), ('wallet_accounts', 'user_id'),
                              ('push_subscriptions', 'user_id'), ('customer_favorites', 'user_id')):
            self.assertEqual(self.one(f'SELECT count(*) FROM {table} WHERE {column}=:u', u=uid)[0], 0, table)
        self.assertEqual(self.one('SELECT count(*) FROM auth_codes WHERE phone=:p', p=b.phone)[0], 0)

    def test_the_session_ends_and_the_same_number_starts_afresh(self):
        b, uid, _ = self.filled()
        token = self.auth.create_token(uid, __import__('test_web').NOW)
        self.delete(b)
        self.assertEqual(b.get('/app/orders').status_code, 303)
        old = client(self.app).get('/app/orders', headers={'cookie': f'{self.app.state.session_cookie}={token}'})
        self.assertEqual(old.status_code, 303)
        self.assertIn('Your account has been deleted', b.get('/app/welcome?deleted=1').text)
        again = self.browser(phone=b.phone)
        self.assertNotEqual(self.user(again), uid)
        self.assertNotIn('Aline', again.get('/app/more/personal').text)

    def test_a_wrong_code_or_no_code_deletes_nothing(self):
        b, uid, _ = self.filled()
        right = self.code_for(b)
        wrong = '000000' if right != '000000' else '111111'
        self.assertEqual(b.post(PAGE, data={'code': wrong}).status_code, 401)
        self.assertEqual(b.post(PAGE, data={}).status_code, 401)
        self.assertEqual(self.one('SELECT full_name FROM users WHERE id=:u', u=uid)[0], 'Aline Test')

    def test_unfinished_business_blocks_deletion_and_says_why(self):
        cases = {
            'an order is still on its way': "UPDATE orders SET status='preparing' WHERE id=:o",
            'a refund is still owed to you': "UPDATE orders SET status='cancelled', payment_status='refund_pending' WHERE id=:o",
            'a payment is still being processed': "UPDATE payments SET status='pending' WHERE order_id=:o",
            'your wallet still holds money': "UPDATE wallet_accounts SET balance_rwf=500 WHERE user_id=:u",
        }
        for reason, sql in cases.items():
            with self.subTest(reason):
                b, uid, oid = self.filled()
                code = self.code_for(b)
                self.sql(sql, o=oid, u=uid)
                r = b.post(PAGE, data={'code': code})
                self.assertEqual(r.status_code, 409)
                self.assertIn(reason, html.unescape(r.text))
                self.assertEqual(self.one('SELECT phone FROM users WHERE id=:u', u=uid)[0], b.phone)
                self.assertIn(reason, html.unescape(b.get(PAGE).text))

    def test_an_applicant_to_deliver_or_to_list_a_restaurant_must_ask_staff(self):
        b = self.browser()
        uid = self.user(b)
        self.sql("INSERT INTO couriers (user_id, full_name, vehicle, payout_phone, status, submitted_at, online) "
                 "VALUES (:u,'A B','motorbike','+250788000999','pending',now(),false)", u=uid)
        r = self.delete(b)
        self.assertEqual(r.status_code, 409)
        self.assertIn('contact Kigali Eats', html.unescape(r.text))

    def test_only_customers_and_only_from_our_own_pages(self):
        owner = self.api_token('+250788300002')
        r = client(self.app).post(PAGE, data={'code': '1'},
                                  headers={'cookie': f'{self.app.state.session_cookie}={owner}'})
        self.assertNotEqual(r.status_code, 200)
        self.assertEqual(self.one("SELECT phone FROM users WHERE id='owner-1'")[0], '+250788300002')
        b, uid, _ = self.filled()
        r = b.post(PAGE, data={'code': self.code_for(b)}, headers={'origin': 'https://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.one('SELECT phone FROM users WHERE id=:u', u=uid)[0], b.phone)
        self.assertEqual(client(self.app).get(PAGE).status_code, 303)

    def test_staff_screens_still_work_afterwards(self):
        b, _, oid = self.filled()
        self.delete(b)
        admin = client(self.app)
        admin.cookies.set(self.app.state.session_cookie, self.api_token('+250788300001'))
        for path in ('/app/admin/operations', f'/app/admin/orders/{oid}', f'/app/admin/search?q={oid[:8]}',
                     '/app/admin/refunds', '/app/admin/reviews', '/app/admin/sign-ins'):
            self.assertEqual(admin.get(path).status_code, 200, path)

    def test_it_is_in_french_too(self):
        b = self.browser()
        b.post('/app/more/language', data={'language': 'fr'})
        self.assertIn('Supprimer mon compte', html.unescape(b.get(PAGE).text))


if __name__ == '__main__':
    unittest.main()
