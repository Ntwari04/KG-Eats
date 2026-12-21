"""Photos of dishes, uploaded by the restaurant that sells them (table dish_photos, migration 0024).

One photo per dish. A new upload replaces the old one under a new id, so a photo's address never changes what it
shows and may be cached for good. The bytes decide what the file is (JPEG, PNG or WebP), never its name or the
type the browser claims; the upload cap is menu.json's photo_max_bytes. With a scanner (app/scanner.py) the photo must
also scan clean. It is then stood upright, shrunk to photo_max_side_px on its longer side and saved as a JPEG with
none of the phone's metadata, so a menu photo never gives away where it was taken.

Only dish_photos is ever served publicly. Courier identity photos live in uploaded_files and are never reachable
from here.
"""
import hashlib
import io
import uuid
import warnings

from PIL import Image, ImageOps

from app import audit, documents, scanner as scanning
from app.audit import record_catalog_event
from app.auth import text
from app.menu import MenuItemNotFound

URL_PREFIX = '/app/dish-photos/'
# public food photos: a cache may keep them for good, because a new photo gets a new address
SERVE_HEADERS = {'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'public, max-age=31536000, immutable',
                 'Content-Security-Policy': "default-src 'none'; sandbox", 'Content-Disposition': 'inline'}


MAX_PIXELS = 50_000_000  # a phone camera stays well under; a file that opens into more is refused, not decoded


def shrink(data, max_side, quality):
    """The photo as a JPEG at most `max_side` px on its longer side, upright, without metadata. Never enlarged.

    Raises documents.UnsupportedType when the picture cannot be read or opens into an enormous image."""
    unreadable = documents.UnsupportedType('We could not read that photo. Take it again or choose another one.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
            if image.width * image.height > MAX_PIXELS:
                raise unreadable
            image.load()
            image = ImageOps.exif_transpose(image)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise unreadable from None
    if image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info):
        rgba = image.convert('RGBA')
        flat = Image.new('RGB', rgba.size, (255, 255, 255))  # see-through parts on white, as the menu shows them
        flat.paste(rgba, mask=rgba.getchannel('A'))
        image = flat
    elif image.mode != 'RGB':
        image = image.convert('RGB')
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, 'JPEG', quality=quality, optimize=True, progressive=True)  # no exif=: nothing of the phone's kept
    return out.getvalue()


def url(photo_id):
    return f'{URL_PREFIX}{photo_id}'


def _owned_item(conn, owner_id, item_id):
    role = conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': owner_id}).scalar()
    if role != 'restaurant':
        raise PermissionError('Restaurant owners only')
    row = conn.execute(text('SELECT m.id FROM menu_items m JOIN restaurants r ON r.id = m.restaurant_id '
                            'WHERE m.id = :i AND r.owner_id = :o FOR UPDATE OF m'),
                       {'i': item_id, 'o': owner_id}).first()
    if row is None:
        raise MenuItemNotFound('Dish not found')  # someone else's dish looks the same as no dish


def set_photo(conn, owner_id, item_id, data, now, max_bytes, scanner=None, max_side=1200, quality=82):
    """Store `data` as the photo of a dish this owner sells, replacing any photo it had. Returns {'id', 'url'}."""
    _owned_item(conn, owner_id, item_id)
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise documents.UploadError('Choose a photo to upload.')
    if len(data) > max_bytes:
        raise documents.UploadTooLarge(f'The photo is too large: the limit is {documents.size_label(max_bytes)}. '
                                       'Choose a smaller one or take it at a lower quality.')
    found = documents.sniff_type(data)
    if found is None:
        raise documents.UnsupportedType('Send the photo as JPEG, PNG or WebP.')
    if scanner is not None:
        try:
            scanner.scan(data)
        except scanning.Infected:
            audit.log_upload_refused('upload_infected', owner_id)
            raise documents.VirusFound('That file did not pass our security check. Choose a different photo.') from None
        except scanning.ScanError:
            audit.log_upload_refused('upload_scan_unavailable', owner_id)
            raise documents.ScanFailed('We could not check that photo for viruses just now, so it was not saved. '
                                       'Try again in a few minutes.') from None
    data, found = shrink(data, max_side, quality), 'image/jpeg'
    photo_id = str(uuid.uuid4())
    had = conn.execute(text('SELECT id FROM dish_photos WHERE item_id = :i'), {'i': item_id}).scalar()
    conn.execute(text(
        'INSERT INTO dish_photos (item_id, id, content_type, size_bytes, sha256, data, uploaded_by, uploaded_at) '
        'VALUES (:i, :p, :t, :s, :h, :d, :o, :n) ON CONFLICT (item_id) DO UPDATE SET id = EXCLUDED.id, '
        'content_type = EXCLUDED.content_type, size_bytes = EXCLUDED.size_bytes, sha256 = EXCLUDED.sha256, '
        'data = EXCLUDED.data, uploaded_by = EXCLUDED.uploaded_by, uploaded_at = EXCLUDED.uploaded_at'),
        {'i': item_id, 'p': photo_id, 't': found, 's': len(data), 'h': hashlib.sha256(data).hexdigest(),
         'd': bytes(data), 'o': owner_id, 'n': now})
    record_catalog_event(conn, owner_id, 'menu_item', item_id, 'photo_changed',
                         str(had) if had else None, photo_id)
    return {'id': photo_id, 'url': url(photo_id)}


def remove_photo(conn, owner_id, item_id):
    """Take the photo off a dish this owner sells. Removing a photo the dish does not have is not an error."""
    _owned_item(conn, owner_id, item_id)
    had = conn.execute(text('DELETE FROM dish_photos WHERE item_id = :i RETURNING id'), {'i': item_id}).scalar()
    if had:
        record_catalog_event(conn, owner_id, 'menu_item', item_id, 'photo_removed', str(had), None)


def read_photo(conn, photo_id):
    """{'content_type', 'data'} of a dish photo, or None. Anyone may ask: it is on a public menu."""
    try:
        photo_id = str(uuid.UUID(photo_id))
    except (TypeError, ValueError):
        return None
    row = conn.execute(text('SELECT content_type, data FROM dish_photos WHERE id = :i'),
                       {'i': photo_id}).mappings().first()
    return None if row is None else {'content_type': row['content_type'], 'data': bytes(row['data'])}


def ids_for(conn, item_ids):
    """{item_id: photo id} for the dishes among `item_ids` that have an uploaded photo."""
    item_ids = [i for i in set(item_ids) if i]
    if not item_ids:
        return {}
    rows = conn.execute(text('SELECT item_id, id FROM dish_photos WHERE item_id = ANY(:i)'), {'i': item_ids}).all()
    return {item: str(pid) for item, pid in rows}
