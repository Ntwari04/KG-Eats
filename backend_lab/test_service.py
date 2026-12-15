import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from service import connect, seed, create_order, transition, claim_delivery, get_order

class OrderTests(unittest.TestCase):
    def setUp(self):
        self.db=connect()
        seed(self.db)
    def tearDown(self):
        self.db.close()
    def order(self, **overrides):
        args=dict(actor_id='customer-1',restaurant_id='r1',
                  items=[{'item_id':'m1','quantity':2}],address='Demo Kigali address',key='request-0001')
        args.update(overrides)
        return create_order(self.db,**args)
    def ready(self, order):
        for status in ('accepted','preparing','ready'):
            transition(self.db,'owner-1',order['id'],status)
    def test_totals(self):
        o=self.order()
        self.assertEqual((o['subtotal_rwf'],o['total_rwf'],o['commission_rwf']),(9000,10500,1350))
    def test_idempotent_retry(self):
        self.assertEqual(self.order()['id'],self.order()['id'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM orders').fetchone()[0],1)
    def test_changed_retry_rejected(self):
        self.order()
        with self.assertRaises(ValueError): self.order(address='Different test address')
    def test_mixed_restaurant_rejected(self):
        with self.assertRaises(ValueError): self.order(items=[{'item_id':'m3','quantity':1}])
    def test_invalid_quantity_rejected(self):
        for qty in (0,-1,21,1.5,True):
            with self.assertRaises(ValueError): self.order(items=[{'item_id':'m1','quantity':qty}])
    def test_client_price_rejected(self):
        with self.assertRaises(ValueError): self.order(items=[{'item_id':'m1','quantity':1,'price':1}])
    def test_unavailable_item_rejected(self):
        self.db.execute("UPDATE menu_items SET available=0 WHERE id='m1'")
        with self.assertRaises(ValueError): self.order()
    def test_other_customer_cannot_read(self):
        o=self.order()
        with self.assertRaises(PermissionError): get_order(self.db,'customer-2',o['id'])
    def test_other_owner_cannot_accept(self):
        o=self.order()
        with self.assertRaises(PermissionError): transition(self.db,'owner-2',o['id'],'accepted')
    def test_customer_cannot_accept(self):
        o=self.order()
        with self.assertRaises(PermissionError): transition(self.db,'customer-1',o['id'],'accepted')
    def test_cannot_skip_steps(self):
        o=self.order()
        with self.assertRaises(ValueError): transition(self.db,'owner-1',o['id'],'ready')
    def test_price_snapshot(self):
        o=self.order()
        self.db.execute("UPDATE menu_items SET price_rwf=1 WHERE id='m1'")
        self.assertEqual(get_order(self.db,'customer-1',o['id'])['subtotal_rwf'],9000)
        self.assertEqual(self.db.execute('SELECT unit_price_rwf FROM order_items').fetchone()[0],4500)
    def test_assigned_courier_only(self):
        o=self.order();self.ready(o);claim_delivery(self.db,'courier-1',o['id'])
        with self.assertRaises(PermissionError): transition(self.db,'courier-2',o['id'],'picked_up')
    def test_full_flow_and_payment_separation(self):
        o=self.order();self.ready(o);claim_delivery(self.db,'courier-1',o['id'])
        transition(self.db,'courier-1',o['id'],'picked_up')
        result=transition(self.db,'courier-1',o['id'],'delivered')
        self.assertEqual(result['payment_status'],'unpaid')
        self.assertEqual(result['status'],'delivered')
    def test_failed_order_rolls_back(self):
        with self.assertRaises(ValueError):
            self.order(items=[{'item_id':'m1','quantity':1},{'item_id':'missing','quantity':1}])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM orders').fetchone()[0],0)
    def test_two_couriers_only_one_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'race.db')
            db=connect(path);seed(db)
            o=create_order(db,'customer-1','r1',[{'item_id':'m1','quantity':1}],'Demo Kigali address','race-0001')
            for status in ('accepted','preparing','ready'): transition(db,'owner-1',o['id'],status)
            db.close()
            def claim(actor):
                connection=connect(path)
                try:
                    claim_delivery(connection,actor,o['id']);return True
                except ValueError:
                    return False
                finally:
                    connection.close()
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(claim,['courier-1','courier-2']))
            self.assertEqual(sum(results),1)

if __name__=='__main__': unittest.main()
