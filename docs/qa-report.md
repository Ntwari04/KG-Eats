# QA report: version 1 against docs/build-plan.md

Date: 2026-12-04. Scope: everything built so far, checked against the requirements in the build plan.
Method: read each requirement, find the code and the test that proves it, then probe the running API with inputs
the tests do not use (bad numbers, other people's orders, retries, many requests at once).

Baseline: 480 tests passed (484 after the D1 fix, 493 after the D4 fix, 496 after the D2 fix, 497 after the D3 fix, 501 after the D5 fix, 503 after the D6 fix, 539 after the D7 fix, 564 after the admin stats, 580 after the online switch, 586 after adding uvicorn, 600 after the payment sweep, 615 after sign-out revocation, 633 after the sign-in audit, 650 after the admin sign-in trail, 665 after sign out everywhere, 668 after its last gaps were closed, 683 after the server-side payment sweep, 709 after trail retention, 714 after the decisions sheet, 736 after courier photo retention, 761 after the sweep warning, 788 after the sign-in address, 820 after photo virus scanning, 830 after the address filter, 839 after the scanner status, 840 after the order-page fix, 852 after the demo-payments setting, 861 after the hover and motion rules, 865 after the pressed-button feedback, 870 after the welcome screen, 875 after the home and menu cards, 880 after the cart and checkout, 884 after the bottom navigation, 888 after the orders and tracking screens, 894 after the courier screens, 898 after the account page and apply form, 903 after the UI-kit Home screen, 941 after Food Details, 943 after the UI-kit Shopping Cart, 944 after the UI-kit Checkout, 952 after the UI-kit dish discovery, 957 after mutation-checking the five kit screens, 959 after switching the whole app to the kit palette) with Postgres (`.venv`, KE_TEST_DATABASE_URL); 480 run, 361 skipped, 0 failed on plain
Python. The probe script found 1 crash and 5 other issues, listed under Defects. Nothing here was run against real
payment, SMS or map services: none exist yet.

## 1. In version 1

| Requirement | Status | Evidence |
|---|---|---|
| Customer: browse restaurants with distance-based fee | Pass | test_api `test_nearby_restaurants_and_menu`; test_web home/restaurant screens |
| Cart, checkout with tip, tracking | Pass | test_web cart, checkout and tracking tests; presets 0/500/1000 from config/web.json |
| Restaurant: accept/reject, preparing, ready, commission on every order | Pass | test_api `test_full_order_loop`, `test_restaurant_sees_only_its_own_orders`; test_web board and earnings |
| Courier: sign up with ID, selfie, vehicle | Pass | test_kyc, test_web courier apply; photos are uploaded and an admin can view them (D7 fixed) |
| Courier sees pay before accepting | Pass | test_web offers show pay and tip, no address |
| Courier accepts, picks up, delivers; one winner | Pass | test_claims (many couriers, one winner), test_api loop |
| Tier 1 only | Pass | no other tier exists |
| Admin KYC review, approve or suspend | Pass | test_kyc, test_web admin screens, test_api matrix |
| Simulated money: success, failure, timeout | Pass | test_payments; test_api `test_failure_and_timeout_leave_the_order_placed_and_payable_again`, duplicate callback test |

## 2. Left out of version 1 (confirm it really is absent)

| Item | Status |
|---|---|
| Real MTN/Airtel, cards, cash | Absent. Only `SimulatedProvider`; `/payments/simulated/...` and the demo-approve button exist only when switched on (tested). A started server switches them on only with `KE_SIMULATED_PAYMENTS=1` (off by default, a typo stops the start, a warning is logged; test_demo_mode) |
| Tier 2/3, batching | Absent. A courier holds one job at a time (D4 fixed) |
| Native apps, push, other cities | Absent |
| Road routing | Absent: straight line plus a 30% margin (placeholder, still to confirm) |

## 3. Behaviour added after the wireframes

| Requirement | Status | Evidence |
|---|---|---|
| Courier statuses pending/approved/rejected/suspended | Pass | test_kyc state table |
| Suspended courier gets no offers; open claim is released; job in progress is finished | Pass | test_kyc, test_api `test_suspended_courier_loses_offers_but_finishes_the_job_underway`, test_audit release test |
| Menu edit: 100 RWF step, 500 floor, sold out | Pass | test_menu, test_api menu tests (floats, strings, bools, other owner all refused) |
| Sold-out refused by the server on quote and order | Pass | 409 on both (test_api) |
| Sold-out dish removed from carts | Pass (after fix) | D5 fixed: the cart page and restaurant page drop it from the cart with a notice; checkout sends the customer back to the cart page; an order placed from a stale page is still refused with 409 |
| Admin stats (delivered, food sales, platform earnings) | BUILT after this pass | `GET /admin/stats` and board A02 `/app/admin/operations` |
| Courier online/offline (`PATCH /courier/online`) | BUILT after this pass | offers page switch; offline means no offers and no new claim |

## 4. API table

All endpoints in the plan exist (`GET /admin/stats` and `PATCH /courier/online` were added after this pass). Extra endpoints that
exist: `/me`, `/auth/*`, `/orders` list, `/orders/{id}/pay`, `/restaurant/menu`, `/restaurant/earnings`,
`/courier/earnings`, `/admin/reconciliation`, `/health`. Every route has a role rule that is tested
(`test_every_route_has_a_role_rule`, `test_wrong_role_gets_403_on_every_route`).

## 5. Money rules

| Rule | Status | Evidence |
|---|---|---|
| Whole RWF integers, basis points, no floats | Pass | JSON floats and strings refused with 422 (quote, order, price edit); pricing vectors in test_pricing |
| Rates only from config | Pass | pricing.json, delivery.json, menu.json, web.json, demo.json; config-change test in test_order_placement |
| Server prices everything | Pass | clients sending `total_rwf`, `delivery_fee_rwf`, `distance_m`, `price` get 422 |
| Snapshot on each order | Pass | test_order_placement |
| Split adds up to what the customer paid | Pass | test_reconciliation, demo `check_money` |
| Tip is limited | Pass (after fix) | D1 fixed: `max_tip_rwf` in config/delivery.json |

## 6. Rules in CLAUDE.md

| Rule | Status | Note |
|---|---|---|
| Order states and separate payment status | Pass | |
| Idempotency-Key on every order call | Pass | same key twice gives one order; 8 simultaneous calls gave 1 row, one 201 and seven 200; same key with a changed body gives 400; keys are per customer |
| Atomic claim | Pass | |
| PaymentProvider | Pass | |
| Role `courier`, not `driver` | Pass | `driver` appears only in the lab migration and the migration that renames it, and in the migration test |
| Design rules | Pass for what is built | DesignRuleTests scan every template and the CSS: palette, error colour, fonts, 44 px, hover/focus/disabled, no money maths in templates |

## 7. Probes beyond the tests

| Probe | Result |
|---|---|
| Another customer, another owner or an unrelated courier reads, cancels, pays or accepts someone's order | 404 every time (no leak of existence) |
| Cancel a ready, preparing, picked-up or delivered order; cancel twice; pay a cancelled order | 409 |
| Pay an already-paid order; 6 simultaneous pay calls | 200 each, still one payment row |
| Deliver before pick-up; pick up twice; deliver twice; claim twice | 409 |
| Quantity 0, -1, 10^6, 10^12, 10^30; empty list; duplicate item; item from another restaurant | 400 or 409, nothing written |
| Address empty or 20,000 characters; latitude "NaN" | 400 |
| HTML in the address | Stored as text; the Jinja screens escape it (autoescape on) |
| SQL text in the phone field; letters; wrong length | 400 |
| Empty, wrong-scheme and tampered tokens | 401 |
| Payment outcome failure/timeout/success sent for an already delivered order | 200, order unchanged |
| Application with no documents; unknown vehicle name | 400 |

## 8. Defects

| ID | Severity | Defect | Status |
|---|---|---|---|
| D1 | High | `POST /orders` with a tip of 1,000,000,000,000 crashes with a database "integer out of range" error (a 500). A tip of 10,000,000 RWF is accepted. There is no upper limit on a tip. | FIXED 2026-12-04. New config value `max_tip_rwf` (50,000 RWF, a placeholder for the team to confirm; 0 means no tips; the file may not set it above 10,000,000). Quotes, orders and the checkout page refuse a bigger tip with 400 and an error message, and write nothing |
| D2 | Low | `claim_order` and `list_offers` check `status = 'ready'` but not `payment_status = 'paid'`. Unreachable through the API today because a restaurant cannot see an unpaid order, but it only takes one future route to make it possible. | FIXED 2026-12-04. Both queries now require `payment_status = 'paid'`; a refused claim is a 409. The test fixtures that inserted unpaid ready orders now mark them paid. |
| D3 | Low | `POST /admin/couriers/{id}/approve` for a user who does not exist returns 409; the screens return 404 for the same case. | FIXED 2026-12-04. New `ApplicationNotFound` error (still a `KycStateError`); approve, reject, suspend and reinstate all return 404 for anyone who never applied. |
| D4 | Medium | A courier can claim several jobs at once (two claims both returned 200). Batching is out of version 1. | FIXED 2026-12-04. One active job per courier, from claim (ready) until delivered or cancelled. Enforced by a partial unique index (migration 0009), so simultaneous claims also get exactly one. The second claim gets 409 "Finish your current delivery before taking another". |
| D5 | Low | A sold-out dish stays in an existing cart (flagged, unpaid for, blocks checkout) rather than being removed as the plan says. | FIXED 2026-12-04. The dish is removed from the cart cookie when the cart or restaurant page is opened, with a notice naming it (shown once). Opening checkout sends the customer to the cart page first. |
| D6 | Low | `/docs` and `/openapi.json` are open to anyone. | FIXED 2026-12-04. Off by default (404 on `/docs`, `/redoc`, `/openapi.json`); `create_app(docs_enabled=True)` or `KE_API_DOCS=1` turns them on for development. |
| D7 | Low | Courier documents are text references; nothing is uploaded or checked, so an admin cannot see a photo. | FIXED 2026-12-04. Photos are uploaded (API `POST /courier/documents/{kind}`, file boxes on the sign-up screen), checked by their bytes (JPEG, PNG or WebP only), limited in size and number (config/documents.json), stored in the database (migration 0010) and shown to admins only, on the applicant page and at `GET /admin/couriers/{id}/documents/{kind}`. Applications from the API and screens must use their own uploads. |
| D8 | Low | The customer's order page showed the unit price for a line, not quantity times price (2 x a 4,500 RWF dish was shown as 4,500), so the lines did not add up to the total. The total itself was right. Found 2026-12-14 by walking the app end to end in a browser. | FIXED 2026-12-14. The server now sends `line_rwf` for each item (as the cart already did) and the page shows it. Test: `test_the_order_page_shows_each_line_as_quantity_times_price_and_the_lines_add_up`. |

Not defects, but still open from earlier work: every number in config/ shipped as a stand-in and still needs the
team's decision (delivery margin, 8,000 m limit, minimum order, price step and floor, area coordinates, alert
thresholds, payment timeout, the 180-day sign-in retention, and more). docs/open-decisions.md lists each one with its
current value, what it controls and what is needed to settle it.

## 9. Plan items checked

- Courier status values and suspension re-dispatch (plan line 45): done and tested.
- Admin stats (line 46): built after this pass, with tests; the alert thresholds are placeholders.
- Screen checks (line 47): done for every screen built (checked by the design tests). Board A02 is built.
- Kit palette on the admin screens: looked at Live operations, Courier verification and Sign-in trail at 375x812 after the recolour (2026-12-15). Orange appears only as the current-tab bar, nothing overflows sideways, and every control is at least 44 px. No change was needed.
- Kit fidelity pass (2026-12-15): put the five kit screens side by side with the reference image at 390x844 and corrected the differences. Home: #FAFAFA page, 18px greeting, address line as the link to the area picker, frosted bar on the restaurant photo, Dishes as the last pill. Food Details: frosted light glass panel with a handle, bare back arrow. Cart: each dish on a white card with its x-quantity tag, price in ink, uppercase labels on the black panel. Checkout: address text above an inset map, chip drawings on the payment cards, uppercase order-information labels. Discovery: the round photo sits inside the white card. Not matched on purpose: discount badges, the avatar photo, a real map, ratings (the app has no data for them); small text stays ink, never orange. 962 tests pass with Postgres.
- Demo dishes: every dish in config/demo.json now has a description and an ingredient list (the file is checked with the same limits as an owner's edit and a dish without them is refused), so each dish's details screen is full. Only new databases get them; seeding never overwrites a dish that already exists. 963 tests pass with Postgres.
- run_demo.py prints each request (method, path, status) in its terminal; KE_DEMO_LOG=off silences it. Form fields are never logged. 966 tests pass with Postgres.
- Migration 0021 turns row security on for every table (Supabase's public API then sees nothing); the app, which connects as the table owner, is unaffected. A test fails if a later migration adds a table without locking it. 968 tests pass with Postgres.
- SMS sign-in codes through Africa's Talking (app/sms.py; KE_SMS_PROVIDER and KE_AT_*). Fake-HTTP tests only; not run against the real service. 993 tests pass with Postgres.
- Privacy notice page /app/privacy (draft, public, numbers read from config) linked from sign-in; the sign-in caption no longer promises terms that do not exist. 1000 tests pass with Postgres.
- Fonts are served by the app (app/web/static/fonts, SIL Open Font License) instead of Google Fonts, so no page contacts a third party; the privacy notice says so. Real browser check: only the app's own host was contacted, latin files loaded. 1010 tests pass with Postgres.
- Font files (.woff2) are cached by browsers for 30 days; stylesheet, photos and other static files are still re-checked every time. Checked live: 30-day header on the font, no-cache on the rest, 304 on revalidation. 1011 tests pass with Postgres.
- A failed SMS now logs one safe line ("sms not sent: http-401", "provider-status-403", "network", ...): fixed words and numbers only, never the code, number, key or provider text. run_demo.py uses the real sender when KE_SMS_PROVIDER is set, so the Africa's Talking sandbox can be tried locally. Fake-HTTP tests only. 1018 tests pass with Postgres.
- Supabase connected (Session pooler, eu-central-2): alembic upgrade head ran, version 0021, 21 public tables, all with row security on, 0 users. The connection-string steps and the mistakes met on the way are in docs/supabase.md. The app has not yet been run against it.
- run_supabase.py runs the app on the database in KE_DATABASE_URL (this computer only, never resets anything, refuses an unmigrated database, makes the admin on --admin, loads demo data on --load-demo with the real admin instead of the fake one, simulated payments only on --simulated-payments). Tried for real against a throwaway database: admin made, demo loaded, sign-in worked, admin board showed. 27 tests; mutation check 20 changes, 5 survived (2 changed nothing), now covered.
- docs/supabase.md: the command that makes KE_AUTH_SECRET was wrong (Get-Random -Count 48 over 16 values gave 16 characters, below the 32 required); now 32 random bytes as 64 hex characters, with a test that keeps the old command out.
- Privacy notice contact (17 Dec 2026): the page names the company and shows the contact email and WhatsApp number, all read from `config/web.json` (`company_name`, `contact_email`, `support_whatsapp`; the email is validated and lower-cased, the company name refuses markup). With no email set it says the address is still to be added. About us now opens a WhatsApp chat with the shipped support number.
- More menu (customer): bottom bar is Home, Orders, Cart (with an item badge), More. More shows the profile and rows for Personal info (overview, edit with a fresh text-message code, security/sign out everywhere), Wallet (built, but shipped switched off with `wallet.json` `enabled: false`: the row says Coming soon, the wallet screens show a coming-soon page, and orders are paid only through the checkout payment methods; switched on, it has balance, history, simulated top-up, PIN with change and reset by code, pay orders from the wallet and automatic refund to the wallet on a cancelled paid order), Default delivery address (up to 10, one default that sets where orders go and is restored on sign-in), Rating & review, Language, WhatsApp number, About us and Log out. Migration 0022 adds the columns and the wallet tables (all with row security).
- Address map: Leaflet 1.9.4 served from app/web/static/vendor/leaflet; OpenStreetMap (Normal), Esri (Satellite, Hybrid) and Nominatim search are contacted from the browser only on the Add new address page. Checked in a real browser at 375x812: tiles loaded for all three layers, pin placed by tap and by search, address saved and shown as default, no sideways scroll, only the app, OpenStreetMap and Esri hosts contacted (no Google).
- Rating & review: only the customer's own delivered orders, once each, stars 1 to 5 (ASCII digits only) and an optional comment of up to 500 characters; the restaurant average still updates. Language: English and Francais for the bottom bar, the More menu and the headings of the screens behind it (French is a draft for a native speaker; Kinyarwanda was removed on 17 Dec 2026); saved on the account, kept in the ke_lang cookie, restored on sign-in and replaced when another person signs in on the same device. Checked in the browser in French.
- web.json gains support_whatsapp (empty until the company gives its support number); About us links to WhatsApp only when it is set. The privacy notice names the map services, the WhatsApp link, the profile fields and the new cookies. docs/open-decisions.md has a row for the setting and a new section 7 of things the team must confirm.
- Mutation check on the addresses, review, language, WhatsApp and About code: 36 changes, 4 survived (limit of 10 addresses, latitude box, cap of 30 reviews, order statuses), each now covered by a test and caught. 1331 tests pass with Postgres; 1331 run without it (1028 skipped).
- One site per audience (17 Dec 2026): 64 new tests (site rules, every route walked against its guard, sign-in per site, cookies, the launcher with fake processes). Full suites: 1,420 tests with Postgres; 1,420 run (1,081 skipped) without it. Mutation check: 52 deliberate breaks of the site rules, routes, middleware and launchers; 1 survived (the staff-site check on a code asked for on another site) and now has a test, so none survive. Checked in the browser on a throwaway database with all four sites running: signing in on the customer site did not sign the admin site out; the other site's pages show "That page is on another Kigali Eats site"; an admin's number on the customer site is refused after the code check. The final fixes (each site's "Go to home" button, the staff banners) are covered by tests but I did not look at them in the browser.
- Live courier map (18 Dec 2026): 59 tests in `test_tracking.py` (sending, who may send, when a location is removed, who sees what, age, the tracking, restaurant, admin and courier pages, the privacy notice, retention). Full suites: 1,479 tests with Postgres; 1,479 run (1,140 skipped) without it. Mutation check: 34 deliberate breaks; 27 were caught at once, and 5 survivors showed real gaps (a restaurant seeing a courier after delivery, the admin map dropping a courier on a delivery who went offline, suspension keeping the location, the privacy notice forgetting the admins, the script ignoring a 409), each now covered and caught. 2 survivors cannot change behaviour (a null courier finds no row; the database already refuses a courier holding two orders). Looked at in a real browser at 375x812 on throwaway sites: the customer tracking map, the restaurant Track courier page, and the admin map with a waiting courier (dark pin), a courier on a delivery (orange pin), and the courier going offline (pin removed). NOT checked: a real phone's GPS, HTTPS, the offers page share card by eye (only by test), or sharing while the screen is off.
- Forwarded-header limit bypass (audit 2026-12-21): run_demo.py, run_supabase.py and run_sites.py switch uvicorn's forwarded headers off (run_demo.serve), so a forged X-Forwarded-For no longer gives a request a fresh per-address bucket; a real-server test sends the header and checks the address stays 127.0.0.1. Behind Caddy the app still reads the address with KE_FORWARDED_HOPS.
- End-to-end tests (21 Dec 2026): 419 black-box tests drive the four real sites over HTTP on a throwaway Postgres (`backend_lab/test_e2e_*.py`, harness `e2e_harness.py`, guide `docs/e2e-tests.md`): customer 109, restaurant and courier 101, admin and security 109, More menu and account 100, each with positive and negative cases. Full suites: 2,172 tests with Postgres, OK (11 expected failures, the recorded flaws); 1,753 without it, OK (1,369 skipped). Mutation check on the account code: 12 changes, none survived after two weak assertions were tightened. Flaws found and recorded as expectedFailure tests, not fixed: a NUL character gives a plain 500 in eight fields; the sign-in trail `before_id` shows a raw Python message; an email with a zero-width character or `..` is accepted; an address label may hold a right-to-left override.
- NUL characters (21 Dec 2026): the eight places that answered a plain 500 now answer 400 with plain words, through one handler for the database's refusal (`app/nul_guard.py`, registered in `app/api.py`); other database errors are not hidden. The sign-in trail's `before_id` no longer shows a Python message. 5 unit tests, the 9 end-to-end tests turned from expected failures into normal tests; mutation check 7 changes, all caught. Two flaws remain recorded (email with a zero-width character or `..`; right-to-left override in an address label).
- Email and address text (21 Dec 2026): an email with a control or zero-width character, or with an empty part in its domain (`a@b..com`, `a@.b.com`, `a@b.com.`), is refused on the profile form; an address label or landmark with a control character, a right-to-left override, a zero-width character or a line separator is refused (accents and ordinary punctuation still pass). 2 end-to-end tests turned from expected failures into normal tests, 2 unit tests added; mutation check 8 changes, 7 caught and 1 equivalent (the email pattern already refuses spaces), which I removed as dead code.
- Review of the five commits added after the PRD (21 Dec 2026), fixes: phone notifications are removed when a person signs out everywhere or changes their number (server side) and when they sign out of a browser (`signout.js`, which never holds sign-out up for more than 3 seconds); the privacy notice names the push services (Google, Apple, Mozilla, Microsoft) and what a notification holds. A courier can only claim an order that is offered to them: near the restaurant, or open to all after the waiting time (`claim_order` applies the same window as the offers list, in the page and the JSON API; a refused courier is told it is not offered to them yet). The call button is a POST with the same-site check, so a link, a prefetch or another site cannot log a call. The settings form carries the values it was loaded with: a field the admin did not touch is left alone when another admin has changed it since, a field both changed is refused (409) instead of overwritten, and a value that shows what is stored is not parsed, so a value from the file that is out of range or has more decimals than the form shows no longer blocks or rewrites a save. 17 new tests; the end-to-end courier tests now share a position near the restaurant before claiming, and two photo tests follow the 8 MB cap and JPEG output. Mutation check: 17 breaks, 2 survivors (a privacy-notice phrase and the unchanged-value check, each only covered by wording a stronger test now pins), none survive now. Not changed, for the team (docs/open-decisions.md section 10): courier pay can exceed the delivery fee, the quote is not tied to the charge, a setting cannot go back to the file value, and the sweep reads settings per attribute.
- Courier pay rule (21 Dec 2026): the Settings page refuses courier base pay above the delivery fee base, or courier pay per km above the fee per km (equal is allowed; the typed values are judged together; only a save that changes one of the four figures is checked). 6 new tests; mutation check: 8 breaks, all caught.
- The price the customer saw (22 Dec 2026): the checkout form sends the total it showed, and an order that now prices differently, up or down (menu price, fee, road distance), is refused with 409 and the new total before anything is ordered or charged, for mobile money and wallet; a retry of an order already placed still returns it; the sent figure is only compared, never used as a price; the JSON API checks `quoted_total_rwf` when sent. 10 new tests (`test_price_check.py`); mutation check: 10 breaks, one survivor (a promo discount left out of the comparison) now caught.
- Recording refunds (22 Dec 2026): /app/admin/refunds lists money owed back (a paid order that was cancelled, or a second payment that arrived late); an admin sends it by hand and records it with a reason and transaction reference. Full amount from the server, once per payment (order lock and a unique rule), kept unchangeable; the order shows "refunded", the customer gets a note, and the reconciliation report drops it. Wallet orders still refund themselves. Migration 0034. 13 tests (`test_refunds.py`); mutation check: 17 breaks, two survivors (service admin check, order lock) now caught. Page looked at on a phone-size screen.
- Call button fixed (22 Dec 2026): since the call became a POST, the browser blocked its redirect to `tel:` (`form-action 'self'`), so the button did nothing. The delivery page after pickup now also allows `tel:`; every other page is unchanged. Reproduced and re-checked in a Chromium browser (no violation, call logged); opening a phone's dialer is not checked. 1 new test.
- Fixed from the manual test plan (22 Dec 2026): settings that are only valid together are saved together (slow-restaurant and late alerts, wallet limits); an unchanged commission says nothing changed; sign-out also removes the cart and delivery spot from the device (the person picks a location again next time); on the single-address copy the error page's home link goes to the signed-in role's own home; a second cancel says the order is already cancelled. 8 new tests (`test_manual_plan_fixes.py`), seven seen failing before the fix.
- Fixed the suspected problems from the manual test plan (22 Dec 2026), all confirmed first: a short saved address without a landmark can be ordered to; choosing an area moves the map pin; deleting the delivery address moves or clears the delivery spot; a cancelled order gets no payment-failed note; the dish page waits for 3 ratings; three 8 MB courier photos are accepted (Caddy now 27MB); a pending courier who became an owner is not approved; a suspended courier still reaches the order in hand; the Android app keeps sharing location for an order in hand and notices an approval without a restart; privacy Back works on staff sites; restaurant order dates use Kigali time; Personal info and Address are in French (draft wording; server error messages stay English); two clearer messages. Tests in `test_suspected_fixes.py` and `courier_app/test`. Two older tests now lower the rating threshold to check the number format.
- Fixed the five bugs from the 23 Dec 2026 manual test run: a cancelled paid order stays on the admin live list; the restaurant's courier map reloads and says the order was delivered or cancelled; Back on the privacy notice returns to About us; French Personal info tabs and the Wallet tag wrap on narrow phones; a long address label wraps inside its card. Layouts checked in a browser at 320 px. Tests in `test_manual_run_fixes.py`.
- Fixed (27 Dec 2026): ages and the date-of-birth limit use the date in Kigali, not UTC. Test in `test_local_date.py`.
- Added pickup and delivery codes (27 Dec 2026): the courier types the restaurant's code to mark an order picked up and the customer's to mark it delivered; 5 wrong tries lock the step; an admin can complete it with a reason. Migration 0035. Tests in `test_handover.py`.
