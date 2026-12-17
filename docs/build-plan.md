# Kigali Eats build plan

(Saved from the text pasted into the chat on 2026-12-03. Tables were flattened in the paste and have been rebuilt as markdown. Check against the original if exact wording matters.)

## Scope of version 1

Version 1 is one working order loop in one Kigali zone: a customer orders, a restaurant prepares, an independent courier delivers, and the money is split by the formulas below. It uses a Python API, Postgres, a web front end and a simulated mobile-money stub, as chosen. The screens are in the wireframes.

### In version 1
- Customer: browse restaurants, see a distance-based delivery fee, cart, checkout with tip, track the order.
- Restaurant: accept or reject, mark preparing and ready, see commission on every order.
- Courier: sign up with ID, selfie and vehicle; see pay before accepting; accept, pick up, deliver. Tier 1 only (mobile-money orders).
- Admin: a basic screen to review courier KYC and approve or suspend an account.
- Simulated mobile money, with success, failure and timeout cases, so payment logic is tested before real merchant access.

### Left out of version 1
- Real MTN or Airtel payments, cards, and cash on delivery.
- Tier 2 and Tier 3 couriers, and batching several orders.
- Native mobile apps (a mobile-friendly web app first), push notifications, other cities.
- Real road routing. Proposal: straight-line distance with a safety margin to start, and a maps service later. The team should confirm this.

The launch gates from the risk analysis still apply: this build is a prototype for testing, not a licence to take real customers. A lawyer's opinion on licensing (R3) comes before any public pilot.

## Design reference and screens added after the wireframes

The published design canvas holds 32 boards: the five wireframes, the live prototype, 25 reference screens (13 customer, 7 courier, 3 restaurant, 2 admin) and a style guide. Build the screens from these, and the colours, type and hover rules from the style guide board: black and white with dark green (#0A4D2E) on buttons and icons, Bricolage Grotesque for headings, Inter for text, errors in #9A3B1F only.

The live prototype is the behaviour reference. Its rules are the ones in this plan, plus four features that were not in the first version:
- Courier sign-up: name, vehicle (motorbike, bicycle or on foot), and documents. A motorbike needs ID, driving licence and selfie; the others need ID and selfie. The applicant's screen changes when an admin decides.
- Admin console: live totals (orders delivered, food sales, platform earnings), the KYC queue with approve and reject, and suspend or reinstate for a courier. A suspended courier gets no new offers and finishes any job already in progress.
- Menu editing: a restaurant can change a price in steps of 100 RWF (prototype minimum 500 RWF) and mark a dish sold out. A sold-out dish cannot be added, and is removed from carts that already hold it.
- Sold-out checks on the server: the quote and order calls must refuse a sold-out dish, not only the screen.

Endpoints missing from the API table below:

| Who | Endpoint | Purpose |
|---|---|---|
| Restaurant | PATCH /restaurant/menu/{item_id} | Change price or set available / sold out |
| Courier | GET /courier/kyc | Own application status, so the sign-up screen can update |
| Admin | POST /admin/couriers/{id}/reject, /reinstate | Reject an application, lift a suspension |
| Admin | GET /admin/stats | Orders delivered, food sales and platform earnings |

New tasks, to add to the phases below:
- [x] (Done: PATCH /restaurant/menu/{item_id} and GET /restaurant/menu for the owner's own dishes, app/menu.py, config/menu.json; 100 RWF step and 500 RWF floor are still for the team to confirm.) The lab already stores price_rwf and available on menu items and rejects an unavailable item when an order is created (test_unavailable_item_rejected). Add the restaurant call that changes them, make POST /quotes refuse a sold-out item too, and return HTTP 409 for it. Test both.
- [x] Courier status values: pending, approved, rejected, suspended. A suspended courier never receives an offer; an open offer is re-dispatched when the courier is suspended.
- [x] Admin stats come from delivered orders only, in integer RWF, and match the money split test vectors. (GET /admin/stats and board A02, /app/admin/operations; app/stats.py, config/operations.json. Totals count delivered and paid orders; platform earnings are the order snapshots' platform take, the same figure the reconciliation report totals. Also: orders in progress, waiting for a courier, payments to reconcile, a live orders table with alerts. Alert thresholds (5 min no courier, 10 min restaurant slow, 60 min late, 20 rows) are placeholders for the team to agree. Couriers online counts couriers who have switched themselves online. Nothing about the customer is shown.)
- [x] (Done for every screen built, by the design tests, A02 included.) Screen checks: every reference screen has hover, focus and disabled states from the style guide, and every button is at least 44 px tall.

Open for the team to confirm: the 500 RWF price floor and the 100 RWF step.

## Where the repo stands today, and what must change

The project folder is C:\KATU-LINK\KG-Eats. It is a git repository with no commits yet. It holds backend_lab/ (Python and SQLite, 16 tests, no HTTP), frontend/ (the old static preview, not connected to the lab), the requirements and risk PDFs, START_HERE.md, and design-mockups/ (the 32 boards). Commit that state first so every change after it is visible.

Gaps between the lab and this plan:

| Area | Lab today | This plan |
|---|---|---|
| Delivery fee | Flat 1,500 RWF | 500 + 300 RWF per km, quoted before checkout |
| Courier pay | Not stored | 400 + 250 RWF per km, stored on the order |
| Tip | None | Added at checkout, 100% to the courier |
| Order money columns | subtotal, delivery, commission, total | Add tip, courier_pay and platform_take; keep total = food + delivery + tip |
| Commission | commission_bps per restaurant, 1500 | Same; keep it |
| Role name | driver | courier; rename in the schema, service and tests together |
| Courier onboarding | Seeded users, no KYC | Application with documents, status pending, approved, rejected or suspended |
| Distance | None | Straight-line distance with a safety margin to start |
| Database | SQLite, BEGIN IMMEDIATE | Postgres; replace it with row locks so only one courier can claim an order |
| Tests | 16, standard-library unittest | Keep all 16 passing; add new tests with the same runner |

Keep: server-side pricing, idempotency keys, price snapshots, the role-checked order states, the single-winner courier claim, and the separate payment status. The old frontend/ is not the design; build the real screens from design-mockups/.

## Stack and repo layout

Start from the existing backend lab. Port it to Postgres and put an HTTP API in front of it instead of rewriting it. Run its 16 tests first; they had never been run. The choices below are proposals the team should confirm before the first task.

| Part | Proposal | Why |
|---|---|---|
| API | FastAPI with SQLAlchemy and Alembic migrations | Same language as the lab; automatic API docs |
| Database | Postgres | Needed for safe concurrent courier claims |
| Web front end | Server-rendered pages (Jinja2 with HTMX), mobile-first | One language, fast to build, works on weak phones |
| Money | Whole RWF as integers; percentages in basis points | Avoids rounding bugs; the lab already does this |
| Payments | A PaymentProvider interface with a simulated implementation | Real MoMo or Airtel drops in later without touching orders |
| Auth | Phone number plus one-time code, signed session tokens | Matches how people already sign in with mobile money |

```
kigali-eats/
  CLAUDE.md             rules for Claude Code
  docs/                 requirements, risk analysis, wireframes links
  app/
    main.py             FastAPI app
    models.py           tables
    pricing.py          fee, pay, commission (pure functions)
    orders.py           state machine and courier claim
    payments/           provider interface + simulated provider
    kyc.py              courier verification states
    routes/             customer, restaurant, courier, admin
    web/                templates and static files
  migrations/           Alembic
  tests/                unit, API and money-flow tests
```

## Money rules to implement exactly

Placeholder inputs from the unit-economics sheet. Keep every number in configuration, not in code, because real values depend on Vuba Vuba's fees and the pilot. Every shipped number that the team still has to decide is listed in docs/open-decisions.md.

- Delivery fee the customer pays = 500 RWF + 300 RWF per km.
- Courier pay = 400 RWF + 250 RWF per km, shown to the courier before they accept.
- Commission = 15% of the food subtotal (1,500 basis points), taken from the restaurant.
- Service fee = 0% for now.
- Tip = 100% to the courier; never counted as platform revenue.
- Rounding: store distance in metres, compute per-km amounts in integer arithmetic and round to the nearest whole RWF once, at the end. The frontend must display the server's numbers and never recalculate them (the package's frontend and backend currently round commission differently).
- Price snapshot: copy fee, pay and commission onto the order when it is placed, so later config changes never alter past orders.

Test vectors for pricing.py:

| Distance | Customer delivery fee (RWF) | Courier pay (RWF) | Platform keeps from delivery (RWF) |
|---|---|---|---|
| 0.5 km | 650 | 525 | 125 |
| 1 km | 800 | 650 | 150 |
| 1.2 km | 860 | 700 | 160 |
| 3 km | 1,400 | 1,150 | 250 |
| 5 km | 2,000 | 1,650 | 350 |

Worked order: 10,000 RWF of food at 3 km gives the customer a total of 11,400 RWF. The restaurant receives 8,500, the courier 1,150, and the platform keeps 1,500 commission plus 250 from delivery, which is 1,750 before payment fees and refunds.

Open question for the team: is there a minimum order value, and is there a maximum delivery distance? The sheet has neither.

## API contract (proposed)

Three rules apply to every endpoint: the server calculates all prices, order creation requires an Idempotency-Key header so a double tap never creates two orders, and each call checks the caller's role and the order's current state.

| Who | Endpoint | Purpose |
|---|---|---|
| Anyone | POST /auth/request-code, POST /auth/verify | Phone number sign-in with a one-time code |
| Customer | GET /restaurants?lat=&lng= | Nearby restaurants with distance and delivery fee |
| Customer | GET /restaurants/{id}/menu | Menu |
| Customer | POST /quotes | Items plus address returns food, delivery fee and total |
| Customer | POST /orders | Place an order; starts payment |
| Customer | GET /orders/{id} | Status and courier progress |
| Customer | POST /orders/{id}/cancel | Cancel while still allowed by the state machine |
| Restaurant | GET /restaurant/orders | Orders by state |
| Restaurant | POST /restaurant/orders/{id}/accept, /reject, /preparing, /ready | Move the order along |
| Courier | POST /courier/kyc | Submit ID, selfie, vehicle, payout number |
| Courier | PATCH /courier/online | Go online or offline (body `{"online": true}`) |
| Courier | GET /courier/offers | Offers with pay shown, drop-off area only |
| Courier | POST /courier/offers/{id}/accept | Atomic claim; one courier wins |
| Courier | POST /courier/orders/{id}/picked-up, /delivered | Progress |
| Admin | GET /admin/couriers?status=pending | Review queue |
| Admin | POST /admin/couriers/{id}/approve, /suspend | KYC decision |
| Payments | POST /payments/simulated/{id}/outcome | Test-only: force success, failure or timeout |

Order states stay as in the lab: placed, accepted, preparing, ready, picked up, delivered. Keep payment status as a separate field.

## Phased task list

Work in this order; each task names the check that proves it is done. One task at a time.

### Phase 0: foundation
- [x] Run the lab as it is. Done when the 16 existing tests have been run and the results written down, failures included. (See docs/test-run-0.md.)
- [~] Create the repo with CLAUDE.md and CI. (workflow written; not yet run on GitHub) Done when a push runs the tests automatically.
- [x] Move the schema to Postgres with Alembic. (migration 0001; lab service still on SQLite) Done when a fresh database builds from migrations alone.

### Phase 1: money and orders core
- [x] Build pricing.py as pure functions. (app/pricing.py, config/pricing.json) Done when every row in the test-vector table passes, with all rates read from configuration.
- [x] Port the order state machine. (app/orders.py; not yet wired into the service) Done when illegal moves (for example, ready to placed) are rejected and tested.
- [x] Courier claim on Postgres. (app/claims.py; role still named driver) Done when a test with many couriers claiming one offer at once always produces exactly one winner.
- [x] Price snapshot on every order. (migration 0002, app/placement.py) Done when changing configuration does not change an existing order.

### Phase 2: accounts and roles
- [x] Phone sign-in with one-time codes. (app/auth.py, migration 0004; no HTTP routes yet) Done when codes expire and repeated wrong codes are blocked.
- [x] Role checks on every endpoint. (app/api.py roles() guard; endpoints that exist so far) Done when a customer cannot call a courier or restaurant endpoint.
- [x] Delivery distance, quotes, nearby restaurants, menu and POST /orders. (app/delivery.py, app/quoting.py, config/delivery.json, migration 0007) Straight-line distance plus a safety margin, in whole metres, worked out by the server from the restaurant location and the customer's pin. Sold-out dishes give 409, out of range and below minimum give 422. Owners set their pickup point with PATCH /restaurants/{id}/location (app/restaurants.py). Placeholder values (30% margin, 8,000 m maximum billed distance, no minimum order) are NOT from the plan: the team must confirm them.
- [x] Courier KYC states and admin review. (app/kyc.py, migration 0005; no HTTP routes yet) Done when only an approved courier sees offers.

### Phase 3: simulated payments
- [x] PaymentProvider interface and simulated provider. (app/payments/, migration 0006) Done when success, failure and timeout each leave the order in the right state.
- [x] Idempotent order creation. (place_and_pay in app/payments/service.py, POST /orders) Done when sending the same request twice creates one order and one payment.
- [x] Daily reconciliation report. (app/reconciliation.py, GET /admin/reconciliation) Done when it lists orders paid but not delivered, and the reverse.

### Phase 4: screens
- [x] Customer screens (home, menu, checkout, tracking) matching the wireframes, showing server prices only. (app/web/, pages under /app, boards C01-C13; Jinja2 forms with a meta refresh instead of HTMX.) NOT built because the backend has nothing behind them: promo banner, cuisine and prep time, search, dish options and notes, courier name/phone/delivery code/live map, ratings and tips after delivery, saved addresses, language choice, service fee. Cart is a cookie of ids and quantities, never prices. Sign-out clears the cookie but the signed token stays valid until it expires. The area list in config/web.json uses rough placeholder coordinates.
- [x] Restaurant order board with accept, ready and the commission line. (boards R01-R03: orders board with New/Preparing/Ready columns and a 15-second refresh, menu price and sold-out edits, earnings table, pickup location; restaurants land on the board after sign-in.) NOT built because the backend has nothing behind them: accepting-orders toggle, add dish, prep-time, payouts "paid to you", push alerts. Earnings are shown as earned, not paid, and count delivered orders only.
- [x] Courier screens (sign-up, offers with pay shown, delivery steps). (boards K01-K07 under /app/courier: apply and status, offers with pay and tip but no address, accept, pickup and drop-off steps, earnings today / last 7 days / all time, profile; couriers land on offers after sign-in; GET /courier/earnings added to the API; web.json now holds utc_offset_minutes = 120 for "today".) Online/offline switch (added later): PATCH /courier/online and a pill on the offers page (app/availability.py, migration 0011, couriers.online and online_changed_at). Everyone starts offline, including couriers approved earlier; an offline courier sees no offers and cannot claim, but keeps any job already taken; only an approved courier can go online (the database refuses otherwise); suspending switches the courier off and reinstating does not switch them back on; the demo couriers are put online. Admin stats now count couriers online. NOT built because the backend has nothing behind them: tiers, vehicle "car", drop-off area on offers, bag contents, delivery code, call restaurant / call customer / report a problem, per-day chart, payout records, ratings. Earnings are bucketed by the time of the delivered event.
- [x] Admin KYC screen. (board A01, /app/admin/couriers: review queue with Pending / Approved / Suspended / Rejected tabs, oldest first; detail with sign-in phone, vehicle, payout number and document references; approve, reject and suspend (reason required) and reinstate; admins land on the queue after sign-in.) NOT built because the backend has nothing behind them: starting tier, "ask for a better photo", "ID and selfie match", car as a vehicle. Board A02 Live operations is built (see the admin stats task). Photo upload (added in the QA pass): the sign-up form and POST /courier/documents/{kind} take JPEG, PNG or WebP photos, judged by their bytes not their names; limits in config/documents.json (8 MB each, 12 files per person, placeholders to confirm); stored in the database (table uploaded_files, migration 0010); only an admin can open one (applicant page and GET /admin/couriers/{id}/documents/{kind}), served with nosniff, no-store and a locked-down Content-Security-Policy; requests over the size are refused from their Content-Length header. NOT done: photos are never deleted (a retention rule is the team's call), no virus scan, no check that the face matches the ID, and typed references from before this change still display as text. Done when each of the four screen sets can complete the full order loop. The loop works through the screens in tests: customer orders and pays, restaurant accepts to ready, an approved courier delivers.

### Phase 5: hardening and demo
- [x] Seed data and a scripted demo of one order from placement to delivery. (config/demo.json holds every demo phone, restaurant, dish, commission and the demo order; app/seed.py checks it and seeds idempotently, never overwriting what an owner changed, and takes the courier through real KYC; app/demo.py plays every role through the real service code and prints each step and where the money goes. Run: `python -m app.demo --yes` with KE_DATABASE_URL set to a migrated database. It writes real rows, so it refuses without --yes and never prints the URL. Each run makes a new order. Demo phone numbers and restaurant commissions in the file are placeholders; sign-in codes are still simulated.)
- [x] Logging and an audit trail for money and state changes. (app/audit.py, migration 0008. Every order state move, claim, release, payment event, KYC decision, and every change to a dish's price or availability or a restaurant's location writes one event row in the same transaction as the change (new table catalog_events holds the last two). The four event tables can no longer be updated, deleted or truncated: a trigger refuses. Each event also becomes one JSON log line, written only after its transaction commits, so a rolled-back change never appears. Log lines hold ids, event names and price amounts only, enforced by an allow-list: no phone, code, token, address, name, reason text or coordinates. Each request logs method, route pattern, status and time with an X-Request-ID, never the URL, query, cookies or body. app.main.create() turns the JSON log on. Tests that must rewrite history set session_replication_role = replica for their own transaction. NOT done: sign-in and lock-out attempts are not in the trail, log lines go to stderr only (shipping them anywhere is a hosting decision), and a superuser can still switch the triggers off, so production should not run the app as one.)
- [x] A QA pass against the requirements list, with defects logged. (docs/qa-report.md: every requirement checked against code and tests, plus probes with bad numbers, other people's orders, retries and simultaneous calls. 480 tests green. Found 7 defects; D1 (a huge tip crashed order placement) is fixed with max_tip_rwf in config/delivery.json, 50,000 RWF placeholder for the team to confirm; D4 (a courier could hold several jobs) is fixed with one active job per courier, migration 0009. D2 (claim and offers ignored payment status) is fixed. D3 (approving an unknown user gave 409) is fixed. D5 (sold-out dishes stayed in carts) is fixed: they are removed with a notice. D6 (/docs was open) is fixed: off unless KE_API_DOCS=1. D7 (documents were typed text) is fixed: photos are uploaded and admins can view them, see the admin KYC screen note. No defects are open.)
- [x] The app can be served. (uvicorn>=0.30 added to requirements.txt with the team's OK; `uvicorn --factory app.main:create --host 127.0.0.1` with KE_DATABASE_URL and KE_AUTH_SECRET set, after `alembic upgrade head`; backend_lab/test_serve.py starts a real server and fetches a screen, the stylesheet and the API. Run it behind a proxy on the same machine that ends https and sets X-Forwarded-Proto, or the sign-in cookie is not marked Secure. Codes are still simulated: nothing reaches a phone.)
- [x] A payment sweep that times out unpaid payments. (app/sweep.py; `python -m app.sweep` sweeps once and exits, `--every 60` keeps going; needs KE_DATABASE_URL. One transaction per payment so one bad row cannot hold up the rest; failures are logged by payment id only and make a one-off run exit 1; timeouts appear in the event log. The rule is the existing expire_stale_payments with config/payments.json's payment_timeout_seconds. Scheduled: the running server sweeps by itself in a background thread, every KE_SWEEP_EVERY seconds (default 60; 0 or off switches it off for anyone who prefers cron or Task Scheduler running `python -m app.sweep`; a typo stops the server from starting). It starts and stops with the server, the first round is immediate so a server that was down catches up, a failed round is logged by error type only and the next still runs, and several server processes sweeping at once is safe.)
- [x] The admin board warns when the payment sweep has stopped. (app/heartbeat.py, migration 0016, table job_heartbeats, config/operations.json `sweep_stale_minutes` (5, a placeholder). Every round of the sweep, whether the server's own or `python -m app.sweep` from a scheduler, records when it finished and, if it went wrong, the kind of error (never its message). `GET /admin/stats` gains a `sweep` block (state, last_run_at, minutes_since, last_error) and board A02 shows one line at the top: calm 'Payment sweep: running. Last round N minutes ago.' or, in the error colour with role=alert, 'has never run', 'last ran N minutes ago' or 'last round had errors'. Never means no round was ever recorded (including a fresh install with the sweep switched off); quiet means the last round is `sweep_stale_minutes` or more old, and wins over failing. The board refreshes every 15 seconds, so the warning appears unprompted. NOT done: a warning outside the board (no email or SMS: nobody is chosen to receive one), and a heartbeat for the retention purge, which shares the sweep's rounds.)
- [x] Signing out ends the session. (app/auth.py, migration 0012, table revoked_tokens; POST /auth/sign-out for the API and the Sign out button on /app. Every session token now carries its own id; sign-out records that id and authenticate refuses it from then on, so a copied cookie or token dies too. Only that one session ends: the same person's other devices stay signed in. Signing out always succeeds, even with an expired or junk token. Rows are tidied away once the token would have expired anyway. Tokens issued before this change have no id and are refused, so everyone signs in again once. NOT done: ending a person's sessions when an admin suspends them (suspension already blocks courier offers).)
- [x] Sign-in attempts in the audit trail. (app/audit.py record_auth_event, migration 0013, table auth_events, append-only like the other event tables. Recorded: code requested, code request refused (number locked, or too many codes), wrong code, the wrong code that locks the number, a sign-in refused while locked, a code that was expired or already used, signed in, signed out. Not recorded: nonsense input and numbers nobody asked a code for. A refusal is written in its own transaction so it survives the rollback of the refused request, and the same refusal straight after itself is written once, so hammering a locked number cannot fill the table. The phone number is kept in the table and never in the log lines, which carry only the event name and the user id. NOT done: the caller's IP address (not recorded; needs a decision about personal data).)
- [x] Admin sign-in trail. (app/auth_trail.py; `GET /admin/auth-events` and the Sign-in trail tab at `/app/admin/sign-ins`, admin only because it shows phone numbers. Newest first, filter by phone number (any accepted spelling) and by event, 50 rows a page on the screen (API `limit` 1 to 500, default 100) with an Older link / `next_before_id` cursor that keeps the filters. Bad phone, event, limit or cursor gives a clear 400/422 message. Nothing is changed or deleted from here. NOT done: export.)
- [x] Sign out everywhere. (app/auth.py `sign_out_everywhere`, migration 0014: users.session_generation. Every session token carries the generation its owner had when it was issued; signing out everywhere adds one, so every earlier token of that person stops working on every device, the current one included, and no list of sessions is kept. Signing in again works at once. API `POST /auth/sign-out-everywhere` (every role); a Sign out everywhere button on the Account and courier Profile screens and in the restaurant and admin headers (`POST /app/sign-out-everywhere`, same-origin only). Each use is written to the sign-in trail as 'signed_out_everywhere'. Tokens issued before this change have no generation and are refused: everyone signs in again once. NOT done: ending a person's sessions when an admin suspends them (a suspended courier may still finish a job already picked up and can sign in again, so it would only remove a stolen session; left for the team to decide).)
- [x] The address of each sign-in attempt. (app/client_ip.py, migration 0017: auth_events.ip, type inet, empty when unknown. Taken from the direct connection; behind reverse proxies set `KE_FORWARDED_HOPS` and the address is read from X-Forwarded-For counted from the right, so a forged first entry changes nothing; with 0 the header is ignored. An address that cannot be read is stored as nothing and never stops a sign-in. Recorded for every sign-in event (requests, wrong codes, sign-ins, sign-outs), shown in the API (`ip`) and in a 'From' column on the Sign-in trail screen, admins only, never written to the log, and removed with its row by the retention purge. Server-side calls outside a request (the sweep, scripts) record nothing. The trail can be filtered by exact address (`?ip=` on the API, a 'Network address' box on the screen; any spelling of an IPv6 address matches; a range or a bad value is refused; migration 0018 adds an index on it). NOT done: filtering by range, and recording the address of other events (orders, KYC decisions).)
- [x] Virus scanning of courier photos. (app/scanner.py speaks ClamAV's INSTREAM protocol over TCP with the standard library only, so no new dependency; `KE_CLAMD=host:port`, `KE_CLAMD_TIMEOUT` 1 to 120 s, default 10. Every photo that passes the size, type and file-limit checks is scanned before it is stored. Infected: refused, HTTP 422 'did not pass our security check'. Scanner down, slow or answering anything but a clear OK: refused, HTTP 503 'could not check, try again in a few minutes' (fail closed, as agreed). Neither message names the virus or the scanner; the log holds the event name and the person only. Unset KE_CLAMD means no scanning, with a warning in the log at start-up. Works on both the API and the browser apply form. Tested against a fake clamd, NOT against a real ClamAV: run one real check with the EICAR test file before relying on it. The admin board (A02) shows the scanner's state on every load by sending clamd a PING (2 s at most): calm 'Photo virus scan: on', an error-colour warning 'cannot be reached, so courier photo uploads are being refused' when it is down, and a plain 'off' note when KE_CLAMD is unset; `GET /admin/stats` gains `scanner: {state: ok|down|off}`. The host and port are never shown. NOT done: re-scanning photos already stored, an alert OUTSIDE the board (nobody is chosen to receive one), and face matching.)
- [x] Retention for the sign-in trail. (app/retention.py, config/retention.json, migration 0015. Sign-in records older than `auth_events_days` (180: a PLACEHOLDER for the team to agree, 1 to 3650) are removed, in batches of 5,000, one transaction each; a record exactly at the edge is kept. The table stays append-only for everything else: its trigger lets a DELETE through only in a transaction that sets `ke.purge_auth_events` to `on` (it ends with the transaction), updates and truncates are always refused, and no other event table is affected. Each batch leaves one log line with the cut-off and the count, never a phone number. It runs by itself in the server's background sweep (first round, then once an hour) and on every `python -m app.sweep` run, so it works with the scheduler setup too; if `KE_SWEEP_EVERY` is 0 and no scheduler runs the command, nothing is removed. The Sign-in trail screen tells the admin how many days records are kept. NOT done: anyone with direct database access can still set the flag, so this stops mistakes, not a malicious database user; and the other event tables (orders, payments, couriers, catalog) have no retention, which is right for money records but is a separate decision.)
- [x] Retention for courier photos. (app/retention.py `purge_courier_photos`, config/retention.json keys `rejected_photos_days` (30) and `unused_photos_days` (7), both PLACEHOLDERS for the team to agree. Two rules: the ID, licence and selfie of a rejected applicant are deleted that many days after the rejection (the application, the decision and its reason stay; only the photos and the references to them go; a fresh upload made for a new application stays; someone who applies again at that moment is not caught because their row is locked and re-checked); and an upload no application points to is deleted that many days after it was made (left over from a replaced application, or never sent in; this also frees the per-person file limit). Photos of pending, approved and suspended couriers are never touched. Runs with the sign-in purge: the server's background sweep (first round, then hourly) and every `python -m app.sweep`. One log line per applicant (`application_photos_purged`, courier id and count) and one for the unused batch, never a name, phone or file. NOT done: no durable database record that a photo was removed (only the log line); names and payout numbers of rejected applicants stay; how long to keep an approved courier's photos after they stop working; virus scanning and face matching (a service and a legal choice, not a setting); an upload attached in the same instant its purge window ends can leave a reference with no photo, which the admin screen shows as none.)
- [x] A way to run the app in demo mode. (app/demo_mode.py, wired in app/main.py. `KE_SIMULATED_PAYMENTS=1` adds the "Demo: approve the payment" button and the admin outcome route; nothing is paid. Off by default. Anything other than 1/on/true/yes or 0/off/false/no (or unset) stops the server from starting, and switching it on logs a warning. Never switch it on for real customers: any customer could then mark their own order paid.)
- [x] Hover, press and motion polish. (app/web/static/style.css, rules in StyleGuide.dc.html kept: lift and brightness on hover, scale on press, 3 px green focus ring, 0.45 opacity disabled. Added: hover only where a pointer can hover, so a tap on a phone no longer leaves a control stuck in its hover look; disabled buttons ignore hover and press; the destructive button keeps its #9A3B1F border on hover; links underline, table rows tint and link cards lift on hover; movement (lift, press) is off for people who ask for reduced motion while colour and shadow stay; only cheap properties are animated. The stylesheet now sends `Cache-Control: no-cache` so an update shows at once instead of after the browser's guess.)
- [x] Pressed-button feedback. (A 12-line inline script in app/web/templates/base.html and `button[aria-busy]` in style.css. When a form is submitted, the button that was pressed shows "…", dims a little and ignores a second tap until the next page arrives. It disables the button a moment after the submit event so a button's own name and value (cart +/-, delivery area) are still sent; a form that something else stops is left alone; the back button resets it. No animation, so reduced motion needs no exception. The server's idempotency keys still guard against double orders; this is the visible half.)
- [x] A welcome screen as the front door. (`GET /app/welcome`, app/web/templates/welcome.html, `.welcome` and `.btn-pill` in style.css. The bare `/` now opens it; "Get Started" leads to the unchanged sign-in page, which is still where every signed-out redirect goes. Anyone with a live session skips it and lands on their own home; a dead or junk cookie is just a visitor. Layout taken from the reference picture (big headline, one drawing, three facts, a tall pill button) but kept in the style-guide palette: dark green on white, one inline drawing in palette colours, no images, no scripts. Fits a 375 x 812 phone without scrolling. The orange-red palette of the reference was not adopted: that would replace the style guide and needs the team's agreement.)
- [x] Home and menu cards restyled (boards C03 and C05, with the rounded, picture-first feel of the reference picture, kept in the style-guide palette). Home: each restaurant is a card with a full-width tint tile showing its first letter, the name, and two pills (distance, delivery fee). Restaurant page: a 140 px hero with a white Back pill and the initial, then one card per dish with a 64 px tile, name, price, a round 44 px add button, and a greyed look with "Sold out" when unavailable. There are no food photos yet, so the tiles are decorative (aria-hidden); a photo can replace a tile later without changing the layout. Not built, because the backend has nothing behind it: search, category chips, promo banner, cuisine and prep time.)
- [x] Cart and checkout restyled in the same rounded, green-on-white feel. Cart: each line is a card with the dish tile, name, unit and line price, a pill-shaped stepper with round 44 px minus and plus buttons, a Remove link, and a 56 px pill "Go to checkout". The quantity is read out as "Quantity 2" for screen readers. Checkout: four sections in the order a customer meets them (delivery address card, order summary, tip, payment) ending in a 56 px pill "Place order · total". Payment shows mobile money as the chosen method (green border and check) and card as a greyed "coming later" row, not as a radio, because only mobile money works today. Prices, fees, tip and totals still come only from the server.
- [x] Bottom navigation with icons above the labels, for the customer bar (Home, Orders, Account) and the courier bar (Offers, Earnings, Profile). Each icon is a 24 px inline line drawing (one template macro in `base.html`, no image files) that takes the link's colour, so the current tab turns green and the others stay grey. Icons are decorative (`aria-hidden`); the text label is still the accessible name. The bar keeps its 56 px height and the green top marker on the current tab. The restaurant and admin screens keep their text tabs along the top, as on their boards.
- [x] Orders list and order tracking restyled to match. Orders: an active order is a card with the restaurant tile, item count and total, a green "live" status badge and a 56 px pill "Track order"; past orders are cards with the tile and a plain status line. Tracking: a status card up top ("Order status" and the current stage, or Cancelled with the refund note), then a timeline whose finished steps show a tick and are joined by a green line, with the rest in grey, then the price card and pill buttons (Cancel order stays in the error colour, Back to orders is outlined). The step names, states and the 10-second refresh are unchanged, and every figure still comes from the server.
- [x] Courier screens restyled (boards K01 to K08) in the same rounded, green-on-white feel. Offers: a status card with a green or grey dot beside the Online/Offline switch, then one card per offer with the restaurant tile, a grey "You earn" block with the pay in green (shown before accepting, as the rules require) and a 56 px pill Accept; the current delivery shows a Collect or Deliver badge. Delivery: "Step 1 of 2" (collect, no address yet) and "Step 2 of 2" (deliver, address shown) with the earn block and pill buttons. Earnings: a large Today figure, Last 7 days and All time side by side, and a tile per delivery. Profile: a round initial, the name and vehicle, the detail cards and two pill sign-out buttons. No figures changed: pay, tip and earnings still come from the server, and the address still appears only after pickup.
- [x] Account page and courier apply form restyled. Account: a round header with a person icon, the phone card, a green-outlined invitation card (bag icon, "Deliver with Kigali Eats") and two pill sign-out buttons. Apply form: split into two cards, "About you" (name, vehicle, payout number) and "Photos" (ID, selfie, licence), ending in a 56 px pill "Send application"; the pending, approved, rejected and suspended messages are status cards headed "Application status", and "See orders" is a pill. Field names, the three-photo rule, the licence-for-motorbikes rule and every message are unchanged.
- [x] Home rebuilt from the food-delivery UI kit (middle screen): top bar, greeting, orange location pin, rounded search (`?q=`), sort pills All / Nearest / Lowest fee (`?s=`), big photo cards. Kit palette added to the design-rule palette (#F4511E, #171717, #999999, #FAFAFA, #080808); the rest of the app keeps green until the other four kit screens are done and the team decides. Photos are in `app/web/static/food/` (credits in `CREDITS.txt`) and are decorative stand-ins, not pictures of the restaurant. Not shown because the backend has nothing behind them: discount badge, prep time, categories, a name for the greeting.
- [x] Food Details (UI kit, left screen) at `/app/restaurants/{id}/dishes/{id}`: full-screen photo, translucent panel, quantity (links, `?qty=`), prep time, real rating, description, ingredients, total, Add to cart (`/app/cart/add` now takes `quantity`, 1 to 20). Migration 0020 adds `menu_items.ingredients` and `order_reviews` (one 1-5 star review per delivered order, by that order's customer; the restaurant's `rating_tenths` from 0019 is the average, so no rating is ever made up). Owners write the description, ingredients and the restaurant's prep time on the Menu tab. Customers rate a delivered order on its tracking page. Ratings are per restaurant, not per dish. Photos match a dish only by words in its name; otherwise a decorative stand-in. Migration 0019 was found uncommitted and unwritten by this work; it is used but not changed, and its other columns (cuisine, favourites, saved addresses, order notes) have no code yet.
- [x] Shopping Cart (UI kit, upper-middle screen) at `/app/cart`: a kit top bar (round back arrow, centred "Cart"), one row per dish with a 64 px round photo (decorative, matched by name like the dish page), the dish and restaurant name, the unit price, an orange line price, the quantity pill and Remove, then a dark `#080808` summary panel with the restaurant's preparation time, a disabled promo-code field ("Promo codes are coming soon": there are no promo codes yet), "Delivery fee: Shown at checkout", the server-priced food subtotal and a white 56 px "Go to checkout" pill. It is not labelled PLACE ORDER, because an order is only placed on the checkout page. The kit's "delivery time" is shown as preparation time, the only time the app knows. Nothing is priced in the browser.
- [x] Checkout (UI kit, upper-right screen) at `/app/checkout`: kit top bar, a "Delivery address" card with a drawn map preview (an orange marker on a street pattern; it is a decoration, hidden from screen readers, not a real map) and a pencil icon that opens the location picker; the tip chips; "Payment method" as side-by-side cards (the black one, mobile money, is the only real choice and carries the check; the orange one, card, is faded and marked "Coming later"), a disabled "Add new card" row; "Order information" with the server quote (food, delivery, tip, total); and a black 56 px "Place order · total" pill. The kit's discount row is left out because the app has no discounts. Landmark, mobile money number, Idempotency-Key and every price are unchanged.
- [x] Dish discovery (UI kit, lower-right screen) at `/app/discover`, linked from Home ("Browse dishes instead"): the kit top bar, "Find Your Best Food Here", a search box (by dish name, `q`), category pills ("All Food" plus the categories that available dishes really have, `c`; an unknown category shows everything) and a two-column grid of dishes, each a 104 px round photo on a white tile with the dish name, restaurant and menu price. Only available dishes of restaurants in delivery range are listed. "Popular Food" is real: the dishes with most units in paid, not cancelled orders; it is hidden until something has been ordered and while searching or filtering. Categories use `menu_items.category` from migration 0019 (default "African Food"); owners set it per dish on the Menu tab (1 to 30 characters). The kit's Fast Food / Snacks / Chicken pills therefore appear only once owners use those names. Photos are matched by dish name or a decorative stand-in, so two dishes can share a picture. Not built: favourites, cuisine filters, a separate sort.
- [x] One palette across the whole web app: the food-delivery UI kit's. Orange #F4511E is the accent everywhere (icons, location pins, prices, the current tab's bar, the focus ring, finished steps, the invitation card's outline); #171717 is the colour of buttons, chips, the live badge and links; greys and white are unchanged; errors stay #9A3B1F. The old dark green #0A4D2E is gone from the stylesheet and the welcome drawing, and a test fails if it comes back. Orange on white is only about 3.6:1, so it is never the colour of small text: links, the current tab's label and the back pill are ink, and only icons and large bold figures (earnings, prices, initials) are orange. Links are now underlined so they still read as links without colour. This overrides the dark-green line in CLAUDE.md and StyleGuide.dc.html, which the team still has to update.

## Tests and definition of done

Money and state changes get the strictest testing.
- Unit tests: every pricing vector, rounding edge cases, and every allowed and forbidden order-state move.
- API tests: role checks, idempotency, and one full order loop through the HTTP API.
- Concurrency test: many couriers claiming one offer; exactly one wins.
- Payment tests: success, failure, timeout and a duplicate callback, with the order and payment status checked after each.
- Reconciliation test: food subtotal, delivery fee, tip, commission and payouts always add up to what the customer paid.

A task is done when its check passes, the whole test suite is green, no price is calculated in the front end, and the change is described in the pull request in two or three lines.

Sources: the requirements draft, the risk analysis, the unit-economics sheet and the wireframes, plus the existing Kigali_Eats_Developer_Package folder.
- Kit fidelity pass: the five kit screens were compared with the reference image and corrected (see docs/qa-report.md). The page background is #FAFAFA with white cards, as in the kit.
- config/demo.json: each dish carries a description and ingredients; seed.py validates them with the dish_details rules.
- Migration 0021: row security on every public table, for Supabase. See docs/supabase.md.
- app/sms.py: Africa's Talking sender (standard library, no new dependency); unset means the simulated sender. See docs/supabase.md.
- /app/privacy: draft privacy notice; open points in docs/open-decisions.md section 5.
- Fonts: Bricolage Grotesque and Inter are served from app/web/static/fonts (see fonts/README.txt for source and licence).
- .woff2 files get Cache-Control public, max-age 30 days; a replaced font needs a new file name (fonts/README.txt).
- app/sms.py logs a safe failure reason; run_demo.py can use the real SMS sender (sandbox testing).
- run_supabase.py: run the app locally on the Supabase database (see docs/supabase.md section 5).
- [x] Customer More menu (replaces Account): Cart and More in the bottom bar; Personal info, Wallet (ledger, simulated top-up, PIN, pay from wallet; shipped off as "coming soon" with `config/wallet.json` `enabled: false`, so checkout offers mobile money only), Default delivery address with an OpenStreetMap map, Rating & review, Language (en and fr; the French is a draft, Kinyarwanda was removed), WhatsApp number, About us, Log out. Migration 0022; code in app/web/more.py, app/wallet.py, app/addresses.py, app/profile.py, app/i18n.py. Open points for the team are in docs/open-decisions.md section 7. The privacy notice and About us read the company name, contact email and support WhatsApp number from `config/web.json`.
- [x] One site per audience: customer, restaurant, courier and admin (`app/surfaces.py`, `run_sites.py`). A server started with `KE_SURFACE` (or `run_supabase.py --surface`) serves only that audience's pages and API routes, keeps its sign-in in its own cookie (`ke_session_<site>`, so the four can run side by side on one host) and signs in only its own accounts; with no setting the app serves everything as before. The restaurant and admin sites never make accounts or text a stranger. Which site serves which path is decided in one place, and tests fail if a route is on no site or on a site that cannot sign in its role. `run_sites.py` starts all four (admin first, the payment sweep only there). Steps and open points: docs/supabase.md section 5 and docs/open-decisions.md section 8.
