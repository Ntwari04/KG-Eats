from service import connect, seed, create_order, transition, claim_delivery

db = connect()  # In-memory; no persistent personal information.
seed(db)
order = create_order(db, 'customer-1', 'r1',
                     [{'item_id':'m1','quantity':2}],
                     'Demo address near Kimironko market', 'demo-order-0001')
print('Created:', order['id'])
print('Food:', order['subtotal_rwf'], 'RWF')
print('Delivery:', order['delivery_rwf'], 'RWF')
print('Customer total:', order['total_rwf'], 'RWF')
print('Restaurant commission:', order['commission_rwf'], 'RWF')
for status in ('accepted','preparing','ready'):
    transition(db,'owner-1',order['id'],status)
    print('Restaurant:',status)
claim_delivery(db,'courier-1',order['id'])
for status in ('picked_up','delivered'):
    order = transition(db,'courier-1',order['id'],status)
    print('Courier:',status)
print('Payment:', order['payment_status'], '(no payment integration)')
db.close()
