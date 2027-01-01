"""Builds the app from the environment.

KE_DATABASE_URL   e.g. postgresql+psycopg://user:password@host/dbname
KE_AUTH_SECRET    random secret, at least 32 bytes (see app/auth.py)
KE_API_DOCS       set to 1 to serve /docs, /redoc and /openapi.json (off otherwise; leave off in production)
KE_FORWARDED_HOPS how many reverse proxies sit in front of the app (default 0 = none). The sign-in trail then
                  records the address from X-Forwarded-For counted from the right; with 0 the header is ignored.
                  Set it to match the real setup, or the trail records the proxy's address. See app/client_ip.py.
KE_CLAMD          host:port of a ClamAV daemon (clamd) that scans every courier photo before it is stored, for
                  example clamav:3310. Unset means NO scanning (the server logs a warning). If it is set and clamd
                  is down, photo uploads are refused. KE_CLAMD_TIMEOUT: seconds to wait for it (default 10).
                  Keep clamd's port on a private network: the protocol has no login. See app/scanner.py.
KE_SIMULATED_PAYMENTS  set to 1 to run in DEMO MODE: the pay page gets a "Demo: approve the payment" button and
                  nobody pays any money. For trying the app out only; never switch it on for real customers. Off by
                  default; the server logs a warning when it is on. See app/demo_mode.py.
KE_SMS_PROVIDER   africastalking, to send sign-in codes by SMS through Africa's Talking (then KE_AT_USERNAME and
                  KE_AT_API_KEY are required; KE_AT_SENDER_ID, KE_AT_SANDBOX and KE_AT_TIMEOUT are optional). Unset
                  means SIMULATED SMS: codes are NOT delivered, so nobody can sign in. See app/sms.py.
KE_SURFACE        which site this server is: customer, restaurant, courier or admin. It serves only that audience's
                  pages and routes, keeps its own sign-in cookie and signs in only its own accounts. Unset (or all)
                  serves everything. Run one server per site, all on the same database. See app/surfaces.py.
KE_COURIER_SITE_URL the courier site's address, such as https://couriers.example. The customer site's More menu
                  links to it for people who want to deliver; without it that card is left out.
KE_RESTAURANT_SITE_URL the restaurant site's address, such as https://restaurants.example. The customer site's
                  "Add your restaurant" link opens it; without it that link is left out.
KE_ROUTING_URL    an OSRM server for road distances, such as http://osrm:5000 (KE_ROUTING_TIMEOUT: seconds to wait,
                  default 2). Unset means delivery fees and courier pay use the straight line plus delivery.json
                  safety_margin_bps. When it is set but does not answer, each quote falls back to that. See
                  app/routing.py.
KE_REVIEW_PHONES, KE_REVIEW_CODE  sign-in for app store reviewers: up to 2 numbers that get this fixed 6-digit code
                  and no SMS (customer and courier accounts only). Both or neither; unset: off.
KE_FIREBASE_KEY_FILE  path of the Firebase service account key, for notifications to our phone apps (app/fcm.py).
                  A secret: keep it outside the repository. Unset: the apps get no notifications.
KE_VAPID_PUBLIC_KEY, KE_VAPID_PRIVATE_KEY, KE_VAPID_SUBJECT  phone notifications by web push (app/push.py). Make a
                  key pair with python -m app.push; the subject is mailto:you@example or an https address. All three or
                  none: unset means no phone notifications (the in-app inbox still works).
KE_SWEEP_EVERY    seconds between the server's own payment sweeps (default 60; 0 or off to switch it off, for
                  example when `python -m app.sweep` runs from a scheduler instead). See app/sweep.py.

Serve with an ASGI server using this as the factory, for example:
    uvicorn --factory app.main:create
uvicorn is in requirements.txt. Run it on 127.0.0.1 behind a proxy on the same machine that ends https and sets
X-Forwarded-Proto (uvicorn trusts forwarded headers from 127.0.0.1 only, by default). Without that the sign-in
cookie is not marked Secure, because the app sees plain http. Behind a proxy also set KE_FORWARDED_HOPS, so the
per-address limits use the address the proxy saw. run_demo.py, run_supabase.py and run_sites.py have no proxy and
turn the forwarded headers off, so a visitor cannot choose their own address with an X-Forwarded-For header.
"""
import os

from sqlalchemy import create_engine

from app.api import create_app
from app.audit import configure_logging
from app.auth import AuthService, SimulatedCodeSender, load_auth_config, load_review_access, secret_from_env
import logging

from app import client_ip, demo_mode, fcm, mail, mail_jobs, push, routing, scanner, sms, surfaces, sweep


def create():
    configure_logging()  # JSON lines on stderr: events, requests, never personal data
    url = os.environ.get('KE_DATABASE_URL')
    if not url:
        raise RuntimeError('Set KE_DATABASE_URL, e.g. postgresql+psycopg://user:pass@host/db')
    try:
        sender = sms.from_env(os.environ)
        every = sweep.interval_from_env(os.environ)
        hops = client_ip.hops_from_env(os.environ)
        virus_scanner = scanner.from_env(os.environ)
        demo = demo_mode.enabled_from_env(os.environ)
        surface = surfaces.from_env(os.environ)
        road_router = routing.from_env(os.environ)
        mailer = mail.from_env(os.environ)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None
    review = load_review_access(os.environ)  # half set or easy to guess stops the server here
    if review is not None:
        logging.getLogger('kigali_eats').warning('Store reviewer sign-in is ON for %s number(s) with a fixed code. Switch it off after review.',
                    len(review.phones))
    auth = AuthService(load_auth_config(), secret_from_env(), sender or SimulatedCodeSender(), review=review)
    engine = create_engine(url, pool_pre_ping=True)
    if sender is None:
        logging.getLogger('kigali_eats').warning(
            'SIMULATED SMS: sign-in codes are NOT delivered to phones, so nobody can sign in. '
            'Set KE_SMS_PROVIDER (see app/sms.py) to send them.')
    if virus_scanner is None:
        logging.getLogger('kigali_eats').warning('courier photo virus scanning is OFF: set KE_CLAMD to turn it on')
    if road_router is None:
        logging.getLogger('kigali_eats').warning('road routing is OFF: distances are the straight line plus a margin. '
                                                 'Set KE_ROUTING_URL to turn it on')
    push_cfg = push.load_push_config(os.environ)  # a half-set or mismatched key pair stops the server here
    if push_cfg is None:
        logging.getLogger('kigali_eats').warning('phone notifications are OFF: set KE_VAPID_* to turn them on')
    if demo:
        logging.getLogger('kigali_eats').warning(
            'SIMULATED PAYMENTS are ON (KE_SIMULATED_PAYMENTS): customers can mark their own orders paid and no real '
            'money moves. Never run this for real customers.')
    app = create_app(engine, auth, docs_enabled=os.environ.get('KE_API_DOCS') == '1', forwarded_hops=hops,
                     scanner=virus_scanner, simulated_payments=demo, surface=surface,
                     courier_site_url=os.environ.get('KE_COURIER_SITE_URL') or None,
                     restaurant_site_url=os.environ.get('KE_RESTAURANT_SITE_URL') or None,
                     road_router=road_router, push_cfg=push_cfg)
    app.state.sweep = sweep.attach(app, engine, every, retention_cfg=app.state.retention) if every else None  # unpaid payments time out by themselves
    if mailer is not None:
        app.state.mail = mailer
        if every:  # like the sweep, in one process only (KE_SWEEP_EVERY=0 on the others)
            mail_jobs.attach(app, engine, mailer, mail.alert_address(os.environ))
    firebase = fcm.load_config(os.environ)  # a key file that cannot be read stops the server here
    if push_cfg is not None or firebase is not None:
        # new notes go to the browsers that switched notifications on, and to the phones signed in to our apps
        push.attach(app, engine, push_cfg, send_device=fcm.sender(firebase) if firebase else None)
    return app
