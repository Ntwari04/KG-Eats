"""Heartbeats of background jobs (table job_heartbeats), read by the admin board.

beat() is called at the end of every round of a job; status() says whether the job looks alive:
    never    no round has been recorded
    stale    the last round finished `stale_minutes` or more ago (the job has gone quiet or stopped)
    failing  the last round is recent but went wrong (the record says the kind of error, never its message)
    running  the last round is recent and went well
"""
import re
from datetime import timedelta

from app.auth import text

PAYMENT_SWEEP = 'payment_sweep'
JOBS = (PAYMENT_SWEEP,)
_KIND = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,63}$')


def _job(name):
    if name not in JOBS:
        raise ValueError(f'Unknown job: {name!r}')


def beat(engine, name, now, error=None):
    """Record that a round of `name` finished at `now`. `error` is the kind of error that spoilt it, or None."""
    _job(name)
    if error is not None and (not isinstance(error, str) or not _KIND.match(error)):
        raise ValueError('error must be the name of a kind of error, not a message')
    with engine.begin() as conn:
        conn.execute(text(
            'INSERT INTO job_heartbeats (name, last_run_at, last_error) VALUES (:n, :t, :e) '
            'ON CONFLICT (name) DO UPDATE SET last_run_at = EXCLUDED.last_run_at, last_error = EXCLUDED.last_error'),
            {'n': name, 't': now, 'e': error})


def status(conn, name, now, stale_minutes):
    """{'state', 'last_run_at', 'minutes_since', 'last_error'} for a job."""
    _job(name)
    row = conn.execute(text('SELECT last_run_at, last_error FROM job_heartbeats WHERE name = :n'),
                       {'n': name}).first()
    if row is None:
        return {'state': 'never', 'last_run_at': None, 'minutes_since': None, 'last_error': None}
    last, error = row
    age = max(timedelta(0), now - last)
    if age >= timedelta(minutes=stale_minutes):
        state = 'stale'
    else:
        state = 'failing' if error else 'running'
    return {'state': state, 'last_run_at': last, 'minutes_since': int(age.total_seconds() // 60), 'last_error': error}
