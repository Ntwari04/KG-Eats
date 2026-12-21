"""How long the sign-in trail is kept (config/retention.json, or KE_RETENTION_CONFIG).

auth_events holds phone numbers and so must not grow for ever. purge_auth_events removes the records older than
the window, in small batches, each its own transaction. It is the only thing allowed to delete from that table:
the table's trigger lets a DELETE through only in a transaction that sets ke.purge_auth_events to 'on' (see
migration 0015), and this function only ever deletes rows older than the window. Each batch leaves one audit log
line with the cut-off and the count, never a phone number.

Courier photos (ID, licence, selfie) are personal data too. purge_courier_photos applies two rules:
- the photos of a rejected applicant are removed `rejected_photos_days` after the rejection (the application, the
  decision and its reason stay; only the photos and the references to them go);
- an upload that no application points to is removed `unused_photos_days` after it was made (left over from a
  replaced application, or never sent in).
Photos of pending, approved and suspended couriers are never touched: they are the evidence for the decision.

A courier's live position (courier_positions) is removed when its delivery ends. purge_courier_positions is the
backstop for one that is left behind, for example when an order is never marked delivered: it removes positions
recorded more than `courier_positions_hours` ago. Positions are not logged one by one, since they are only ever
the latest point of a delivery in progress.

In-app notifications (app/notifications.py) go `notifications_days` after they were made, read or not.

The windows in the shipped file are placeholders for the team to agree.
"""
import json
import os
from dataclasses import dataclass, fields
from datetime import timedelta
from pathlib import Path

from app import audit
from app.auth import text

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'retention.json'
ENV_CONFIG_PATH = 'KE_RETENTION_CONFIG'
LONGEST_WINDOW_DAYS = 3650
LONGEST_POSITION_HOURS = 168  # a week: a position is only useful while a delivery is under way
DEFAULT_BATCH = 5000


@dataclass(frozen=True)
class RetentionConfig:
    auth_events_days: int      # sign-in records older than this many days are removed
    rejected_photos_days: int  # photos of a rejected applicant go this many days after the rejection
    unused_photos_days: int    # an upload no application points to goes this many days after it was made
    courier_positions_hours: int = 24  # a courier's position left behind goes this many hours after it was sent
    notifications_days: int = 90  # an inbox note goes this many days after it was made

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name == 'courier_positions_hours':
                if type(value) is not int or not 1 <= value <= LONGEST_POSITION_HOURS:
                    raise ValueError(f'{field.name} must be a whole number of hours from 1 to '
                                     f'{LONGEST_POSITION_HOURS}, got {value!r}')
            elif type(value) is not int or not 1 <= value <= LONGEST_WINDOW_DAYS:
                raise ValueError(f'{field.name} must be a whole number of days from 1 to {LONGEST_WINDOW_DAYS}, '
                                 f'got {value!r}')


def load_retention_config(path=None):
    path = Path(path or os.environ.get(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
    data = json.loads(path.read_text(encoding='utf-8'))
    expected = {f.name for f in fields(RetentionConfig)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError(f'{path}: keys must be exactly {sorted(expected)}')
    return RetentionConfig(**data)


def purge_auth_events(engine, now, cfg, batch=DEFAULT_BATCH):
    """Remove sign-in records older than the window. Returns how many were removed."""
    if type(batch) is not int or batch < 1:
        raise ValueError('batch must be a whole number of at least 1')
    cutoff = now - timedelta(days=cfg.auth_events_days)
    removed = 0
    while True:
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('ke.purge_auth_events', 'on', true)"))  # this transaction only
            count = conn.execute(text(
                'DELETE FROM auth_events WHERE id IN '
                '(SELECT id FROM auth_events WHERE created_at < :c ORDER BY id LIMIT :n)'),
                {'c': cutoff, 'n': batch}).rowcount
            if count:
                audit.record_retention_purge(conn, cutoff, count)
        removed += count
        if count < batch:
            return removed


def _purge_rejected_photos(engine, now, cfg):
    """Photos of applicants rejected long enough ago. One transaction per person, with the application row
    locked and re-checked, so someone who applies again at that moment is not caught. Only uploads older than the
    cut-off go: a fresh upload made for a new application stays."""
    cutoff = now - timedelta(days=cfg.rejected_photos_days)
    with engine.connect() as conn:
        people = conn.execute(text(
            "SELECT c.user_id FROM couriers c WHERE c.status = 'rejected' AND c.decided_at < :c AND "
            '(EXISTS (SELECT 1 FROM courier_documents d WHERE d.courier_id = c.user_id) OR '
            ' EXISTS (SELECT 1 FROM uploaded_files f WHERE f.owner_id = c.user_id AND f.uploaded_at < :c)) '
            'ORDER BY c.user_id'), {'c': cutoff}).scalars().all()
    removed = 0
    for person in people:
        with engine.begin() as conn:
            if conn.execute(text("SELECT 1 FROM couriers WHERE user_id = :u AND status = 'rejected' "
                                 'AND decided_at < :c FOR UPDATE'), {'u': person, 'c': cutoff}).first() is None:
                continue
            conn.execute(text('DELETE FROM courier_documents WHERE courier_id = :u'), {'u': person})
            count = conn.execute(text('DELETE FROM uploaded_files WHERE owner_id = :u AND uploaded_at < :c'),
                                 {'u': person, 'c': cutoff}).rowcount
            if count:
                audit.record_photo_purge(conn, 'application_photos_purged', count, courier_id=person)
            removed += count
    return removed


def _purge_unused_photos(engine, now, cfg, batch):
    cutoff = now - timedelta(days=cfg.unused_photos_days)
    removed = 0
    while True:
        with engine.begin() as conn:
            count = conn.execute(text(
                'DELETE FROM uploaded_files WHERE id IN (SELECT f.id FROM uploaded_files f WHERE f.uploaded_at < :c '
                "AND NOT EXISTS (SELECT 1 FROM courier_documents d WHERE d.file_ref = 'upload:' || f.id::text) "
                'ORDER BY f.uploaded_at, f.id LIMIT :n)'), {'c': cutoff, 'n': batch}).rowcount
            if count:
                audit.record_photo_purge(conn, 'unused_photos_purged', count)
        removed += count
        if count < batch:
            return removed


def purge_courier_photos(engine, now, cfg, batch=DEFAULT_BATCH):
    """Remove courier photos past their windows. Returns {'rejected_photos': n, 'unused_photos': n}."""
    if type(batch) is not int or batch < 1:
        raise ValueError('batch must be a whole number of at least 1')
    return {'rejected_photos': _purge_rejected_photos(engine, now, cfg),
            'unused_photos': _purge_unused_photos(engine, now, cfg, batch)}


def purge_courier_positions(engine, now, cfg, batch=DEFAULT_BATCH):
    """Remove courier positions recorded before the window. Returns how many were removed."""
    if type(batch) is not int or batch < 1:
        raise ValueError('batch must be a whole number of at least 1')
    cutoff = now - timedelta(hours=cfg.courier_positions_hours)
    removed = 0
    while True:
        with engine.begin() as conn:
            count = conn.execute(text(
                'DELETE FROM courier_positions WHERE courier_id IN (SELECT courier_id FROM courier_positions '
                'WHERE recorded_at < :c ORDER BY recorded_at, courier_id LIMIT :n)'), {'c': cutoff, 'n': batch}).rowcount
        removed += count
        if count < batch:
            return removed


def purge_notifications(engine, now, cfg, batch=DEFAULT_BATCH):
    """Remove inbox notes made before the window. Returns how many were removed."""
    if type(batch) is not int or batch < 1:
        raise ValueError('batch must be a whole number of at least 1')
    cutoff = now - timedelta(days=cfg.notifications_days)
    removed = 0
    while True:
        with engine.begin() as conn:
            count = conn.execute(text(
                'DELETE FROM notifications WHERE id IN (SELECT id FROM notifications WHERE created_at < :c '
                'ORDER BY id LIMIT :n)'), {'c': cutoff, 'n': batch}).rowcount
        removed += count
        if count < batch:
            return removed


def run_all(engine, now, cfg, batch=DEFAULT_BATCH):
    """Every retention job: {'auth_events': n, 'rejected_photos': n, 'unused_photos': n, 'courier_positions': n,
    'notifications': n}.
    A job that fails does not stop the others; the first failure is raised once they have all run."""
    result, failure = {}, None
    jobs = (('auth_events', lambda: {'auth_events': purge_auth_events(engine, now, cfg, batch)}),
            ('photos', lambda: purge_courier_photos(engine, now, cfg, batch)),
            ('positions', lambda: {'courier_positions': purge_courier_positions(engine, now, cfg, batch)}),
            ('notifications', lambda: {'notifications': purge_notifications(engine, now, cfg, batch)}))
    for _name, job in jobs:
        try:
            result.update(job())
        except Exception as exc:
            failure = failure or exc
    if failure is not None:
        raise failure
    return result
