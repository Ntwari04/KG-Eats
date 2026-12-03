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
- [ ] The lab already stores price_rwf and available on menu items and rejects an unavailable item when an order is created (test_unavailable_item_rejected). Add the restaurant call that changes them, make POST /quotes refuse a sold-out item too, and return HTTP 409 for it. Test both.
- [ ] Courier status values: pending, approved, rejected, suspended. A suspended courier never receives an offer; an open offer is re-dispatched when the courier is suspended.
- [ ] Admin stats come from delivered orders only, in integer RWF, and match the money split test vectors.
- [ ] Screen checks: every reference screen has hover, focus and disabled states from the style guide, and every button is at least 44 px tall.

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

Placeholder inputs from the unit-economics sheet. Keep every number in configuration, not in code, because real values depend on Vuba Vuba's fees and the pilot.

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
| Courier | PATCH /courier/online | Go online or offline |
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
- [ ] Move the schema to Postgres with Alembic. Done when a fresh database builds from migrations alone.

### Phase 1: money and orders core
- [ ] Build pricing.py as pure functions. Done when every row in the test-vector table passes, with all rates read from configuration.
- [ ] Port the order state machine. Done when illegal moves (for example, ready to placed) are rejected and tested.
- [ ] Courier claim on Postgres. Done when a test with many couriers claiming one offer at once always produces exactly one winner.
- [ ] Price snapshot on every order. Done when changing configuration does not change an existing order.

### Phase 2: accounts and roles
- [ ] Phone sign-in with one-time codes. Done when codes expire and repeated wrong codes are blocked.
- [ ] Role checks on every endpoint. Done when a customer cannot call a courier or restaurant endpoint.
- [ ] Courier KYC states and admin review. Done when only an approved courier sees offers.

### Phase 3: simulated payments
- [ ] PaymentProvider interface and simulated provider. Done when success, failure and timeout each leave the order in the right state.
- [ ] Idempotent order creation. Done when sending the same request twice creates one order and one payment.
- [ ] Daily reconciliation report. Done when it lists orders paid but not delivered, and the reverse.

### Phase 4: screens
- [ ] Customer screens (home, menu, checkout, tracking) matching the wireframes, showing server prices only.
- [ ] Restaurant order board with accept, ready and the commission line.
- [ ] Courier screens (sign-up, offers with pay shown, delivery steps).
- [ ] Admin KYC screen. Done when each of the four screen sets can complete the full order loop.

### Phase 5: hardening and demo
- [ ] Seed data and a scripted demo of one order from placement to delivery.
- [ ] Logging and an audit trail for money and state changes.
- [ ] A QA pass against the requirements list, with defects logged.

## Tests and definition of done

Money and state changes get the strictest testing.
- Unit tests: every pricing vector, rounding edge cases, and every allowed and forbidden order-state move.
- API tests: role checks, idempotency, and one full order loop through the HTTP API.
- Concurrency test: many couriers claiming one offer; exactly one wins.
- Payment tests: success, failure, timeout and a duplicate callback, with the order and payment status checked after each.
- Reconciliation test: food subtotal, delivery fee, tip, commission and payouts always add up to what the customer paid.

A task is done when its check passes, the whole test suite is green, no price is calculated in the front end, and the change is described in the pull request in two or three lines.

Sources: the requirements draft, the risk analysis, the unit-economics sheet and the wireframes, plus the existing Kigali_Eats_Developer_Package folder.
