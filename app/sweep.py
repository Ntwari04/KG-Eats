"""The payment sweep: time out payments that stayed pending past config/payments.json's timeout.

    python -m app.sweep                 one sweep, then exit (for cron, Task Scheduler or any timer)
    python -m app.sweep --every 60      keep sweeping, pausing 60 seconds between rounds

Each run also removes sign-in records and courier photos past their retention windows (app/retention.py).
The running server also sweeps by itself, in a background thread, every KE_SWEEP_EVERY seconds (default 60; 0 or
off turns it off for anyone who prefers to run the command above from a scheduler). It starts and stops with the
server. Several server processes each sweeping is safe, for the reason below.

Needs KE_DATABASE_URL. Each payment is timed out in its own transaction, so one bad row cannot hold up the
rest. A payment that could not be swept is logged by id (never by phone number) and left for the next round.
Running two sweeps at once is safe: each payment is locked, and one already timed out is not touched again.
A success that arrives after the timeout still counts as money received (see app/payments/service.py).

Exit status: 0 when every stale payment was handled, 1 when any could not be, 2 when the database is not set.
If nothing sweeps (the server's own sweep is off and no scheduler runs the command), an unpaid order's payment
stays pending and the reconciliation report and the admin board list it as stuck.
"""
import argparse
import logging
import re
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from app import heartbeat, retention, wallet
from app.payments.service import apply_outcome, load_payments_config, stale_payment_ids

log = logging.getLogger('kigali_eats')


def sweep_once(engine, now, cfg):
    """Time out every stale pending payment. Returns {'timed_out': [ids], 'errors': n}."""
    with engine.connect() as conn:
        ids = stale_payment_ids(conn, now, cfg)
    timed_out, errors = [], 0
    for payment_id in ids:
        try:
            with engine.begin() as conn:
                if apply_outcome(conn, payment_id, 'timed_out', now)['applied']:
                    timed_out.append(payment_id)
        except Exception as exc:  # one payment must not stop the rest
            errors += 1
            log.warning('payment sweep: could not time out payment %s (%s)', payment_id, type(exc).__name__)
    with engine.connect() as conn:  # wallet top-ups wait for the same mobile money, so they time out the same way
        top_ups = wallet.stale_top_up_ids(conn, now, cfg.payment_timeout_seconds)
    for top_up_id in top_ups:
        try:
            with engine.begin() as conn:
                wallet.apply_top_up_outcome(conn, top_up_id, 'timed_out', now)
        except Exception as exc:
            errors += 1
            log.warning('payment sweep: could not time out top-up %s (%s)', top_up_id, type(exc).__name__)
    return {'timed_out': timed_out, 'errors': errors}


DEFAULT_EVERY_SECONDS = 60
LONGEST_WAIT_SECONDS = 24 * 60 * 60
ENV_EVERY = 'KE_SWEEP_EVERY'


def interval_from_env(env):
    """Seconds between the server's own sweeps from KE_SWEEP_EVERY, or None when it is switched off (0 or off).

    Unset or blank means every 60 seconds. Anything that is not a whole number of seconds from 1 to a day is
    refused by name, so a typo stops the server from starting instead of quietly switching the sweep off."""
    raw = (env.get(ENV_EVERY) or '').strip()
    if raw == '':
        return DEFAULT_EVERY_SECONDS
    if raw.lower() in ('0', 'off'):
        return None
    if not re.fullmatch(r'[0-9]+', raw) or not 1 <= int(raw) <= LONGEST_WAIT_SECONDS:
        raise ValueError(f'{ENV_EVERY} must be a whole number of seconds from 1 to {LONGEST_WAIT_SECONDS}, '
                         f'or 0 or off, got {raw!r}')
    return int(raw)


class BackgroundSweep:
    """Sweeps in a thread of its own every `every` seconds until stopped. A round that fails is logged by the
    kind of error only (never its text) and the next round still happens. The first round is immediate, so a
    server that was down catches up at once."""

    def __init__(self, engine, cfg, every, clock=None, retention_cfg=None, purge_every=3600):
        if not every > 0:
            raise ValueError('every must be above zero')
        self.engine, self.cfg, self.every = engine, cfg, every
        self.retention_cfg, self.purge_every, self._last_purge = retention_cfg, purge_every, None
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.rounds = 0
        self._halt = threading.Event()
        self._thread = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.running:
            return
        self._halt.clear()
        self._thread = threading.Thread(target=self._loop, name='payment-sweep', daemon=True)
        self._thread.start()

    def stop(self, timeout=15):
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _purge_if_due(self):
        """Remove old sign-in records, at most once every purge_every seconds (the first round counts)."""
        if self.retention_cfg is None:
            return
        due = self._last_purge is None or time.monotonic() - self._last_purge >= self.purge_every
        if not due:
            return
        self._last_purge = time.monotonic()
        try:
            retention.run_all(self.engine, self.clock(), self.retention_cfg)
        except Exception as exc:  # the payment sweep must carry on
            log.error('retention purge failed: %s', type(exc).__name__)

    def _loop(self):
        while not self._halt.is_set():
            error = None
            try:
                result = sweep_once(self.engine, self.clock(), self.cfg)
                error = 'PaymentErrors' if result['errors'] else None
            except Exception as exc:  # e.g. the database is briefly away
                log.error('payment sweep failed: %s', type(exc).__name__)
                error = type(exc).__name__
            _record_round(self.engine, self.clock(), error)
            self._purge_if_due()
            self.rounds += 1
            self._halt.wait(self.every)


def attach(app, engine, every, cfg=None, clock=None, retention_cfg=None):
    """Make `app` run a BackgroundSweep for as long as the server is up. Also kept as app.state.sweep."""
    # the app's payment timeout follows the Settings page (app/settings.py) when the app has one
    store = getattr(app.state, 'settings', None)
    cfg = cfg or (store.live('payments') if store is not None and 'payments' in store.bases else None)
    runner = BackgroundSweep(engine, cfg or load_payments_config(), every, clock, retention_cfg)
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        runner.start()
        try:
            async with inner(application) as state:
                yield state
        finally:
            runner.stop()

    app.router.lifespan_context = lifespan
    app.state.sweep = runner
    return runner


def _record_round(engine, now, error):
    """Leave the heartbeat for a round. If even that fails (the database is away) it is logged, never raised."""
    try:
        heartbeat.beat(engine, heartbeat.PAYMENT_SWEEP, now, error)
    except Exception as exc:
        log.error('sweep heartbeat failed: %s', type(exc).__name__)


def _positive_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'{value!r} is not a whole number of seconds') from None
    if number < 1:
        raise argparse.ArgumentTypeError('must be at least 1 second')
    return number


def main(argv=None, env=None, out=None, clock=None, sleep=time.sleep, max_runs=None):
    import os
    out = out or sys.stdout
    env = os.environ if env is None else env
    clock = clock or (lambda: datetime.now(timezone.utc))
    parser = argparse.ArgumentParser(prog='python -m app.sweep', description=__doc__.split('\n')[0])
    parser.add_argument('--every', type=_positive_int, metavar='SECONDS',
                        help='keep sweeping, pausing this long between rounds (default: sweep once and exit)')
    args = parser.parse_args(argv)
    url = env.get('KE_DATABASE_URL')
    if not url:
        print('Set KE_DATABASE_URL, e.g. postgresql+psycopg://user:pass@host/db', file=out)
        return 2
    from sqlalchemy import create_engine
    from app import audit
    audit.configure_logging()  # JSON lines on stderr, like the server
    engine = create_engine(url, pool_pre_ping=True)
    audit.install(engine)  # the payment events are logged as they commit
    cfg = load_payments_config()
    retention_cfg = retention.load_retention_config()
    failed, rounds = False, 0
    try:
        while True:
            rounds += 1
            error = None
            try:
                result = sweep_once(engine, clock(), cfg)
                failed = result['errors'] > 0
                error = 'PaymentErrors' if failed else None
                print(f'{clock().isoformat(timespec="seconds")} payment sweep: {len(result["timed_out"])} payments '
                      f'timed out, {result["errors"]} errors', file=out, flush=True)
                try:
                    done = retention.run_all(engine, clock(), retention_cfg)
                    print(f'{clock().isoformat(timespec="seconds")} {done["auth_events"]} sign-in records past '
                          f'retention removed', file=out, flush=True)
                    print(f'{clock().isoformat(timespec="seconds")} {done["rejected_photos"]} photos of rejected '
                          f'applicants and {done["unused_photos"]} unused photos removed', file=out, flush=True)
                except Exception as exc:
                    failed = True
                    log.error('retention purge failed: %s', type(exc).__name__)
                    print(f'retention failed: {type(exc).__name__}', file=out, flush=True)
            except Exception as exc:  # e.g. the database is briefly away
                failed = True
                error = type(exc).__name__
                log.error('payment sweep failed: %s', type(exc).__name__)
                print(f'payment sweep failed: {type(exc).__name__}', file=out, flush=True)
            _record_round(engine, clock(), error)
            if not args.every or (max_runs is not None and rounds >= max_runs):
                break
            sleep(args.every)
    finally:
        engine.dispose()
    return 1 if failed and not args.every else 0


if __name__ == '__main__':
    sys.exit(main())
