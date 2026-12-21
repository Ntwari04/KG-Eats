# End-to-end tests

Black-box tests that drive the four real sites over HTTP, the way a person's browser does. They sit beside the unit and
page tests in `backend_lab` and never touch your own database: each run creates a throwaway Postgres database, starts
`run_sites.py` on a free block of ports against it, and drops the database at the end.

## Run them

They need a local Postgres, the same one the other tests use (`KE_TEST_DATABASE_URL`). Without it they skip.

```powershell
$env:KE_TEST_DATABASE_URL = "postgresql+psycopg://postgres:<password>@127.0.0.1:54330/postgres"
.venv\Scripts\python.exe -m unittest discover -s backend_lab -p "test_e2e_*.py"
```

One file or one class: `-p test_e2e_customer.py`, or add `-k SignInTests`. `-k` is case sensitive. All four files together take
about four minutes; the sites are started once and shared by every file in the run.

## What is in them

| File | Covers |
|---|---|
| `test_e2e_customer.py` | Sign-in and sessions, home and discovery, restaurant and dish pages, cart, promo codes, checkout and the delivery area, simulated payment, tracking, cancelling, reordering, reviews, notifications |
| `test_e2e_restaurant_courier.py` | Restaurant sign-up and approval, the order board, menu and dish photos, courier application and approval, offers and the atomic claim, pickup and delivery, earnings, courier location and the tracking maps, notifications |
| `test_e2e_admin_security.py` | Admin access, courier and restaurant approval, promo codes, settings, payouts, live operations, the sign-in trail, review moderation, role isolation between the four sites, sessions, request safety (origin check, headers, junk paths and methods), NUL characters |
| `test_e2e_account.py` | The More menu: personal info and the text-message step-up, changing the phone number, saved addresses, rating and review, language, WhatsApp number, About us and the privacy notice, the wallet while it is "coming soon", favourites |

Every area has positive cases (the thing works, the right page and figures show) and negative ones (wrong role, wrong
owner, bad or hostile input, replays, limits, a missing step).

## How they are built

- `e2e_harness.py` starts and stops the sites, reads the sign-in codes the sites print in their log, gives each test an
  isolated `Browser` (its own cookie jar), and has helpers for the long flows (`delivered_order`, `approved_restaurant`,
  `create_dish`, `make_promo` and so on).
- The shared sites raise the three sign-in code limits so tests can sign the same numbers in again and again. A test of the
  real limit (five codes an hour) asks for `e2e_harness.strict()`, a second copy of the sites that keeps `config/auth.json` as it is.
- Payments are simulated (`--simulated-payments`, customer site only). No SMS is sent: the codes are printed by the sites.

## Flaws these tests found

Found and fixed (21 Dec 2026), each kept as a normal test:

1. **A NUL character (0x00) gave a plain 500** in eight places: the checkout landmark; `restaurant_id` and `item_id` on cart add;
   `restaurant_id` on a new dish and on the restaurant location form; a courier application's full name; a courier and a
   restaurant rejection reason. One cause (the database refuses the text), one fix: `app/nul_guard.py` turns that one database
   refusal into a 400 with plain words. Any other database error still shows as a 500.
2. **`/app/admin/sign-ins?before_id=abc`** showed a raw Python message; it now says to use a whole number.
3. **An email with a zero-width character (`a@b.c<U+200B>om`) or an empty domain part (`a@b..com`)** was accepted on the profile
   form; both are refused now (`app/profile.py`).
4. **A saved address label or landmark could hold a right-to-left override, a zero-width space** or a line separator; control
   and invisible formatting characters are refused now (`app/addresses.py`). Accents and ordinary punctuation still pass.

No flaw is recorded as an expected failure any more. If a new one is found, add it as an `expectedFailure` test named
`test_FLAW_...`; when the app is fixed it reports "unexpected success" and should become a normal test.

Smaller observations that have no test: the `Server: uvicorn` header is sent; commission input accepts `1e1` and `+5`;
the same-origin check ignores the scheme and lets a request with no `Origin` header through (the SameSite=lax cookie covers it).
