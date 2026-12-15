"""Courier document uploads: a photo of an ID, a licence or a selfie.

Stored in the database (table uploaded_files, migration 0010). What counts as a photo is
decided from the bytes themselves, never from the file name or the type the browser
claims, so a web page or script renamed to .jpg is refused. Size, number of files per
person and the allowed types come from config/documents.json (or KE_DOCUMENTS_CONFIG).

An application points at its uploads with 'upload:<id>'. Only an admin can read one back
(read_application_document); nothing here lets the applicant or anyone else fetch it.
"""
import hashlib
import json
import os
import uuid
from dataclasses import dataclass, fields
from pathlib import Path

from app import audit, scanner as scanning
from app.auth import text

from app.kyc import DOCUMENT_KINDS

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'documents.json'
ENV_CONFIG_PATH = 'KE_DOCUMENTS_CONFIG'
REF_PREFIX = 'upload:'
KNOWN_TYPES = ('image/jpeg', 'image/png', 'image/webp')
MAX_BYTES_LIMIT = 20_000_000
MAX_FILES_LIMIT = 100
# How a stored photo is served: as the picture it is, never run as a page, never kept by a cache.
SAFE_HEADERS = {'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-store',
                'Content-Security-Policy': "default-src 'none'; sandbox", 'Content-Disposition': 'inline'}
UPLOADER_ROLES = ('customer', 'courier')  # applicants are customers; a courier may add a new photo later


class UploadError(ValueError):
    """The upload is not acceptable."""


class UploadTooLarge(UploadError):
    """Bigger than max_bytes (HTTP 413)."""


_TYPE_NAMES = {'image/jpeg': 'JPEG', 'image/png': 'PNG', 'image/webp': 'WebP'}


class UnsupportedType(UploadError):
    """Not a JPEG, PNG or WebP picture, or a type we do not accept (HTTP 415)."""


class VirusFound(UploadError):
    """The scanner found a virus in the photo (HTTP 422). The message never names the virus."""


class ScanFailed(UploadError):
    """The photo could not be checked just now, so it was not stored (HTTP 503)."""


def _whole(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name} must be a whole number from {low} to {high}, got {value!r}')
    return value


@dataclass(frozen=True)
class DocumentsConfig:
    max_bytes: int
    max_files_per_user: int
    allowed_types: tuple

    def __post_init__(self):
        _whole(self.max_bytes, 'max_bytes', 1, MAX_BYTES_LIMIT)
        _whole(self.max_files_per_user, 'max_files_per_user', 1, MAX_FILES_LIMIT)
        types = self.allowed_types
        if not isinstance(types, (list, tuple)) or not types or len(set(types)) != len(types) \
                or any(t not in KNOWN_TYPES for t in types):
            raise ValueError(f'allowed_types must be a list of distinct values from {list(KNOWN_TYPES)}')
        object.__setattr__(self, 'allowed_types', tuple(types))


def load_documents_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(DocumentsConfig)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError(f'{path}: keys must be exactly {sorted(expected)}')
    return DocumentsConfig(**data)


def size_label(n):
    """3000000 -> '3 MB', 800000 -> '800 KB': how a limit is shown to people."""
    return f'{n / 1_000_000:g} MB' if n >= 1_000_000 else f'{n // 1000} KB'


def sniff_type(data):
    """'image/png', 'image/jpeg' or 'image/webp' if the bytes start like one, else None."""
    if not isinstance(data, (bytes, bytearray)):
        return None
    head = bytes(data[:12])
    if head[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if head[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp'
    return None


def _uuid(ref):
    """The id inside 'upload:<id>', or None for anything else."""
    if not isinstance(ref, str) or not ref.startswith(REF_PREFIX):
        return None
    try:
        return str(uuid.UUID(ref[len(REF_PREFIX):]))
    except ValueError:
        return None


def store_upload(conn, cfg, user_id, kind, data, now, scanner=None):
    """Check and store one photo. Returns {'ref', 'content_type', 'size_bytes'}.

    With a `scanner` (app/scanner.py) the photo must also be scanned clean: infected raises VirusFound and a scan
    that could not be done raises ScanFailed, and either way nothing is stored."""
    if kind not in DOCUMENT_KINDS:
        raise UploadError(f'Document kind must be one of: {", ".join(DOCUMENT_KINDS)}')
    if not isinstance(data, (bytes, bytearray)):
        raise UploadError('Send the photo as a file')
    # Lock the person's row so two uploads at once cannot both slip under the file limit.
    role = conn.execute(text('SELECT role FROM users WHERE id = :i FOR UPDATE'), {'i': user_id}).scalar()
    if role not in UPLOADER_ROLES:
        raise PermissionError('Role not permitted')
    if len(data) > cfg.max_bytes:
        raise UploadTooLarge(f'The photo is too large: the limit is {size_label(cfg.max_bytes)}')
    found = sniff_type(data)
    if found is None or found not in cfg.allowed_types:
        names = [_TYPE_NAMES.get(t, t.split('/')[1].upper()) for t in cfg.allowed_types]
        raise UnsupportedType('Send a photo as ' + ', '.join(names[:-1]) + ' or ' + names[-1] if len(names) > 1
                              else 'Send a photo as ' + names[0])
    held = conn.execute(text('SELECT count(*) FROM uploaded_files WHERE owner_id = :o'), {'o': user_id}).scalar()
    if held >= cfg.max_files_per_user:
        raise UploadError(f'You have uploaded the most files allowed ({cfg.max_files_per_user})')
    if scanner is not None:  # last, so only a real photo from someone with room left costs a scan
        try:
            scanner.scan(data)
        except scanning.Infected:
            audit.log_upload_refused('upload_infected', user_id)
            raise VirusFound('That file did not pass our security check. Choose a different photo.') from None
        except scanning.ScanError:
            audit.log_upload_refused('upload_scan_unavailable', user_id)
            raise ScanFailed('We could not check that photo for viruses just now, so it was not saved. '
                             'Try again in a few minutes.') from None
    file_id = conn.execute(text(
        'INSERT INTO uploaded_files (owner_id, kind, content_type, size_bytes, sha256, data, uploaded_at) '
        'VALUES (:o, :k, :t, :s, :h, :d, :n) RETURNING id'),
        {'o': user_id, 'k': kind, 't': found, 's': len(data), 'h': hashlib.sha256(data).hexdigest(),
         'd': bytes(data), 'n': now}).scalar()
    return {'ref': f'{REF_PREFIX}{file_id}', 'content_type': found, 'size_bytes': len(data)}


def read_upload(conn, ref):
    """{'content_type', 'data'} for a reference, or None. No access check: callers decide who may ask."""
    file_id = _uuid(ref)
    if file_id is None:
        return None
    row = conn.execute(text('SELECT content_type, data FROM uploaded_files WHERE id = :i'),
                       {'i': file_id}).mappings().first()
    return None if row is None else {'content_type': row['content_type'], 'data': bytes(row['data'])}


def check_refs(conn, user_id, documents):
    """Every document must be an upload this person made for exactly that kind.

    An upload has one kind, so one photo can never stand for two documents."""
    for kind, ref in documents.items():
        file_id = _uuid(ref)
        row = None if file_id is None else conn.execute(
            text('SELECT owner_id, kind FROM uploaded_files WHERE id = :i'), {'i': file_id}).first()
        if row is None or row[0] != user_id or row[1] != kind:
            raise ValueError(f'Document {kind} must be a photo you uploaded for it')


def read_application_document(conn, admin_id, courier_id, kind):
    """An applicant's photo for the admin, or None if there is none on file. Admin only."""
    if conn.execute(text('SELECT role FROM users WHERE id = :i'), {'i': admin_id}).scalar() != 'admin':
        raise PermissionError('Admin only')
    if kind not in DOCUMENT_KINDS:
        raise UploadError(f'Document kind must be one of: {", ".join(DOCUMENT_KINDS)}')
    ref = conn.execute(text('SELECT file_ref FROM courier_documents WHERE courier_id = :c AND kind = :k'),
                       {'c': courier_id, 'k': kind}).scalar()
    return read_upload(conn, ref)
