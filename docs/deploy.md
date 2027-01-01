# Putting Kigali Eats online

One Linux server runs everything except the database: Caddy (HTTPS), the four sites and the road router. The database
stays on Supabase (docs/supabase.md). The files are in `deploy/` and the `Dockerfile` at the top of the repo.

```
internet ──443──> Caddy ──> customer    kigalieats.rw
                        ├─> restaurant  restaurant.kigalieats.rw
                        ├─> courier     courier.kigalieats.rw
                        └─> admin       admin.kigalieats.rw   (only from ADMIN_ALLOWED_IPS)
                 sites ──> osrm (road distances, Rwanda map)        sites ──> Supabase Postgres
```

Only Caddy is reachable from outside. The sites and the router listen on a private Docker network.

## What you need first

| What | Notes |
|---|---|
| A server | Ubuntu 24.04, 2 vCPU, 4 GB memory, 40 GB disk (Hetzner CX22, DigitalOcean 4 GB or similar). Preparing the Rwanda map needs about 1 GB of memory for a few minutes. Choose a region close to your Supabase project. |
| A domain | Any registrar. You add five DNS records (below). |
| Supabase | The connection string from docs/supabase.md section 1, with `+psycopg` after `postgresql`. |
| Africa's Talking | A live account, its username and API key, and ideally a registered sender ID. Without SMS nobody can sign in. |

## Step by step

1. **DNS.** At your registrar, add an `A` record pointing at the server's IP address for each of: the domain itself,
   `www`, `restaurant`, `courier` and `admin`. Wait until `ping restaurant.yourdomain` answers with that address.
2. **Docker.** On the server: `curl -fsSL https://get.docker.com | sh`, then log out and in again.
3. **Firewall.** Allow only SSH (22), HTTP (80) and HTTPS (443):
   `ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw enable`.
4. **The code.** `git clone https://github.com/Ntwari04/KG-Eats.git && cd KG-Eats/deploy`
5. **Settings.** `cp .env.example .env`, then edit `.env`:
   - `DOMAIN`, `ACME_EMAIL`, and `ADMIN_ALLOWED_IPS` (your office or VPN address; leave it open only if you must).
   - `KE_DATABASE_URL` from Supabase.
   - `KE_AUTH_SECRET`: run `python3 -c "import secrets; print(secrets.token_hex(32))"` and paste the result. Keep it
     the same forever: changing it signs everybody out.
   - The Africa's Talking settings.
   Then `chmod 600 .env`. Never commit it (it is in `.gitignore`).
6. **Start.** `docker compose up -d --build`. The first start takes a few minutes: it builds the app, brings the
   database up to date (`migrate`), downloads the Rwanda map and prepares it for the router (`osrm-map`,
   `osrm-prepare`), then starts the router, the four sites and Caddy. Caddy fetches the HTTPS certificates itself.
7. **The first admin.** `docker compose run --rm admin python deploy/make_admin.py 0788123456` with your own number.
   It refuses a number that already has another kind of account.
8. **Check.** Open `https://admin.yourdomain/app/sign-in`, sign in with the code sent by SMS, and look at Live
   operations: "Payment sweep: running" and "Road distances: on, and the router answers" should both be green.
   `docker compose ps` should show every service `running` (or `exited (0)` for the three one-off steps).

## Day to day

| Task | Command (in `deploy/`) |
|---|---|
| See what is running | `docker compose ps` |
| Read a site's log | `docker compose logs -f --tail 100 customer` (JSON lines, no personal data) |
| Update to the latest code | `git pull && docker compose up -d --build` (migrations run first, automatically) |
| Restart one site | `docker compose restart courier` |
| Refresh the road map (monthly is plenty) | `docker compose run --rm --entrypoint sh osrm-map -c 'rm -f /data/*'` then `docker compose up -d --force-recreate osrm-map osrm-prepare osrm` |
| Turn on photo virus scanning | uncomment `KE_CLAMD=clamav:3310` in `.env`, then `docker compose --profile scan up -d` (about 1.5 GB more memory) |
| Stop everything | `docker compose down` (keeps certificates and the map; never add `-v` unless you mean to delete them) |

## How the pieces behave

- **HTTPS.** Caddy ends HTTPS and tells the sites so (`X-Forwarded-Proto`). The sites then mark sign-in cookies
  `Secure` and send `Strict-Transport-Security`. Courier location sharing works only over HTTPS, so this is what turns
  the live courier map on for real phones.
- **One payment sweep.** Only the admin site runs it (the other three have `KE_SWEEP_EVERY=0`). If the admin site is
  down, unpaid payments are not timed out until it is back; the board says so.
- **Road distances.** Fees and courier pay use the road distance from OSRM plus `delivery.json` `road_margin_bps`
  (0 to start). If the router is down or finds no road, that quote uses the straight line plus `safety_margin_bps`
  (30%), so ordering never stops; each order records which one priced it (`orders.distance_method`), and the admin
  board shows a red warning while the router is not answering.
- **Sign-in trail.** `KE_FORWARDED_HOPS=1` makes the trail record the visitor's address as Caddy saw it.

## Watching the sites

Each site answers `GET /health`:

| Answer | Meaning |
|---|---|
| `200 {"status": "ok", "database": "ok"}` | The site is up and reaches the database. The admin site adds `"sweep": "running"` (or `"never"` just after a first start, or `"failing"` if its last round hit an error; the board shows which). |
| `503 {"status": "down", "database": "unreachable"}` | The site is up but cannot reach Supabase: nobody can sign in or order. |
| `503 {..., "sweep": "stale"}` (admin only) | The payment sweep has gone quiet (`config/operations.json` `sweep_stale_minutes`): unpaid payments stay pending until it runs. Restart the admin site. |
| no answer, or `502` from Caddy | The site or the whole server is down. |

Docker uses the same check: `docker compose ps` shows a site as `unhealthy` while it answers 503. The admin site is
closed to addresses outside `ADMIN_ALLOWED_IPS`, except `/health`, so an outside checker can watch it too.

1. **An uptime service (do this first).** Free plans of UptimeRobot (50 monitors, every 5 minutes) or Better Stack
   are enough. Add one HTTP(S) monitor for each address, alerting when the answer is not 200:
   - `https://yourdomain/health`
   - `https://restaurant.yourdomain/health`
   - `https://courier.yourdomain/health`
   - `https://admin.yourdomain/health`

   Send alerts to at least two people (email, plus the service's phone app or SMS if your plan has it).
2. **The GitHub backup.** `.github/workflows/uptime.yml` asks the same four addresses every 10 minutes and fails the
   run when one does not answer 200; GitHub then emails the person who last changed that file's schedule. Turn it on
   by adding a repository variable `KE_UPTIME_DOMAIN` with your domain (Settings > Secrets and variables > Actions >
   Variables). Until then it does nothing. GitHub may start these runs late at busy times and pauses them after 60
   days without a commit, so it is a backup, not the main alarm. Run it by hand from the Actions tab to test it.

## Phone notifications (web push)

The in-app inbox works without any setup. To also send notes to a locked phone, make a key pair once and add it to
`deploy/.env`:

```
docker compose run --rm customer python -m app.push
```

Copy the three `KE_VAPID_*` lines it prints into `deploy/.env` (set the subject to a mailbox you read), then
`docker compose up -d`. Keep the private key secret and never change it: a new key pair silently ends every phone's
subscription, and people would have to switch notifications on again. People switch it on from their inbox page
(the bell). Android Chrome works straight away; an iPhone needs iOS 16.4 or later and the site added to the home
screen first.

## Notifications in the phone apps (Firebase)

The Android apps receive order notifications once the server has the Firebase service account key (Firebase console,
project settings, Service accounts). Copy the key to the server as `deploy/firebase-key.json`, readable only by the
account that runs Docker, and never commit it. Then add `deploy/compose.override.yaml`:

```yaml
x-firebase: &firebase
  volumes: ["./firebase-key.json:/run/firebase-key.json:ro"]
services:
  customer: *firebase
  restaurant: *firebase
  courier: *firebase
  admin: *firebase
```

Set `KE_FIREBASE_KEY_FILE=/run/firebase-key.json` in `deploy/.env` and run `docker compose up -d`. All four sites need
it: whichever sends a note must be able to reach the phone. iPhone notifications also need an Apple push key.

## Sign-in for app store reviewers

Apple and Google try the apps before publishing them, and their reviewers cannot receive our SMS. While a review is on,
one or two numbers can sign in with a fixed code instead.

1. Pick two Rwandan-format numbers that nobody real uses: one for the customer app, one for the courier app.
2. In `deploy/.env`, set `KE_REVIEW_PHONES=` to those numbers (comma-separated) and `KE_REVIEW_CODE=` to 6 random
   digits, for example from `python -c "import secrets; print(f'{secrets.randbelow(10**6):06d}')"`. Never commit them.
3. Run `docker compose up -d`.
4. For the courier app, sign in with the second number yourself, send the courier application with made-up details, and
   approve it on the admin site.
5. Put the number and code in the store's review notes (App Store Connect: *App Review Information*; Play Console:
   *App access*).
6. After approval, remove both lines and run `docker compose up -d` again.

No SMS is sent to these numbers. It never works for an admin or restaurant account, and after about 20 wrong codes in a
day no new code is given. Anyone who learns the code can use those accounts, so keep nothing real in them.

## The courier app on a phone

The courier site installs like an app: in Chrome on Android, open `https://courier.<your domain>`, sign in, then
choose *Add to home screen* (or *Install app*). It opens full screen from its own icon. While a courier shares their
location for a delivery the page asks the phone to keep the screen on; a browser still cannot send a location with the
app closed or the phone locked, so the maps show such a courier as *location paused* after a minute.

## Not covered yet

- **Real payments.** The app still has only the simulated payment provider, and production never switches on the demo
  "mark as paid" button. Until MTN MoMo or Airtel Money is connected, orders on this server cannot be paid.
- **Backups.** Supabase backs up the database (check your plan's retention). The server itself holds nothing that
  cannot be rebuilt, except the certificates, which Caddy fetches again if lost.
- **Paging at night.** The checks below send email (and, with UptimeRobot's app, a phone notification). Nobody is on
  call yet: decide who answers an alert out of hours.
