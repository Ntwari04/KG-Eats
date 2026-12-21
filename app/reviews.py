"""Restaurant ratings in public, and moderating comments (config/reviews.json, or KE_REVIEWS_CONFIG).

Customers rate a delivered order once, 1 to 5 stars with an optional comment (app/dish_details.review_order). Here:
- the average shows only once a restaurant has `min_ratings_shown` ratings; before that it is "New";
- the restaurant page lists the newest `comments_shown` comments, with the customer's first name only;
- an admin can hide a comment from the public page. Its stars still count, and the restaurant still reads it.
"""
import json
import os
from dataclasses import dataclass, fields
from pathlib import Path

from sqlalchemy import text

from app.dish_details import average_tenths, rating_text
from app.quoting import RestaurantNotFound

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'reviews.json'
ENV_CONFIG_PATH = 'KE_REVIEWS_CONFIG'
ADMIN_LIST_LIMIT = 100
OWNER_LIST_LIMIT = 200


class ReviewNotFound(Exception):
    pass


@dataclass(frozen=True)
class ReviewsConfig:
    min_ratings_shown: int
    comments_shown: int

    def __post_init__(self):
        for f in fields(self):
            value = getattr(self, f.name)
            if type(value) is not int or not 1 <= value <= 100:
                raise ValueError(f'{f.name} must be a whole number from 1 to 100, got {value!r}')


def load_reviews_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(ReviewsConfig)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError(f'{path}: keys must be exactly {sorted(expected)}')
    return ReviewsConfig(**data)


def public_tenths(tenths, count, cfg):
    """The average to show, in tenths, or None while the restaurant is new."""
    return tenths if tenths is not None and count >= cfg.min_ratings_shown else None


def shown(tenths, count, cfg):
    """The average as text ('4.3'), or None while the restaurant is new."""
    return rating_text(public_tenths(tenths, count, cfg))


def summaries(conn, restaurant_ids, cfg):
    """{restaurant id: {'review_count', 'rating_tenths' (None while new), 'rating' (text or None)}}."""
    ids = list(restaurant_ids)
    out = {i: {'review_count': 0, 'rating_tenths': None, 'rating': None} for i in ids}
    if not ids:
        return out
    rows = conn.execute(text('SELECT restaurant_id, count(*) AS n, sum(stars) AS total FROM order_reviews '
                             'WHERE restaurant_id = ANY(:ids) GROUP BY restaurant_id'), {'ids': ids}).mappings()
    for r in rows:
        n = int(r['n'])
        tenths = public_tenths(average_tenths(int(r['total']), n), n, cfg)
        out[r['restaurant_id']] = {'review_count': n, 'rating_tenths': tenths, 'rating': rating_text(tenths)}
    return out


def first_name(full):
    return ((full or '').strip().split() or [None])[0]


def public_comments(conn, restaurant_id, cfg):
    """The newest comments that are not hidden: {'stars', 'comment', 'name', 'created_at'}."""
    rows = conn.execute(text(
        'SELECT v.stars, v.comment, v.created_at, u.full_name FROM order_reviews v '
        'LEFT JOIN users u ON u.id = v.user_id '
        "WHERE v.restaurant_id = :r AND v.hidden_at IS NULL AND COALESCE(btrim(v.comment), '') <> '' "
        'ORDER BY v.created_at DESC, v.order_id DESC LIMIT :n'), {'r': restaurant_id, 'n': cfg.comments_shown}).mappings()
    return [{'stars': r['stars'], 'comment': r['comment'], 'name': first_name(r['full_name']),
             'created_at': r['created_at']} for r in rows]


def for_restaurant(conn, restaurant_id, cfg):
    """The rating and the newest public comments, for the app. Raises RestaurantNotFound."""
    if conn.execute(text('SELECT 1 FROM restaurants WHERE id = :r'), {'r': restaurant_id}).first() is None:
        raise RestaurantNotFound('Restaurant not found')
    summary = summaries(conn, [restaurant_id], cfg)[restaurant_id]
    return {'rating_tenths': summary['rating_tenths'], 'review_count': summary['review_count'],
            'reviews': public_comments(conn, restaurant_id, cfg)}


def owner_reviews(conn, owner_id, limit=OWNER_LIST_LIMIT):
    """Every review of the owner's restaurants, newest first, hidden ones too (marked)."""
    rows = conn.execute(text(
        'SELECT v.order_id, v.stars, v.comment, v.created_at, v.hidden_at, r.name AS restaurant, u.full_name '
        'FROM order_reviews v JOIN restaurants r ON r.id = v.restaurant_id LEFT JOIN users u ON u.id = v.user_id '
        'WHERE r.owner_id = :o ORDER BY v.created_at DESC, v.order_id DESC LIMIT :n'),
        {'o': owner_id, 'n': limit}).mappings()
    return [dict(r, name=first_name(r['full_name']), hidden=r['hidden_at'] is not None) for r in rows]


def admin_reviews(conn, limit=ADMIN_LIST_LIMIT):
    """The newest reviews that have a comment, hidden or not, for moderation."""
    rows = conn.execute(text(
        'SELECT v.order_id, v.stars, v.comment, v.created_at, v.hidden_at, r.name AS restaurant, u.full_name '
        'FROM order_reviews v JOIN restaurants r ON r.id = v.restaurant_id LEFT JOIN users u ON u.id = v.user_id '
        "WHERE COALESCE(btrim(v.comment), '') <> '' ORDER BY v.created_at DESC, v.order_id DESC LIMIT :n"),
        {'n': limit}).mappings()
    return [dict(r, name=first_name(r['full_name']), hidden=r['hidden_at'] is not None) for r in rows]


def set_hidden(conn, admin_id, order_id, hidden):
    """Hide or show a review's comment on the public page. Raises ReviewNotFound."""
    done = conn.execute(text(
        'UPDATE order_reviews SET hidden_at = CASE WHEN :h THEN COALESCE(hidden_at, now()) END, '
        'hidden_by = CASE WHEN :h THEN :a END WHERE order_id = :o'),
        {'h': hidden, 'a': admin_id, 'o': order_id}).rowcount
    if not done:
        raise ReviewNotFound('Review not found')
