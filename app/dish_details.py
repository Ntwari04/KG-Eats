"""Dish details for the Food Details screen: description, ingredients, prep time and real ratings.

Rules (docs/build-plan.md):
- The restaurant that owns a dish writes its description (up to 400 characters) and ingredients (up to 12, each
  up to 30 characters). Anybody else gets the same "not found" answer as for a dish that does not exist.
- Prep time belongs to the restaurant: 5 to 180 minutes, the limit migration 0019 already enforces.
- A rating is never made up. It is the average of the 1 to 5 stars customers gave after a delivered order, one
  review per order, stored in tenths (47 means 4.7) on the restaurant. No reviews means no rating.

Every write runs in the caller's transaction and raises before writing, so a bad edit never half-applies.
"""
from app.auth import text  # lazy sqlalchemy import, so the pure rules work without it

MAX_DESCRIPTION = 400
MAX_INGREDIENTS = 12
MAX_INGREDIENT_LENGTH = 30


class DishNotFound(LookupError):
    """No such dish on that restaurant, or not owned by this user."""


class OrderNotReviewable(LookupError):
    """No such order, someone else's, or not delivered yet."""


class AlreadyReviewed(Exception):
    """The order already has its one review."""


def _clean(value, what):
    if any(ord(ch) < 32 for ch in value):
        raise ValueError(f'{what} cannot contain control characters.')
    return value.strip()


MAX_CATEGORY = 30


def check_category(value):
    """A dish category such as "Chicken" or "Fast Food": 1 to 30 characters of plain text."""
    if type(value) is not str:
        raise ValueError('The category must be text.')
    value = _clean(value, 'The category')
    if not value:
        raise ValueError('Give the dish a category, for example Chicken.')
    if len(value) > MAX_CATEGORY:
        raise ValueError(f'Keep the category to {MAX_CATEGORY} characters or fewer.')
    return value


def check_description(value):
    if type(value) is not str:
        raise ValueError('The description must be text.')
    value = _clean(value.replace('\r\n', ' ').replace('\n', ' '), 'The description')
    if len(value) > MAX_DESCRIPTION:
        raise ValueError(f'Keep the description to {MAX_DESCRIPTION} characters or fewer.')
    return value


def parse_ingredients(raw):
    """'Lettuce, onion\\ncheese' -> ['Lettuce', 'onion', 'cheese']. Blanks and repeats are dropped."""
    if raw is None:
        return []
    if type(raw) is not str:
        raise ValueError('Ingredients must be text.')
    found, seen = [], set()
    for part in raw.replace('\r\n', '\n').replace('\n', ',').split(','):
        item = _clean(part, 'An ingredient')
        if not item or item.casefold() in seen:
            continue
        if len(item) > MAX_INGREDIENT_LENGTH:
            raise ValueError(f'Each ingredient must be {MAX_INGREDIENT_LENGTH} characters or fewer.')
        seen.add(item.casefold())
        found.append(item)
    if len(found) > MAX_INGREDIENTS:
        raise ValueError(f'List at most {MAX_INGREDIENTS} ingredients.')
    return found


def check_prep_time(minutes):
    if type(minutes) is not int or not 5 <= minutes <= 180:
        raise ValueError('Prep time must be a whole number of minutes, from 5 to 180.')
    return minutes


def check_stars(stars):
    if type(stars) is not int or not 1 <= stars <= 5:
        raise ValueError('Give 1 to 5 stars.')
    return stars


MAX_COMMENT = 500


def check_comment(comment):
    """The optional feedback text, tidied: None when empty. Raises ValueError (never repeating the text) when it is too
    long, not text, or holds control characters."""
    if comment is None:
        return None
    if not isinstance(comment, str):
        raise ValueError('Write the feedback as text.')
    comment = comment.replace('\r\n', '\n').replace('\r', '\n').strip()
    if len(comment) > MAX_COMMENT:
        raise ValueError(f'Keep the feedback to {MAX_COMMENT} characters or fewer.')
    if any(ord(c) < 32 and c != '\n' or ord(c) == 127 for c in comment):
        raise ValueError('The feedback has a character we cannot save.')
    return comment or None


def average_tenths(star_sum, count):
    """The average in tenths, halves rounded up: 13 stars over 3 reviews is 43 (4.3). None with no reviews."""
    if not count:
        return None
    return (star_sum * 20 + count) // (2 * count)


def rating_text(tenths):
    return None if tenths is None else f'{tenths // 10}.{tenths % 10}'


def get_dish(conn, restaurant_id, item_id):
    row = conn.execute(text(
        'SELECT m.id, m.name, m.price_rwf, m.available, m.category, m.description, m.ingredients, '
        'r.id AS restaurant_id, r.name AS restaurant_name, r.prep_time_minutes, r.rating_tenths '
        'FROM menu_items m JOIN restaurants r ON r.id = m.restaurant_id '
        'WHERE m.id = :i AND r.id = :r'), {'i': item_id, 'r': restaurant_id}).mappings().first()
    if row is None:
        raise DishNotFound('Dish not found')
    count = conn.execute(text('SELECT count(*) FROM order_reviews WHERE restaurant_id = :r'),
                         {'r': restaurant_id}).scalar()
    out = dict(row)
    out['ingredients'] = parse_ingredients(row['ingredients'])
    out['review_count'] = count
    return out


def _owner_only(conn, owner_id):
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')


def update_details(conn, owner_id, item_id, description, ingredients_raw, category=None):
    _owner_only(conn, owner_id)
    description = check_description(description)
    category = None if category is None else check_category(category)  # None leaves it as it is
    ingredients = parse_ingredients(ingredients_raw)
    row = conn.execute(text(
        'SELECT m.id FROM menu_items m JOIN restaurants r ON r.id = m.restaurant_id '
        'WHERE m.id = :i AND r.owner_id = :o FOR UPDATE OF m'), {'i': item_id, 'o': owner_id}).first()
    if row is None:
        raise DishNotFound('Dish not found')
    conn.execute(text('UPDATE menu_items SET description = :d, ingredients = :g WHERE id = :i'),
                 {'d': description, 'g': ', '.join(ingredients), 'i': item_id})
    if category is not None:
        conn.execute(text('UPDATE menu_items SET category = :c WHERE id = :i'), {'c': category, 'i': item_id})
    return {'id': item_id, 'description': description, 'ingredients': ingredients}


def set_prep_time(conn, owner_id, restaurant_id, minutes):
    _owner_only(conn, owner_id)
    check_prep_time(minutes)
    row = conn.execute(text('SELECT id FROM restaurants WHERE id = :r AND owner_id = :o FOR UPDATE'),
                       {'r': restaurant_id, 'o': owner_id}).first()
    if row is None:
        raise DishNotFound('Restaurant not found')
    conn.execute(text('UPDATE restaurants SET prep_time_minutes = :m WHERE id = :r'),
                 {'m': minutes, 'r': restaurant_id})
    return minutes


def review_order(conn, user_id, order_id, stars, comment=None):
    """Record the customer's one review of a delivered order (stars, and an optional comment) and refresh the
    restaurant's rating."""
    check_stars(stars)
    comment = check_comment(comment)
    order = conn.execute(text('SELECT restaurant_id, status FROM orders WHERE id = :o AND customer_id = :u '
                              'FOR UPDATE'), {'o': order_id, 'u': user_id}).mappings().first()
    if order is None or order['status'] != 'delivered':
        raise OrderNotReviewable('Order not found or not delivered')
    restaurant_id = order['restaurant_id']
    conn.execute(text('SELECT id FROM restaurants WHERE id = :r FOR UPDATE'), {'r': restaurant_id})
    inserted = conn.execute(text(
        'INSERT INTO order_reviews (order_id, restaurant_id, user_id, stars, comment) VALUES (:o, :r, :u, :s, :c) '
        'ON CONFLICT (order_id) DO NOTHING'),
        {'o': order_id, 'r': restaurant_id, 'u': user_id, 's': stars, 'c': comment}).rowcount
    if not inserted:
        raise AlreadyReviewed('Order already reviewed')
    total, count = conn.execute(text('SELECT COALESCE(sum(stars), 0), count(*) FROM order_reviews '
                                     'WHERE restaurant_id = :r'), {'r': restaurant_id}).one()
    tenths = average_tenths(int(total), int(count))
    conn.execute(text('UPDATE restaurants SET rating_tenths = :t WHERE id = :r'), {'t': tenths, 'r': restaurant_id})
    return {'stars': stars, 'rating_tenths': tenths, 'review_count': int(count)}


def order_review(conn, user_id, order_id):
    """The stars this customer gave this order, or None."""
    return conn.execute(text('SELECT stars FROM order_reviews WHERE order_id = :o AND user_id = :u'),
                        {'o': order_id, 'u': user_id}).scalar()


REVIEW_LIST_LIMIT = 30


def delivered_for_review(conn, user_id, limit=None):
    """The customer's delivered orders, newest first (at most REVIEW_LIST_LIMIT), each with the restaurant's name and
    their review if they gave one."""
    limit = REVIEW_LIST_LIMIT if limit is None else limit
    rows = conn.execute(text(
        'SELECT o.id, o.created_at, r.name AS restaurant, v.stars, v.comment '
        'FROM orders o JOIN restaurants r ON r.id = o.restaurant_id '
        'LEFT JOIN order_reviews v ON v.order_id = o.id '
        "WHERE o.customer_id = :u AND o.status = 'delivered' ORDER BY o.created_at DESC, o.id LIMIT :n"),
        {'u': user_id, 'n': limit}).mappings().all()
    return [dict(r) for r in rows]


def order_review_of(conn, order_id):
    """The stars on an order that the caller has already shown to be the customer's own, or None."""
    return conn.execute(text('SELECT stars FROM order_reviews WHERE order_id = :o'), {'o': order_id}).scalar()


def owner_categories(conn, owner_id):
    """{item_id: category} for the owner's dishes."""
    _owner_only(conn, owner_id)
    return {r['id']: r['category'] for r in conn.execute(text(
        'SELECT m.id, m.category FROM menu_items m JOIN restaurants r ON r.id = m.restaurant_id '
        'WHERE r.owner_id = :o'), {'o': owner_id}).mappings()}


def owner_details(conn, owner_id):
    """What the owner has written so far: ({item_id: (description, ingredients text)}, {restaurant_id: prep minutes})."""
    _owner_only(conn, owner_id)
    dishes = {r['id']: (r['description'], r['ingredients']) for r in conn.execute(text(
        'SELECT m.id, m.description, m.ingredients FROM menu_items m JOIN restaurants r ON r.id = m.restaurant_id '
        'WHERE r.owner_id = :o'), {'o': owner_id}).mappings()}
    prep = {r['id']: r['prep_time_minutes'] for r in conn.execute(text(
        'SELECT id, prep_time_minutes FROM restaurants WHERE owner_id = :o'), {'o': owner_id}).mappings()}
    return dishes, prep
