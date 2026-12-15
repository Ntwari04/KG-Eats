"""Educational business-logic lab; NOT an HTTP server or production backend.

actor_id must come from trusted authentication in a future API, never a request body.
This lab has no login, payments, GPS, payouts, or frontend connection.
"""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import sqlite3
import uuid


def connect(path=':memory:'):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    db.executescript(Path(__file__).with_name('schema.sql').read_text())
    return db


@contextmanager
def transaction(db):
    # Acquire write access before reading mutable state. Concurrent writers wait
    # up to the connection timeout, then fail; a real API must handle SQLITE_BUSY.
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.execute('COMMIT')
    except Exception:
        db.execute('ROLLBACK')
        raise


def seed(db):
    """Fictional users and menus; demonstration only."""
    with transaction(db):
        db.executemany('INSERT OR IGNORE INTO users VALUES (?,?)', [
            ('customer-1','customer'), ('customer-2','customer'),
            ('owner-1','restaurant'), ('owner-2','restaurant'),
            ('courier-1','courier'), ('courier-2','courier'), ('admin-1','admin')])
        db.executemany('INSERT OR IGNORE INTO restaurants VALUES (?,?,?,?)', [
            ('r1','owner-1','Imizi Kitchen',1500),
            ('r2','owner-2','Moto Burger',1500)])
        db.executemany('INSERT OR IGNORE INTO menu_items VALUES (?,?,?,?,?)', [
            ('m1','r1','Isombe & rice',4500,1),
            ('m2','r1','Beef brochettes & chips',6500,1),
            ('m3','r2','Classic beef burger',6500,1)])


def require_role(db, actor_id, role):
    actor = db.execute('SELECT role FROM users WHERE id=?',(actor_id,)).fetchone()
    if actor is None or actor['role'] != role:
        raise PermissionError('Role not permitted')


def get_order(db, actor_id, order_id):
    row = db.execute('''SELECT o.*, r.owner_id FROM orders o
        JOIN restaurants r ON r.id=o.restaurant_id WHERE o.id=?''',(order_id,)).fetchone()
    actor = db.execute('SELECT role FROM users WHERE id=?',(actor_id,)).fetchone()
    if row is None or actor is None:
        raise PermissionError('Order unavailable')
    allowed = actor['role']=='admin' or actor_id in (
        row['customer_id'],row['owner_id'],row['courier_id'])
    if not allowed:
        raise PermissionError('Order unavailable')
    # In a real API, serialize only the fields each role needs.
    return dict(row)


def create_order(db, actor_id, restaurant_id, items, address, key):
    """items = [{'item_id':'m1','quantity':2}]. Prices are never client inputs."""
    require_role(db, actor_id, 'customer')
    if not isinstance(address,str) or not 5 <= len(address.strip()) <= 300:
        raise ValueError('Address must be 5 to 300 characters')
    if not isinstance(key,str) or not 8 <= len(key) <= 100:
        raise ValueError('Idempotency key must be 8 to 100 characters')
    if not isinstance(items,list) or not 1 <= len(items) <= 30:
        raise ValueError('Choose 1 to 30 distinct items')
    normalized = []
    seen = set()
    for item in items:
        if not isinstance(item,dict) or set(item) != {'item_id','quantity'}:
            raise ValueError('Expected only item_id and quantity')
        item_id, qty = item['item_id'], item['quantity']
        if not isinstance(item_id,str) or type(qty) is not int or not 1 <= qty <= 20:
            raise ValueError('Invalid item or quantity')
        if item_id in seen:
            raise ValueError('Duplicate item; combine quantities')
        seen.add(item_id)
        normalized.append({'item_id':item_id,'quantity':qty})
    normalized.sort(key=lambda x:x['item_id'])
    address = address.strip()
    request_hash = hashlib.sha256(json.dumps(
        [restaurant_id, normalized, address],sort_keys=True).encode()).hexdigest()
    with transaction(db):
        existing = db.execute('SELECT * FROM orders WHERE customer_id=? AND idempotency_key=?',
                              (actor_id,key)).fetchone()
        if existing:
            if existing['request_hash'] != request_hash:
                raise ValueError('Idempotency key reused for different order')
            return dict(existing)
        restaurant = db.execute('SELECT * FROM restaurants WHERE id=?',
                                (restaurant_id,)).fetchone()
        if restaurant is None:
            raise ValueError('Unknown restaurant')
        lines, subtotal = [], 0
        for item in normalized:
            row = db.execute('SELECT * FROM menu_items WHERE id=?',
                             (item['item_id'],)).fetchone()
            if row is None or row['restaurant_id'] != restaurant_id or not row['available']:
                raise ValueError('Item unavailable for this restaurant')
            qty = item['quantity']
            subtotal += row['price_rwf'] * qty
            lines.append((row['id'],row['name'],row['price_rwf'],qty))
        fee = 1500  # Illustrative constant; replace with server-side zone quote.
        commission = (subtotal * restaurant['commission_bps'] + 5000) // 10000
        order_id = str(uuid.uuid4())
        db.execute('''INSERT INTO orders
            (id,customer_id,restaurant_id,address,subtotal_rwf,delivery_rwf,
             commission_rwf,total_rwf,status,idempotency_key,request_hash)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
            (order_id,actor_id,restaurant_id,address,subtotal,fee,commission,
             subtotal+fee,'placed',key,request_hash))
        db.executemany('INSERT INTO order_items VALUES (?,?,?,?,?)',
                       [(order_id,*line) for line in lines])
        db.execute('INSERT INTO order_events(order_id,actor_id,event) VALUES (?,?,?)',
                   (order_id,actor_id,'placed'))
        return dict(db.execute('SELECT * FROM orders WHERE id=?',(order_id,)).fetchone())


def claim_delivery(db, actor_id, order_id):
    require_role(db, actor_id, 'courier')
    with transaction(db):
        changed = db.execute('''UPDATE orders SET courier_id=?
            WHERE id=? AND status='ready' AND courier_id IS NULL''',
            (actor_id,order_id)).rowcount
        if changed != 1:
            raise ValueError('Delivery unavailable or already claimed')
        db.execute('INSERT INTO order_events(order_id,actor_id,event) VALUES (?,?,?)',
                   (order_id,actor_id,'courier_assigned'))
    return get_order(db, actor_id, order_id)


def transition(db, actor_id, order_id, target):
    rules = {
        ('placed','accepted'):'restaurant',
        ('accepted','preparing'):'restaurant',
        ('preparing','ready'):'restaurant',
        ('ready','picked_up'):'courier',
        ('picked_up','delivered'):'courier',
    }
    with transaction(db):
        order = get_order(db, actor_id, order_id)
        role = rules.get((order['status'],target))
        if role is None:
            raise ValueError('Invalid order transition')
        require_role(db, actor_id, role)
        if role=='restaurant' and actor_id != order['owner_id']:
            raise PermissionError('Not your restaurant')
        if role=='courier' and actor_id != order['courier_id']:
            raise PermissionError('Not your delivery')
        db.execute('UPDATE orders SET status=? WHERE id=?',(target,order_id))
        db.execute('INSERT INTO order_events(order_id,actor_id,event) VALUES (?,?,?)',
                   (order_id,actor_id,target))
    return get_order(db, actor_id, order_id)
