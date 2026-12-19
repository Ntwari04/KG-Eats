"""A customer's favourite restaurants (table favourite_restaurants, migration 0028).

Adding is idempotent and removing one that is not there is not an error, so a double tap never fails. A customer
keeps at most MAX_FAVOURITES: enough for anyone, and it bounds the Home and More pages.
"""
from app.auth import text

MAX_FAVOURITES = 100


class RestaurantNotFound(Exception):
    pass


class TooManyFavourites(Exception):
    pass


def ids(conn, customer_id):
    """The customer's favourite restaurant ids, as a set."""
    return set(conn.execute(text('SELECT restaurant_id FROM favourite_restaurants WHERE customer_id = :u'),
                            {'u': customer_id}).scalars())


def add(conn, customer_id, restaurant_id):
    if conn.execute(text('SELECT 1 FROM restaurants WHERE id = :r'), {'r': restaurant_id}).first() is None:
        raise RestaurantNotFound('Restaurant not found')
    # one customer's favourites are changed one at a time, so the count below cannot be raced past the limit
    conn.execute(text('SELECT id FROM users WHERE id = :u FOR UPDATE'), {'u': customer_id})
    if conn.execute(text('SELECT 1 FROM favourite_restaurants WHERE customer_id = :u AND restaurant_id = :r'),
                    {'u': customer_id, 'r': restaurant_id}).first():
        return
    count = conn.execute(text('SELECT COUNT(*) FROM favourite_restaurants WHERE customer_id = :u'),
                         {'u': customer_id}).scalar()
    if count >= MAX_FAVOURITES:
        raise TooManyFavourites(f'At most {MAX_FAVOURITES} favourite restaurants')
    conn.execute(text('INSERT INTO favourite_restaurants (customer_id, restaurant_id) VALUES (:u, :r) '
                      'ON CONFLICT DO NOTHING'), {'u': customer_id, 'r': restaurant_id})


def remove(conn, customer_id, restaurant_id):
    conn.execute(text('DELETE FROM favourite_restaurants WHERE customer_id = :u AND restaurant_id = :r'),
                 {'u': customer_id, 'r': restaurant_id})


def listed(conn, customer_id):
    """[{'id', 'name'}] newest favourite first."""
    return [dict(r) for r in conn.execute(text(
        'SELECT r.id, r.name FROM favourite_restaurants f JOIN restaurants r ON r.id = f.restaurant_id '
        'WHERE f.customer_id = :u ORDER BY f.created_at DESC, r.id'), {'u': customer_id}).mappings()]
