# Connecting Kigali Eats to Supabase

The app needs only a Postgres connection string in `KE_DATABASE_URL`. Supabase is Postgres, so nothing in the code
changes. Migrations stay with Alembic (`migrations/versions/`); Supabase's own migration folder is not used, so leave
the GitHub integration's "Deploy to production" switch off.

Not tested against a real Supabase project yet. Try it on a new, empty project first, never on one with data you need.

## 1. Pick the right connection string (Supabase dashboard, Connect)

- Use the **Direct connection** (port 5432) or the **Session pooler** (port 5432). Both work.
- Do **not** use the Transaction pooler (port 6543): the Postgres driver here (psycopg 3) uses prepared statements,
  which that mode does not support.
- Write it as `postgresql+psycopg://postgres:PASSWORD@HOST:5432/postgres?sslmode=require`. Supabase gives the
  prefix as `postgresql://`; add `+psycopg` after `postgresql`.

## 2. Keep the secrets out of the repo and out of chat

The database password and the `KE_AUTH_SECRET` belong in your own environment, never in a file that is committed and
never pasted into a chat. In PowerShell, this reads the password without showing or saving it:

```powershell
$pw = Read-Host "Supabase database password" -AsSecureString
$env:KE_DATABASE_URL = "postgresql+psycopg://postgres:" + [uri]::EscapeDataString([System.Net.NetworkCredential]::new('', $pw).Password) + "@HOST:5432/postgres?sslmode=require"
$b = [byte[]]::new(32); [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
$env:KE_AUTH_SECRET = [BitConverter]::ToString($b).Replace('-','').ToLower()   # 64 hex characters (at least 32 are required)
```

Replace `HOST` with the host from the dashboard (`db.<project>.supabase.co`, or the pooler host). Keep the same
`KE_AUTH_SECRET` between restarts, or everybody is signed out.

Things that went wrong the first time, so they need not go wrong again:
- **Type only the password at the hidden prompt.** The text in quotes after `Read-Host` is just a label, and anything
  typed there is shown on screen.
- **`[uri]::EscapeDataString(...)` is needed** when the password has characters such as `@`, `#`, `/` or `:`. Without it
  an `@` splits the string in the wrong place, and the error is "failed to resolve host" with the end of the password in
  it. Even so, prefer a password of letters and digits only.
- **The direct host needs IPv6.** If it says "connection timeout expired", use the **Session pooler** instead. Its user
  name is `postgres.<project reference>`, and its host depends on your project's region and cluster (for example
  `aws-1-eu-central-2.pooler.supabase.com`): copy it from the Connect screen, because a neighbouring region answers
  "tenant or user not found".
- A free project that has been idle may be **paused**; restore it on the dashboard first.

## 3. Create the tables

```powershell
.venv\Scripts\python.exe -m alembic upgrade head
```

This applies every migration (currently 0001 to 0023) to the Supabase database. 0023 adds `courier_positions`, the live courier
location (one row per courier, with row security on like every other table). Do not run `run_demo.py` against it: that script drops
and recreates its own local database, and it only talks to the local Docker container.

## 4. Row security (done by migration 0021)

Supabase exposes every table in the `public` schema through a REST API that anyone holding the project's public
`anon` key can call. Migration 0021 switches row security on for every table, with no policies, so that API returns
nothing. The app connects as the `postgres` role, which row security does not apply to, so the app is unchanged.
There is nothing extra to run: step 3 already did it. Check in the SQL editor if you like:

```sql
SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'r' AND NOT c.relrowsecurity;  -- should return no rows
```

A later migration that adds a table must lock it too (`ALTER TABLE ... ENABLE ROW LEVEL SECURITY`).
`backend_lab/test_migrations.py` fails until it does. The tables hold phone numbers, sign-in records and courier ID photos.

## 5. Run the app on it (this computer only)

`run_supabase.py` starts the app on the database in `KE_DATABASE_URL`. It never resets or deletes anything, it
refuses to start if the database is not fully migrated, and it listens on 127.0.0.1 only, so nobody else can reach it.
With `KE_DATABASE_URL` and `KE_AUTH_SECRET` set in the window (see step 2; keep the same secret between restarts, or
everybody is signed out):

```powershell
.venv\Scripts\python.exe run_supabase.py --admin 0788123456 --load-demo --simulated-payments
```

- `--admin PHONE` makes your own number an admin. Needed on the first run. It refuses if that number already has a
  customer, restaurant or courier account, instead of quietly promoting it.
- `--load-demo` adds the demo restaurants, dishes and accounts, with **your** number as the admin in place of the fake
  demo admin. Safe to repeat: it adds only what is missing. The demo accounts use made-up phone numbers, so delete the
  demo data before real people use the database.
- `--simulated-payments` lets a signed-in customer mark their own order as paid, so you can try ordering. Leave it out
  anywhere anyone else could reach the app. Without it, an order cannot be paid until a real provider exists.
- Sign-in codes are printed in the terminal, unless `KE_SMS_PROVIDER` is set (then they go by SMS).
- `--port 8001` picks another port.

Open http://127.0.0.1:8000/app/sign-in, enter your own number and use the code printed in the terminal.

### Everything with one command: `start`

Once your settings are in a `.env` file, one command brings the database up to date and starts all four sites:

```powershell
copy .env.example .env      # once; then fill in KE_DATABASE_URL and KE_AUTH_SECRET in .env
.\start                     # every day (in cmd.exe just: start; or double-click start.cmd)
```

- **`.env`** sits in the project folder and stays on this computer: it is in `.gitignore`, so it is never committed.
  The sites read it for any setting your terminal does not already set (the terminal wins), and never print its values.
  `.env.example` lists the settings.
- **`start.cmd`** runs `run_sites.py --migrate --simulated-payments`. `--migrate` applies any new migrations first (the
  same as `alembic upgrade head`); if the database cannot be reached it stops with the reason, before any site starts.
  Leave out `--simulated-payments` (run `run_sites.py` yourself) anywhere anyone else could reach the sites.
- **Options are passed on:** on the first run, `.\start --admin 0788123456 --load-demo`; `.\start --base-port 9000`
  moves the ports.

### One site per audience (customer, restaurant, courier, admin)

`run_sites.py` runs the four sites side by side, each its own server on its own port, all on the same database:

```powershell
.venv\Scripts\python.exe run_sites.py --admin 0788123456 --load-demo --simulated-payments
```

| Site | Address | Who signs in |
|---|---|---|
| customer | http://127.0.0.1:8010/app/sign-in | customers (a new number becomes a customer) |
| restaurant | http://127.0.0.1:8011/app/sign-in | restaurant owners |
| courier | http://127.0.0.1:8012/app/sign-in | couriers, and customers who want to apply |
| admin | http://127.0.0.1:8013/app/sign-in | admins |

- **Why separate:** each site serves only its own audience's pages and API routes. The admin screens do not exist on
  the customer site (a plain "That page is on another Kigali Eats site" 404), and the other way round. Each site also
  keeps its sign-in in its own cookie (`ke_session_customer`, `ke_session_admin` and so on). A browser shares cookies
  between ports on one host, so before this, signing in on one port signed you out of the next. Now you can be an
  admin, a restaurant, a courier and a customer in four tabs at once.
- **Order of starting:** the admin site starts first, alone, because only it makes the first admin (`--admin`) and
  loads the demo (`--load-demo`). The others start when it answers. Only the admin site runs the payment sweep, and
  only the customer site gets `--simulated-payments`. Ctrl+C once stops all four. Each line printed is marked with its
  site's name. `--base-port 9000` moves all four ports.
- **Signing in on the wrong site:** a code for a number whose account belongs on another site is checked, then refused
  with "This account cannot sign in here. Use the Kigali Eats site for your account type.", and the session is ended
  at once. The restaurant and admin sites never make accounts and never send a text to a number that is not one of
  theirs: a stranger sees the same code page and a wrong-code answer, so they learn nothing about who has an account.
- **One site alone:** `run_supabase.py --surface courier --port 8012` (customer, restaurant, courier or admin). With no
  `--surface` the app serves every screen on one port, as before, and keeps the old `ke_session` cookie.
- **On a real server:** start one server per site with `KE_SURFACE=customer` (and so on), all on the same
  `KE_DATABASE_URL`, each behind its own address such as `admin.example.com`. Run the payment sweep in exactly one
  of them, or from a scheduler, and give the others `KE_SWEEP_EVERY=0`. Keep the admin site off the public internet if
  you can (a VPN or an address allow-list in front of it).

## 6. Known limits

- Real sign-in needs SMS. Without `KE_SMS_PROVIDER` the app uses a sender that shows codes nowhere, so nobody can
  sign in. See "SMS sign-in codes" below.
- Payments run on the simulated provider only. Never set `KE_SIMULATED_PAYMENTS` on a copy that real people can reach.
- Courier photos are stored in the database, so they count against the Supabase plan's storage and backups.

## SMS sign-in codes (Africa's Talking)

The app sends codes through Africa's Talking when these are set in the same terminal window, next to
`KE_DATABASE_URL`. Type the key yourself, as for the database password: never paste it into the repo or into chat.

```powershell
$env:KE_SMS_PROVIDER = "africastalking"
$env:KE_AT_USERNAME = "sandbox"
$env:KE_AT_API_KEY = (Read-Host "Africa's Talking API key")
$env:KE_AT_SANDBOX = "on"
```

Start with the sandbox (`KE_AT_USERNAME` is `sandbox`, `KE_AT_SANDBOX` is `on`): no real SMS is sent, and the message
appears in the simulator in your Africa's Talking dashboard. For real SMS use your live username, the live key and
`KE_AT_SANDBOX=off`. Optional: `KE_AT_SENDER_ID` (up to 11 letters or digits, if one is approved for your account) and
`KE_AT_TIMEOUT` (seconds, 1 to 120). Details in `app/sms.py`.

If a send fails, the visitor sees "The code could not be sent." (HTTP 503 on the API) and no code is kept, so a
failure does not use up one of the five hourly requests. A wrong or half-set setting stops the server from starting.
Each SMS costs money and sends the phone number and code to Africa's Talking, so name them in the privacy notice
before real customers use the app. Not tested against the real service yet: try the sandbox first.

### Trying the sandbox on your own computer

With the four variables set (and the Docker database running), `run_demo.py` uses the real SMS sender instead of
printing the codes. Open the Africa's Talking sandbox's SMS simulator, launch a handset with a demo phone number such
as +250788000002, sign in with that number, and read the code in the simulator. Nothing is printed in the terminal.
