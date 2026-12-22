# Kigali Eats: Platform Requirements, v0.2 (build status)

Updated 21 December 2026, against commit `b31e1bc` on `main`.
This is the status edition of *Kigali Eats - Platform Requirements (Draft v0.1)*, dated 18 November 2026. The
Draft v0.1 PDF in the repository root is unchanged and stays the source of the requirement wording. This file adds
what the code does today, requirement by requirement, and lists what was built that the draft never mentioned.

## How to read this

- **Built**: the behaviour exists in the code and has tests. It still runs on a simulated payment provider; see
  "Payments" below.
- **Partly**: some of the requirement exists. The note says which part is missing.
- **Not built**: no code does this.
- Statuses come from reading the code on the date above, not from running every test. The full suite
  (1,731 tests) passed with Postgres on 21 December 2026. A status marked *Built* is therefore backed by the code
  and by that suite; a few judgements rest on the absence of code and are listed under "Unsure points".
- Priorities (M, S, C) are the draft's own proposals and have not been changed.

## Summary

| Group | Built | Partly | Not built | Total |
|---|---|---|---|---|
| Customer (C1-C18) | 6 | 9 | 3 | 18 |
| Restaurant (R1-R12) | 4 | 4 | 4 | 12 |
| Courier (K1-K11) | 3 | 3 | 5 | 11 |
| Admin (A1-A11) | 3 | 5 | 3 | 11 |
| **Functional total** | **16** | **21** | **15** | **52** |
| Pricing and payments (P1-P13) | 4 | 5 | 4 | 13 |
| Non-functional (N1-N11) | 1 | 8 | 2 | 11 |

Where the product stands: the ordering loop works end to end for all four roles (customer, restaurant, courier,
admin) on a simulated payment provider. Four things stand between it and a real pilot: real mobile-money
payment, cash on delivery, refunds and disputes, and the courier checks the draft calls for (liveness, licence
expiry, insurance, tiers).

## Differences from the draft that the team should know

1. **Web, not Android.** D8 assumed an Android app for customers and couriers. What exists is a server-rendered
   mobile-first web app with four sites, one per role (see "Built beyond the draft", item 4).
2. **No real payment provider.** `SimulatedProvider` is the only one. The MTN and Airtel names appear on the
   checkout screen as text. There is no webhook or provider verification, and no cash on delivery.
3. **Commission is per restaurant,** set by the admin at approval (default 15%), not one published rate (P3).
4. **Courier location is shared while the courier is online,** not only during a job (N6). The courier is told
   who sees it, and the location is deleted when they go offline.
5. **Languages are English and French,** with French still a draft. Kinyarwanda was removed on 17 December 2026
   until a native speaker can write it (C16, N4).
6. **No quote expiry.** The price is recalculated by the server when the order is placed, so the customer never
   pays a figure the server did not calculate, but there is no locked quote and no "accept the changed price"
   step (C7, P4).

## Decisions D1-D8

| # | Draft assumption | Where it stands |
|---|---|---|
| D1 | Launch in a few Kigali neighbourhoods | Delivery limited to 8 km from each restaurant (`delivery.json`). No zones. Still open. |
| D2 | Open courier network, anyone passing KYC | Built: any signed-in user can apply, an admin approves. |
| D3 | Motorbikes first | Vehicle choices are motorbike, bicycle, on foot. No cars. |
| D4 | Base fee plus per-km, shown before checkout | Built, with placeholder rates: 500 + 300 per km. |
| D5 | Courier pay base plus per-km; tips 100% to courier | Built, with placeholder rates: 400 + 250 per km. Tips are not part of the platform's take. |
| D6 | One published restaurant rate | Not as written: one rate per restaurant, 15% default (see above). |
| D7 | MTN and Airtel first; cash with limits | Not built. Simulated only. |
| D8 | Android app plus web | Web only. The courier site installs to the home screen (web app manifest) and keeps the screen on while sharing a delivery. |

The rates are placeholders. Every setting that needs a team decision is listed in `docs/open-decisions.md`.

## Customer app

| ID | Requirement | Pri | Status | What exists, or what is missing |
|---|---|---|---|---|
| C1 | Phone number and one-time code sign-in | M | Built | Six-digit code, 5-minute life, attempt limits and lockout. Real SMS through Africa's Talking when `KE_SMS_PROVIDER` is set; otherwise codes print in the terminal. The Africa's Talking sandbox key was refused (401) during testing, so real SMS has never been proven. |
| C2 | Browse by area and category; search | M | Built | Home by area, search and sort; a discovery page with dish search and category filters. |
| C3 | Item options (size, extras, notes) | S | Not built | Migration 0019 added columns that no code reads. Dishes have a description and ingredients only. |
| C4 | One restaurant per basket | M | Built | The cart holds one restaurant; adding from another asks first. |
| C5 | Address as map pin, landmark, contact number | M | Partly | Location is an area list or browser GPS, plus a landmark at checkout. The map pin exists only in More, Default address. No delivery contact-number field. |
| C6 | Delivery-zone check before quoting | M | Partly | A distance cap only (8 km). No zone polygons. |
| C7 | Server quote shown before payment; quote expires | M | Partly | Food, delivery fee, tip and promo discount, all calculated by the server. No service fee. No expiry. |
| C8 | MTN or Airtel Mobile Money; cash with limits | M | Partly | Simulated provider only. No real integration. No cash. |
| C9 | Live status and courier location on a map | M | Built | Status steps, plus a live map once the order is picked up. |
| C10 | Estimated arrival time that updates | S | Not built | No ETA. Only the restaurant's preparation time is shown. |
| C11 | Order history and one-tap reorder | S | Built | |
| C12 | Optional tip, 100% to the courier | S | Built | Preset chips and a custom amount, capped at 50,000 RWF. |
| C13 | Rate the restaurant and the courier | S | Partly | Restaurant rating (1-5 stars and a comment) after delivery. No courier rating. |
| C14 | Report a problem; reach support in-app or on WhatsApp | M | Partly | A WhatsApp link only (More, About us). No in-app problem report. |
| C15 | Cancel under defined rules | M | Partly | The customer can cancel only while the order is "placed". A paid cancellation moves to "refund pending"; an admin sends the money by hand and records it (22 Dec 2026). |
| C16 | Kinyarwanda, English and French | S | Partly | English and French, French a draft, and only the bottom bar and More screens are translated. |
| C17 | Group order sharing the delivery cost | C | Not built | |
| C18 | Scheduled orders and promo codes | C | Partly | Promo codes built (see below). Scheduled orders not built. |

## Restaurant dashboard

| ID | Requirement | Pri | Status | What exists, or what is missing |
|---|---|---|---|---|
| R1 | Self-signup with admin verification | M | Built | A customer applies; an admin approves (with a commission) or rejects with a reason. |
| R2 | Menu editor: items, photos, prices, availability | M | Built | Add, edit, sold-out switch, photo upload (up to 8 MB, shrunk to 1200 px), ingredients and description. |
| R3 | Opening hours; pause or busy mode | M | Not built | Only a per-dish availability switch. |
| R4 | New-order alert (sound, push); accept or reject with a reason | M | Partly | Order board refreshing every 15 seconds, a bell, an in-app inbox and phone notifications by web push (when the VAPID keys are set). No sound, and rejecting takes no reason. |
| R5 | Set or adjust preparation time per order | S | Partly | One preparation time per restaurant, not per order. |
| R6 | Mark ready; courier arrival time; pickup code check | M | Partly | Mark ready and a Track courier map are built. No arrival time and no pickup code. |
| R7 | Order history and daily sales summary | S | Built | Dashboard with seven-day sales and volume charts and the share delivered on time. |
| R8 | Payout statements: sales, commission, net | S | Built | Food, commission, amount received, paid and owed. |
| R9 | Staff accounts with limited roles | M | Not built | One owner login per restaurant. |
| R10 | Report a late or missing courier | M | Not built | |
| R11 | Restaurant's own riders on the platform | S | Not built | |
| R12 | Works on a low-end Android phone or basic browser | S | Partly | Mobile-first pages with little JavaScript and 44 px tap targets. Not tested on real low-end devices. |

## Courier app

| ID | Requirement | Pri | Status | What exists, or what is missing |
|---|---|---|---|---|
| K1 | Online and offline switch | M | Built | |
| K2 | Offer shows area, distance and exact pay; address hidden until acceptance | M | Built | The offer shows the restaurant, distance, pay and tip. The delivery address appears after the courier claims the job. |
| K3 | Offers go to the nearest couriers; offers expire; first acceptance wins; re-offer | M | Partly | Offers go to online couriers within the offer radius (5 km, a Settings value) of the restaurant, nearest first, by their last shared position; an order nobody near takes in the "no courier" alert time (5 minutes) is offered to every online courier. The first valid claim wins, as one atomic update. Not built: offer expiry per courier. |
| K4 | Navigation to restaurant and customer | M | Partly | A link into the phone's own map app, and a Call button to the customer between pickup and delivery (the number is never shown on the page; each call is logged). No in-app navigation. |
| K5 | Pickup by order code; delivery by customer code or photo | M | Not built | Plain "picked up" and "delivered" buttons; nothing is checked. |
| K6 | Earnings screen and trip history | M | Built | Today, seven days and all time, with a per-delivery list. |
| K7 | Payout to mobile money; cash settlement rules | M | Partly | An admin presses Pay and a simulated provider pays the courier's payout number. No schedule, no instant option, no cash settlement. |
| K8 | Report a problem | M | Not built | |
| K9 | Emergency contact and trip sharing | S | Not built | |
| K10 | Courier rating and performance summary | S | Not built | |
| K11 | Batched deliveries | C | Not built | A courier can hold one job at a time (database rule). |

## Admin dashboard

| ID | Requirement | Pri | Status | What exists, or what is missing |
|---|---|---|---|---|
| A1 | Live operations board of orders and couriers | M | Built | Live orders, alerts (no courier, restaurant slow, late), couriers online, on-time share over 30 days, a courier map that marks couriers whose location is paused, and search across orders, restaurants, couriers and promo codes with an order page. |
| A2 | Courier KYC queue; approve, reject, suspend | M | Built | With a required reason, a document viewer, and reinstatement. |
| A3 | Restaurant onboarding review | M | Built | |
| A4 | Manual dispatch and reassignment | M | Not built | Suspending a courier releases unclaimed jobs; there is no assign or reassign action. |
| A5 | Refunds and disputes with reason and audit trail | M | Partly | Full refunds are sent by hand and recorded with a reason and transaction reference, kept unchangeable (22 Dec 2026). No disputes, partial refunds or automatic payout. |
| A6 | Configure fees, pay rates, commission, zones | M | Partly | Rates live in `config/*.json`, edited by hand and applied on restart. Commission is set per restaurant at approval. Promo codes have an admin form. No zones. |
| A7 | Finance view: collections, payouts, commissions, reconciliation | M | Partly | A reconciliation report, an admin payouts screen, and delivered totals. No comparison against provider reports. |
| A8 | Role-based admin access; full audit log | M | Partly | A single admin role. Append-only event tables for orders, payments, couriers, catalogue and sign-ins, with a sign-in trail screen. Promo creation, payouts and review hiding are not recorded in them. |
| A9 | Reports: orders, delivery times, supply, cancellations | S | Partly | Seven-day orders and revenue charts and top restaurants. No delivery-time, supply or cancellation reports. |
| A10 | Fraud flags | S | Not built | |
| A11 | Support inbox linked to orders | S | Not built | |

## Courier onboarding and KYC

| Check or step | Status | What exists, or what is missing |
|---|---|---|
| National ID | Partly | A photo upload. No ID number, no match to the selfie. |
| Selfie with liveness | Partly | A selfie photo. No liveness check, no face match, no random re-check. |
| Driving licence | Partly | A photo, required for motorbikes. No expiry date captured. |
| Vehicle details and permission | Partly | Vehicle type only. No plate or owner consent. |
| Insurance cover | Not built | |
| Mobile-money number in the courier's name | Partly | A payout number is collected. No match against the ID name. |
| Emergency contact | Not built | |
| Moto-taxi permit or cooperative | Not built | |
| Steps 1 and 4 (sign up; admin review with a reason) | Built | |
| Step 2 (documents and selfie) | Partly | ID, selfie and licence. Files are checked for type, size and (optionally, with ClamAV) viruses. |
| Step 3 (automatic checks on names, dates, expiry) | Partly | Only file checks. No name, date or expiry checks. |
| Step 5 (in-app guide) | Not built | |
| Step 6 (activate at Tier 1) | Partly | Approval makes the user a courier. There is no tier field. |
| Tiers 1, 2 and 3 | Not planned | Decided on 21 December 2026: no courier tiers. Offers go to any approved courier who is online and near. No cash limit, batching or deposit. |
| Re-check documents before expiry | Not built | No expiry data is stored. |
| Suspend with a way to appeal | Partly | Suspension with a required reason and reinstatement by an admin. No appeal route. |
| Duplicate-account detection | Not built | One account per phone number, one application per user. No ID or device check. |
| Data minimisation | Partly | Rejected applicants' photos are deleted after 30 days, unused uploads, sign-in trail after 180 days, stale locations after 24 hours, notifications after 90 days. Approved couriers' photos have no limit set. |

## Pricing, payments and settlement

| ID | Requirement | Pri | Status | What exists, or what is missing |
|---|---|---|---|---|
| P1 | Customer fee = base + per-km x route distance | M | Built | Road distance from an OSRM router when `KE_ROUTING_URL` is set; otherwise the straight line plus 30%. |
| P2 | Courier pay = base + per-km x route distance | M | Built | Shown on the offer and stored on the order. |
| P3 | One published restaurant commission, on the food subtotal | M | Partly | Applied to the food subtotal, but stored per restaurant. No published rate card. |
| P4 | Quote locked briefly; accept any changed price | M | Not built | |
| P5 | Payment status separate from order status | M | Built | unpaid, pending, paid, failed, refund pending, refunded. |
| P6 | Mobile-money collection requested by the server; confirmed only by provider verification | M | Partly | The server asks the provider to charge. Confirmation arrives through the simulated outcome route. No real provider webhook. With `KE_SIMULATED_PAYMENTS` on, a customer can approve their own order's payment; it is off by default and meant for testing. |
| P7 | Cash on delivery recorded, limited, remitted | M | Not built | |
| P8 | Refund rules by cause | M | Not built | |
| P9 | Courier payouts on a schedule, with an instant option | S | Partly | Admin-triggered, per courier. |
| P10 | Restaurant settlement on a schedule with a statement | M | Partly | Statement and admin-triggered payout. No schedule. |
| P11 | Ledger of every money movement; daily reconciliation | M | Partly | Append-only payment events, a payouts table, a wallet ledger, and a reconciliation report. No daily job; no comparison against provider reports. |
| P12 | Tips 100% to the courier | S | Built | |
| P13 | Receipts and tax invoices | M | Not built | |

## Non-functional

| ID | Area | Status | What exists, or what is missing |
|---|---|---|---|
| N1 | Connectivity | Partly | Orders need an Idempotency-Key, so a retry cannot create a duplicate. No offline states. |
| N2 | Low data | Partly | Dish photos shrunk to 1200 px JPEGs, lazy images, compression by the web server. No low-data mode. |
| N3 | Devices | Partly | A plain web app; no minimum version set; no Android app. |
| N4 | Language and money | Partly | All money is whole RWF integers. English and French only. |
| N5 | Security | Built | Role and ownership checked on every request; signed sessions with revocation; same-origin checks on forms; secrets only in the environment; security headers; request size limits. |
| N6 | Privacy | Partly | Restaurants never see the delivery address; couriers see it only after claiming. Courier location is shared while online (see differences). |
| N7 | Reliability | Partly | Events and notifications are written in the same transaction; a sweep times out stuck payments. No retry queue for SMS. Backups are Supabase's and have not been tested. |
| N8 | Performance | Not built | No load test and no target. |
| N9 | Audit | Partly | Append-only event tables, enforced by database triggers. Not every admin action writes an event. |
| N10 | Data location | Not built | Deployment documents name Hetzner or DigitalOcean plus Supabase. Whether that meets Rwandan data-localisation rules is a legal question. |
| N11 | Accessibility | Partly | Tests enforce 44 px touch targets and contrast tokens. Not audited for riders on the road. |

## Built beyond the draft

These exist in the code and have tests, but the draft does not describe them.

| # | Feature | Where |
|---|---|---|
| 1 | Promo codes paid for by the platform (the discount comes out of the platform's take, not the restaurant's), with an admin form, usage limits, and a rule of one use per customer | `app/promos.py`, migration 0029 |
| 2 | Favourite restaurants | `app/favourites.py`, migration 0028 |
| 3 | Live courier map for the customer (after pickup), the restaurant (Track courier) and the admin (all online couriers); one location per courier, deleted when they go offline | `app/tracking.py`, migration 0023 |
| 4 | Four separate sites, one per role, each with its own cookie, so the admin pages do not exist on the customer site; one launcher starts all four | `app/surfaces.py`, `run_sites.py` |
| 5 | Row security on every Postgres table (for Supabase), and a launcher that runs the app on a Supabase database | migration 0021, `run_supabase.py`, `docs/supabase.md` |
| 6 | Security headers and a content policy, request size guard, API docs off by default, and forwarded-address headers ignored unless a proxy is configured | `app/api.py`, `run_demo.py` |
| 7 | Step-up SMS verification before profile edits | `app/web/more.py` |
| 8 | Address book with an OpenStreetMap map (normal and satellite) and place search; up to 10 saved addresses and one default | `app/addresses.py` |
| 9 | Wallet (balance, history, PIN, simulated top-ups, paying an order, refunds) built but shipped as "Coming soon" | `app/wallet.py`, `config/wallet.json` (`enabled: false`), migration 0022 |
| 10 | Privacy notice page, still marked Draft | `/app/privacy` |
| 11 | Automatic deletion of old data (applicant photos, unused uploads, sign-in trail, locations, notifications) | `app/retention.py`, `config/retention.json` |
| 12 | Admin sign-in trail with phone and address filters | `/app/admin/sign-ins` |
| 13 | Dish photo upload with type, size and content checks | migration 0024 |
| 14 | Simulated payment provider and a demo mode with seeded data | `app/payments/provider.py`, `app/seed.py`, `run_demo.py` |
| 15 | `/health` endpoint with an uptime check in CI | `.github/workflows/uptime.yml` |
| 16 | Docker and Caddy deployment files | `deploy/`, `Dockerfile`, `docs/deploy.md` |
| 17 | Road-distance pricing with a straight-line fallback, and the method recorded on each order | `app/routing.py`, migration 0027 |
| 18 | Admin payouts screen and payouts ledger | migration 0026 |
| 19 | Restaurant reviews with a minimum-ratings threshold, shown to customers, and admin moderation that hides comments | `app/reviews.py`, migrations 0020, 0022, 0031 |
| 20 | In-app notifications inbox with a bell, for customers, restaurants and couriers | `app/notifications.py`, migration 0030 |
| 21 | Virus scanning of courier photos with ClamAV (optional) | `app/scanner.py` |
| 22 | Payment sweep with a heartbeat warning on the admin board | `app/sweep.py`, migration 0016 |
| 23 | Sign out and sign out everywhere, with token revocation | migrations 0012, 0014 |
| 24 | Code-request limits per number and per address | `app/auth.py`, `app/client_ip.py` |
| 25 | Append-only audit tables enforced by database triggers; logs that carry no personal data | migration 0008, `app/audit.py` |
| 26 | Discovery page with Popular Food from real orders | `app/discovery.py` |
| 27 | Dish details page (description, ingredients, rating, preparation time) | `app/dish_details.py` |
| 28 | Restaurant dashboard with sales charts; admin board charts and top restaurants | `app/web/charts.py`, `app/stats.py` |
| 29 | Customer profile (name, email, date of birth, gender, phone change confirmed by a code sent to the new number) | `app/profile.py` |
| 30 | WhatsApp number stored on the account (nothing sends to it yet) | `/app/more/whatsapp` |
| 31 | Welcome screen | `/app/welcome` |
| 32 | Reconciliation report endpoint | `GET /admin/reconciliation` |
| 33 | Choice of paying with the wallet or mobile money at checkout, and a pay-again flow for unpaid orders | `/app/orders/{id}/pay` |
| 34 | Africa's Talking SMS sender | `app/sms.py` |
| 35 | Self-hosted fonts and design-system tests | `app/web/static/fonts` |
| 36 | GitHub CI that runs the suite on Postgres | `.github/workflows/tests.yml` |
| 37 | Launchers: `run_demo.py` (local demo data), `run_supabase.py` (your database), `run_sites.py` (four sites) | repository root |

## What to build next, in the order the draft's own gates imply

1. **Real mobile-money payment** (C8, P6): a real provider, its webhook, and verification. Blocks any pilot.
2. **Cash on delivery and tiers** (P7, courier tiers): the draft itself flags the conflict that cash is a must-have
   while couriers start without the right to carry cash.
3. **Refunds and disputes** (A5, P8, C14): full refunds can be recorded; disputes, partial refunds and sending the money through the provider are missing.
4. **Pickup and delivery codes** (K5, R6): the order flow currently trusts the buttons.
5. **Quote expiry and ETA** (C7, P4, C10).
6. **Courier checks** (KYC table): liveness, licence expiry, insurance, emergency contact, appeals.
7. **Restaurant controls** (R3, R4, R9): opening hours, pause mode, a rejection reason, staff accounts.
8. **Dispatch** (K3, A4): nearest-courier targeting, offer expiry, re-offer, manual reassignment.
9. **Receipts and tax invoices** (P13), after the tax position is confirmed.

Items outside the code that the draft says must be confirmed with a Rwandan adviser (company and tax, RURA
rules, courier status, data localisation, food safety, insurance) are still open. Nothing here settles them.

## Unsure points

- Statuses rest on reading the code. Where a requirement is marked *Not built*, that means no code was found;
  a feature built under another name would have been missed.
- Whether a customer can approve their own simulated payment depends on `KE_SIMULATED_PAYMENTS`, which is off by
  default. A deployment must keep it off.
- Whether hosting on Supabase or a European server meets Rwandan data-localisation rules is not a code question.
- `docs/build-plan.md` still describes the older orange design in places; `CLAUDE.md` and `docs/design-system.md`
  are the current design.
