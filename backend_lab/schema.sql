PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (
 id TEXT PRIMARY KEY,
 role TEXT NOT NULL CHECK(role IN ('customer','restaurant','courier','admin'))
);
CREATE TABLE IF NOT EXISTS restaurants (
 id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES users(id),
 name TEXT NOT NULL, commission_bps INTEGER NOT NULL CHECK(commission_bps BETWEEN 0 AND 10000)
);
CREATE TABLE IF NOT EXISTS menu_items (
 id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
 name TEXT NOT NULL, price_rwf INTEGER NOT NULL CHECK(price_rwf >= 0),
 available INTEGER NOT NULL DEFAULT 1 CHECK(available IN (0,1))
);
CREATE TABLE IF NOT EXISTS orders (
 id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES users(id),
 restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
 courier_id TEXT REFERENCES users(id), address TEXT NOT NULL,
 subtotal_rwf INTEGER NOT NULL CHECK(subtotal_rwf >= 0),
 delivery_rwf INTEGER NOT NULL CHECK(delivery_rwf >= 0),
 commission_rwf INTEGER NOT NULL CHECK(commission_rwf >= 0),
 total_rwf INTEGER NOT NULL CHECK(total_rwf = subtotal_rwf + delivery_rwf),
 status TEXT NOT NULL CHECK(status IN ('placed','accepted','preparing','ready','picked_up','delivered','cancelled')),
 payment_status TEXT NOT NULL DEFAULT 'unpaid' CHECK(payment_status IN ('unpaid','pending','paid','failed','refund_pending','refunded')),
 idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(customer_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS order_items (
 order_id TEXT NOT NULL REFERENCES orders(id), item_id TEXT NOT NULL REFERENCES menu_items(id),
 name_snapshot TEXT NOT NULL, unit_price_rwf INTEGER NOT NULL CHECK(unit_price_rwf >= 0),
 quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 20),
 PRIMARY KEY(order_id,item_id)
);
CREATE TABLE IF NOT EXISTS order_events (
 id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
 actor_id TEXT NOT NULL REFERENCES users(id), event TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
