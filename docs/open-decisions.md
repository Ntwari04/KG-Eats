# Numbers the team still has to decide

Every number below is in a file under `config/`, never in code. Each one shipped as a stand-in so the product
could be built and tested; none is a business decision yet. To change one, edit the file and restart the server.
Changing anything in section 1 changes what customers pay and couriers earn, so it needs the pricing owner's
agreement and the test vectors in `docs/build-plan.md` updated to match.

A test (`backend_lab/test_decisions.py`) keeps this sheet complete: a new setting in `config/` fails the test
until it has a row here.

Column "Needs" says what the team must supply. "Safe as is" means the value is a sensible default that can stay
until a real reason to change it appears.

## 1. Money (pricing owner)

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `pricing.json` `delivery_base_rwf` | 500 | Flat part of the delivery fee the customer pays | The real fee, from the unit-economics sheet and the delivery partner's charges |
| `pricing.json` `delivery_per_km_rwf` | 300 | Per-kilometre part of that fee | Same |
| `pricing.json` `courier_base_rwf` | 400 | Flat part of what a courier earns per delivery | What couriers will accept in the pilot |
| `pricing.json` `courier_per_km_rwf` | 250 | Per-kilometre part of courier pay | Same |
| `delivery.json` `safety_margin_bps` | 3000 (30%) | Added to the straight-line distance because there is no road routing yet; it moves every fee and every courier payment | A figure checked against real Kigali trips, or a decision to buy road routing |
| `delivery.json` `max_delivery_distance_m` | 8000 | Farthest a restaurant will deliver | A service-area decision |
| `delivery.json` `min_order_rwf` | 0 (no minimum) | Smallest food order a customer may place | Whether to have a minimum, and how much |
| `delivery.json` `max_tip_rwf` | 50000 | Largest tip accepted; stops typing mistakes | Safe as is, unless the team wants a lower cap |
| `menu.json` `price_step_rwf` | 100 | Dish prices must be a multiple of this | Safe as is, if restaurants price in hundreds |
| `menu.json` `min_price_rwf` | 500 | Cheapest dish a restaurant may list | Safe as is, unless cheaper items exist |
| `web.json` `tip_presets_rwf` | 0, 500, 1000 | The tip buttons at checkout | Safe as is |

Commission is not in a config file: each restaurant's rate is stored with the restaurant (the demo uses 15% and
12%). The rate in each real agreement is entered when the restaurant is created.

## 2. Service area and screens (operations)

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `web.json` `areas` | Kimironko, Remera, Kacyiru, City centre, Nyamirambo, with rough coordinates | The list a customer picks from, and the point used for distance and delivery fees | The real list of areas and a surveyed centre point for each. A wrong point changes the fee |
| `web.json` `utc_offset_minutes` | 120 | Times shown on screens (Kigali is UTC+2) | Safe as is |

## 3. Alerts on the admin board (operations)

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `operations.json` `no_courier_minutes` | 5 | An order ready with no courier for this long is flagged | Thresholds agreed in the risk analysis, which calls its own figures proposals |
| `operations.json` `restaurant_slow_minutes` | 10 | A paid order not accepted for this long is flagged | Same |
| `operations.json` `late_order_minutes` | 60 | An order placed this long ago and not delivered is flagged | Same |
| `operations.json` `live_orders_limit` | 20 | Rows on the live board | Safe as is |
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
| `auth.json` `max_attempts` | 5 | Wrong codes before a number is locked | Safe as is, or the security owner's figure |
| `auth.json` `lockout_seconds` | 900 | How long a locked number waits | Same |
| `auth.json` `max_code_requests_per_hour` | 5 | Codes one number may ask for per hour; also limits SMS cost | Same, and the SMS gateway's pricing once one is chosen |
| `auth.json` `session_ttl_seconds` | 604800 (7 days) | How long a sign-in lasts | Same |
| `retention.json` `auth_events_days` | 180 | How long sign-in records, which include phone numbers, are kept | A legal and data-protection decision, including whether Rwandan data-protection rules set a period |
| `retention.json` `rejected_photos_days` | 30 | Days after a rejection when the applicant's ID, licence and selfie are deleted (the application and the reason stay) | A legal decision, and how long an applicant needs to dispute a rejection |
| `retention.json` `unused_photos_days` | 7 | Days after which an upload that no application points to is deleted | Safe as is; it only clears leftovers |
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
Rwandan data-protection law; add a contact address for correction and deletion requests (the page says it is still to
be added); decide how long orders, payments and approved couriers' photos are kept (the page says there is no
automatic deletion yet); confirm whether to keep loading fonts from Google Fonts (it sees visitors' network addresses)
or host the fonts ourselves; and write terms of use if they want them, since the sign-in page no longer mentions terms.

## 6. Demo data

| Setting | Now | What it controls | Needs |
|---|---|---|---|
| `demo.json` | Demo people, restaurants, dishes, commissions of 15% and 12% | Only the seeded demo; no real customer sees it | Nothing. Keep it away from production |
