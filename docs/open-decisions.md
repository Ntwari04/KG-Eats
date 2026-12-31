# Numbers the team still has to decide

Every number below is in a file under `config/`, never in code. Each one shipped as a stand-in so the product
could be built and tested; none is a business decision yet. To change one, edit the file and restart the server.
Most of them (ordering hours and pause, money, operations, areas and contact, reviews and retention, sign-in and
menu limits, wallet and upload limits) can also be changed by an admin on
the Settings page (`/app/admin/settings`), with no restart: the file stays the starting value, the change applies
to new quotes and orders only, and every change is logged with who, when and why (`app/settings.py`). One
restaurant's commission is changed there too.
Changing anything in section 1 changes what customers pay and couriers earn, so it needs the pricing owner's
agreement and the test vectors in `docs/build-plan.md` updated to match.

A test (`backend_lab/test_decisions.py`) keeps this sheet complete: a new setting in `config/` fails the test
until it has a row here.

Column "Needs" says what the team must supply. "Safe as is" means the value is a sensible default that can stay
until a real reason to change it appears.

## 1. Money (pricing owner)

Decided on 21 December 2026: admins set these values on the Settings page, so they are no longer waiting on the
team. The numbers below are the starting values in the files.

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `pricing.json` `delivery_base_rwf` | 500 | Flat part of the delivery fee the customer pays | The real fee, from the unit-economics sheet and the delivery partner's charges |
| `pricing.json` `delivery_per_km_rwf` | 300 | Per-kilometre part of that fee | Same |
| `pricing.json` `courier_base_rwf` | 400 | Flat part of what a courier earns per delivery | What couriers will accept in the pilot |
| `pricing.json` `courier_per_km_rwf` | 250 | Per-kilometre part of courier pay | Same |
| `delivery.json` `safety_margin_bps` | 3000 (30%) | Added to the straight-line distance. Used when road routing is not set up (no `KE_ROUTING_URL`), or when the road router does not answer or finds no road; it then moves every fee and every courier payment | A figure checked against real Kigali trips |
| `delivery.json` `road_margin_bps` | 0 (none) | Added to the road distance from the router (app/routing.py), for detours, one-way streets and finding the gate; moves every fee and every courier payment when routing is on | The pricing owner: compare a few weeks of road distances with what couriers actually ride |
| `delivery.json` `max_delivery_distance_m` | 8000 | Farthest a restaurant will deliver | A service-area decision |
| `delivery.json` `min_order_rwf` | 0 (no minimum) | Smallest food order a customer may place | Whether to have a minimum, and how much |
| `delivery.json` `max_tip_rwf` | 50000 | Largest tip accepted; stops typing mistakes | Safe as is, unless the team wants a lower cap |
| `menu.json` `price_step_rwf` | 100 | Dish prices must be a multiple of this | Safe as is, if restaurants price in hundreds |
| `menu.json` `min_price_rwf` | 500 | Cheapest dish a restaurant may list | Safe as is, unless cheaper items exist |
| `menu.json` `max_price_rwf` | 1,000,000 | Dearest dish a restaurant may list; stops typing mistakes and overflow | Safe as is, unless large catering platters are sold |
| `menu.json` `photo_max_bytes` | 8000000 | Largest dish photo a restaurant may upload (8 MB, a phone photo as it is) | Safe as is |
| `menu.json` `photo_max_side_px` | 1200 | Every dish photo is shrunk to this on its longer side and saved as a JPEG without the phone's metadata, so menus stay quick on mobile data | Safe as is; lower it if data costs matter more than sharpness |
| `menu.json` `photo_quality` | 82 | JPEG quality of the shrunk photo | Safe as is |
| `onboarding.json` `default_commission_bps` | 1500 (15%) | The commission the admin's approve form starts at for a new restaurant; the admin can change it per restaurant | The commission the business wants to charge, from the unit-economics sheet |
| `onboarding.json` `max_commission_bps` | 5000 (50%) | The highest commission an admin may set; stops typing mistakes | Safe as is, or lower it to the most the business would ever charge |
| `promos.json` `max_percent_bps` | 5000 (50%) | The largest percentage off an admin may give with a promo code; the platform pays every discount | The marketing owner, with finance: the deepest discount the business would fund |
| `promos.json` `max_discount_rwf` | 20,000 | The largest fixed amount off, and the largest cap on a percentage code; a code never takes more than the food | The marketing owner, with finance |
| `web.json` `tip_presets_rwf` | 0, 500, 1000 | The tip buttons at checkout | Safe as is |

Commission is not in a config file: each restaurant's rate is stored with the restaurant (the demo uses 15% and
12%). The rate in each real agreement is entered when the restaurant is created.

## 2. Service area and screens (operations)

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `web.json` `areas` | Kimironko, Remera, Kacyiru, City centre, Nyamirambo, with rough coordinates | The list a customer picks from, and the point used for distance and delivery fees | The real list of areas and a surveyed centre point for each. A wrong point changes the fee |
| `web.json` `utc_offset_minutes` | 120 | Times shown on screens (Kigali is UTC+2) | Safe as is |
| `web.json` `support_whatsapp` | 0780865915 (+250 780 865 915), given by the owner on 17 Dec 2026 "for now" | The company's WhatsApp support number: the About us screen's Contact support button opens a chat with it, and the privacy notice shows it as a way to reach the company. Set it to "" and About us says support chat is not available yet | A staffed company number to replace this one. Whoever owns that account answers customers there, so it should not be a personal phone |
| `web.json` `company_name` | KATU-LINK-LTD | Who the privacy notice says runs Kigali Eats | Confirm the registered legal name, exactly as it should appear |
| `web.json` `contact_email` | ntwarienock1@gmail.com, given by the owner on 17 Dec 2026 "for now" | The address on the privacy notice for correcting or deleting data. Set it to "" and the notice says the address is still to be added | A monitored company mailbox, such as a shared privacy@ address, to replace this personal one |
| `service.json` `ordering_paused` | false | An admin's switch on Settings that stops every new order at once (heavy rain, an outage). Customers can still browse; orders already placed carry on | Safe as is. Decide who may pause and when |
| `service.json` `pause_message` | "" (our own words) | What customers read while ordering is paused | Safe as is; admins type it when they pause |
| `service.json` `opens_at` | 00:00 | When the platform starts taking orders, Kigali time. The same time as `closes_at` means all day | The real service hours, agreed with restaurants and couriers |
| `service.json` `closes_at` | 00:00 (all day) | When it stops; a time before `opens_at` runs past midnight | Same |

## 3. Alerts on the admin board (operations)

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `operations.json` `no_courier_minutes` | 5 | An order ready with no courier for this long is flagged | Thresholds agreed in the risk analysis, which calls its own figures proposals |
| `operations.json` `restaurant_slow_minutes` | 10 | A paid order not accepted for this long is flagged | Same |
| `operations.json` `late_order_minutes` | 60 | An order placed this long ago and not delivered is flagged | Same |
| `operations.json` `live_orders_limit` | 20 | Rows on the live board | Safe as is |
| `operations.json` `offer_radius_m` | 5000 | New orders go first to online couriers within this distance of the restaurant (by their last shared position); an order nobody near takes within `no_courier_minutes` is offered to every online courier | Operations: how far a courier will ride to a pickup in the pilot areas |
| `operations.json` `sweep_stale_minutes` | 5 | The board warns that the payment sweep has stopped when its last round is this old (it runs every minute) | Safe as is |

## 4. Payments (finance)

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `payments.json` `payment_timeout_seconds` | 120 | How long a payment may stay pending before it is timed out | The mobile-money provider's real confirmation time. Too short times out payments that would have succeeded (a late success still counts as money received) |

## 5. Sign-in and personal data (security and legal)

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `auth.json` `code_length` | 6 | Digits in the sign-in code | Safe as is |
| `auth.json` `code_ttl_seconds` | 300 | How long a code works | Safe as is |
| `auth.json` `max_attempts` | 5 | Wrong codes before a number is locked for the address that guessed (others can still ask for a new code) | Safe as is, or the security owner's figure |
| `auth.json` `lockout_seconds` | 900 | How long a locked number waits | Same |
| `auth.json` `max_code_requests_per_hour` | 5 | Codes one number may ask for per hour from one address; also limits SMS cost | Same, and the SMS gateway's pricing once one is chosen |
| `auth.json` `max_code_requests_per_number_per_hour` | 10 | Codes one number may get per hour from all addresses together; bounds guessing at 50 tries an hour | Same |
| `auth.json` `max_code_requests_per_address_per_hour` | 10 | Codes one address may ask for per hour, for any numbers; limits SMS cost | Same; raise it if many people share one address (an office or a mobile carrier's gateway) |
| `auth.json` `session_ttl_seconds` | 604800 (7 days) | How long a sign-in lasts | Same |
| `retention.json` `auth_events_days` | 180 | How long sign-in records, which include phone numbers, are kept | A legal and data-protection decision, including whether Rwandan data-protection rules set a period |
| `retention.json` `rejected_photos_days` | 30 | Days after a rejection when the applicant's ID, licence and selfie are deleted (the application and the reason stay) | A legal decision, and how long an applicant needs to dispute a rejection |
| `wallet.json` `enabled` | false | Decided 17 Dec 2026: the wallet is "coming soon". The wallet row in More says so, its screens show a coming-soon page, and customers pay orders only with the payment methods at checkout (mobile money). Every wallet address sends the customer back to that page and nothing is written. The wallet code and its tests stay, so turning it on is this one setting | Before switching it on: the licence and refund questions in section 7, then the rows below |
| `wallet.json` `min_top_up_rwf` | 1000 | Smallest amount a customer may add to the wallet at once | Finance: the mobile money fee on small amounts, and what a useful minimum is |
| `wallet.json` `max_top_up_rwf` | 500000 | Largest single top-up | Finance and compliance: mobile money transaction limits and anti-fraud rules |
| `wallet.json` `max_balance_rwf` | 1000000 | The most a wallet may hold | A legal decision: holding customer money may need a licence or a cap set by the National Bank of Rwanda |
| `wallet.json` `pin_length` | 4 | Digits in the wallet PIN | The security owner's figure |
| `wallet.json` `pin_max_attempts` | 5 | Wrong wallet PINs before the wallet locks | Same |
| `wallet.json` `pin_lockout_seconds` | 900 | How long a locked wallet waits (a reset by text-message code unlocks it at once) | Same |
| `retention.json` `unused_photos_days` | 7 | Days after which an upload that no application points to is deleted | Safe as is; it only clears leftovers |
| `retention.json` `courier_positions_hours` | 24 | Hours after which a courier's live position that was left behind is deleted (a position is normally removed when the courier goes offline with no delivery, or finishes their last delivery while offline) | The team, on privacy grounds; shorter is safer, and a delivery rarely lasts hours |
| `retention.json` `notifications_days` | 90 | Days after which an in-app notification is deleted, read or not | The team; notes only point to orders and payouts that are kept elsewhere |
| `reviews.json` `min_ratings_shown` | 3 | Ratings a restaurant needs before its average is shown; until then it shows "New" | The marketplace owner: too low lets one rating decide, too high hides new kitchens |
| `reviews.json` `comments_shown` | 10 | How many of the newest comments the restaurant page lists | Safe as is |
| `documents.json` `max_bytes` | 8000000 | Largest courier photo | Safe as is |
| `documents.json` `max_files_per_user` | 12 | Photos one person may keep | Safe as is |
| `documents.json` `allowed_types` | JPEG, PNG, WebP | Accepted photo formats | Safe as is |

Photos of couriers who are pending, approved or suspended are kept, and so are the names and payout numbers of
rejected applicants. How long to keep an approved courier's photos after they stop working is not decided. There is
no face match: that is a choice of service and of law, not a number. Virus scanning is built (ClamAV): see below.

The sign-in trail also records the network address each attempt came from. It is personal data like the phone
number beside it: it is shown to admins only, never logged, and removed with its row after `auth_events_days`, so
that decision covers it too. The team should confirm that is acceptable and that the privacy notice says so. The
address is only as good as the deployment: behind a reverse proxy, set the environment variable
`KE_FORWARDED_HOPS` to the number of proxies (default 0), or the trail records the proxy's own address.

Virus scanning needs a ClamAV daemon (clamd) that your team runs, for example the official `clamav/clamav` Docker
image, which keeps its own virus signatures up to date. Point the server at it with `KE_CLAMD=host:port` (and
`KE_CLAMD_TIMEOUT`, default 10 seconds). Keep clamd's port on a private network, because its protocol has no login.
Left unset, nothing is scanned and the server logs a warning at start. Once set, a photo that cannot be checked
(clamd down or slow) is refused, so clamd's availability is now part of courier sign-up. The live operations board shows whether
clamd answers (and warns when it does not); the team should still decide who watches that board or receives an
alert.

The privacy notice page (`/app/privacy`, linked from the sign-in page) is a DRAFT. Its numbers come from the config
files, so they cannot drift. Before real customers use the app the team or a lawyer must: check the wording against
Rwandan data-protection law; replace the "for now" contact email and phone on it (`web.json` `contact_email` and
`support_whatsapp`) with company ones; decide how long orders, payments and approved couriers' photos are kept (the page says there is no
automatic deletion yet); and write terms of use if they want them, since the sign-in page no longer mentions terms.

- **Account deletion.** Decided 30 Dec 2026: customers delete their own account; orders and payments are kept with the
  name, phone number, address, map pin, notes and review text removed. Couriers, restaurant owners and admins ask
  staff. To confirm with legal: that the records may be kept this way, and the privacy notice sentence about it.

- **Email.** Built 30 Dec 2026 (docs/email.md): receipts, refund notes, staff alerts and sign-in by email for
  customers with a confirmed address. To decide: the mail provider and sender address; to confirm with legal: the
  privacy notice sentence naming the provider.

## 6. Demo data

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `demo.json` | Demo people, restaurants, dishes, commissions of 15% and 12% | Only the seeded demo; no real customer sees it | Nothing. Keep it away from production |

## 7. More menu (product, legal and language)

Built in the More menu, with these still to confirm before real customers use it:

- **Translations.** Decided 17 Dec 2026: the app offers English and French only; Kinyarwanda was removed (the language
  list, the account setting and the database check). The French wording was written by the assistant, so a French
  speaker should still check every phrase in `app/i18n.py` and the French privacy notice (`privacy_fr.html`), which
  legal should compare with the English one. The customer screens, inbox notes, dates and messages change language.
  The restaurant, courier and admin screens and the wallet screens (not open yet) stay in English.
- **Map.** The address map uses OpenStreetMap for Normal, Esri for Satellite and Hybrid, and OpenStreetMap's Nominatim
  for place search, straight from the customer's browser, only on the Add new address screen. The OpenStreetMap
  tile servers and Nominatim have usage policies for heavy use, and Esri's satellite pictures have their own terms:
  the team has read them and confirmed (17 Dec 2026). If traffic becomes heavy, the policies say to pay for a tile
  and search service or host your own. The privacy notice names these services.
- **Wallet.** Decided 17 Dec 2026: the wallet is "coming soon" (`wallet.json` `enabled` is false). Orders are paid
  only through the payment methods at checkout. The points below matter when it is switched on. Top-ups are
  simulated, so no real money moves, and Visa and Mastercard are listed as coming soon because cards need a licensed
  processor. A cancelled paid order is refunded to the wallet automatically; whether customers may withdraw wallet
  money, and what happens to a balance when an account is deleted, are not decided. Holding customer money may need
  a licence (see the `wallet.json` rows above).
- **Rating.** A customer rates a delivered order once, with an optional comment of up to 500 characters. The comment
  is stored but no screen shows it to restaurants yet. Whether comments are moderated before the restaurant sees them
  is not decided.
- **Verification.** Because there are no passwords, saving profile changes asks for a fresh text-message code, and the
  Security page ends sessions. If the team wants real passwords, that is a larger change with its own risks.
- **WhatsApp number.** A customer's own WhatsApp number is stored and can be changed or removed. Nothing sends
  messages to it yet.
- **Support number.** On 17 Dec 2026 the owner gave 0780865915 "for now" as the WhatsApp support number (it also shows
  on the privacy notice as a way to reach the company), replacing the earlier plan to leave it empty. Swap it for a
  staffed company number before real customers use the app.
- **Privacy notice.** The team reviewed and confirmed the notice on 17 Dec 2026. The page now names KATU-LINK-LTD
  and gives the contact email and WhatsApp number from `web.json` (a personal email and phone given "for now": replace
  them with company ones). The page still carries its "Draft" label until the team says to remove it. The wallet
  lines describe data kept once the wallet is switched on.

## 8. Separate sites per role (engineering and operations)

Built 17 Dec 2026 (`app/surfaces.py`, `run_sites.py`). Still to decide before real use:

- **Addresses.** Which web address each site gets (for example `admin.`, `courier.`, `restaurant.` in front of your
  domain). The refusal message cannot name the other site until these exist: it only says to use the site for your
  account type.
- **Admin exposure.** The admin site has the sign-in trail and courier photos. Recommended: reachable only from a VPN
  or an allow-list of addresses, which the hosting setup would provide, not the app.
- **One number, one role.** An account has one role. Approving a courier turns that number into a courier account, so
  it can no longer order on the customer site (this was already true before the split). Decide whether the same
  person may be both, or must use another number.
- **Sign-in trail wording.** A correct code on the wrong site is recorded as a normal sign-in, then the session is
  ended at once. The trail does not yet say it was turned away.
- **Who runs the payment sweep.** Exactly one process should (the admin site, in `run_sites.py`). A real deployment
  needs the same rule written into its setup.

## 9. Courier location (privacy and operations)

Built 18 Dec 2026 (`app/tracking.py`, migration 0023). Still to decide before real couriers use it:

- **Consent.** The courier's browser asks permission, and the offers and delivery pages say who sees the location. The
  team or a lawyer should confirm that is enough under Rwandan data-protection law, and whether the courier agreement
  should say it too.
- **Who sees what.** Admins see every online courier, the restaurant sees the courier from the claim, the customer
  only once the order is picked up (no name, no photo). Confirm that is the policy; restricting admins to couriers on
  a delivery is a small change.
- **How long.** Only the latest position is kept (no history). `retention.json` `courier_positions_hours` (24) is the
  longest a left-behind one survives. Keeping a trail for disputes would be a new decision with its own retention.
- **Background tracking.** A browser phone sends its location only while the courier page is open and the screen is on,
  so the map can go grey (no news for two minutes) mid-delivery. Reliable tracking needs a native app or an installed
  web app (PWA).
- **HTTPS.** Browsers allow location only on HTTPS (127.0.0.1 counts as safe for testing). Each public site needs a
  certificate before couriers can share.
- **Map tiles.** The maps load tiles from OpenStreetMap's public server, which is meant for light use. A real launch
  needs a tile provider with a plan, or the team's own tile server, and the privacy notice must name it.

## 10. From the review of the settings and offers commits (21 Dec 2026)

Found by reading `7de8e63` and `b7082a8`; not changed because they touch pricing rules or need a choice:

- **Courier pay against the delivery fee.** Done (21 Dec 2026): the Settings page refuses a save where courier base pay
  is above the delivery fee base, or courier pay per km is above the fee per km (equal is allowed), checked on the
  values typed together. It applies only when that save changes one of those four figures, so a value saved before the
  rule existed does not block an unrelated save. Still open: whether a reason should be required for money settings.
- **The price the customer saw.** Done (22 Dec 2026): checkout sends the total it showed, and an order that now prices
  differently (higher or lower) is refused with the new total; nothing is ordered or charged. The JSON API checks it
  when `quoted_total_rwf` is sent; a client that sends none is not checked.
- **Going back to the file value.** Saving a value always stores a row, even if it equals the file's value, so a later
  edit of the config file for that setting is ignored. Decide whether "use the file value" should delete the row.
- **Sweep and push read settings one attribute at a time.** Two values of one config can come from different versions
  of the settings during a change. Small; fix by taking one snapshot per tick.
- **Courier positions are self-reported.** A courier can send the restaurant's own coordinates and always count as
  near. A speed limit between updates would help; GPS cannot be proven from a browser.
- **Clock.** The wait for an order is measured with the database's clock and compared with the app's; keep the servers'
  clocks in step (NTP). The on-time share counts an order delivered at exactly the late limit as on time, while the
  live board marks it late one second later.

