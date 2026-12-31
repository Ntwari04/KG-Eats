# Apps plan

Agreed on 28 December 2026. Steps 1 to 3 are built.

## Who gets what

| Who | What | State |
|---|---|---|
| Customers | Kigali Eats app (Android, iPhone) | built 31 December 2026 (`customer_app/`); Android builds, not tried on a phone or iPhone |
| Couriers | Kigali Eats Courier app (`courier_app/`) | built; not yet tried as an installed app on an iPhone |
| Restaurants | Web app: the restaurant site, added to the home screen | installable since 28 December 2026; not tried on a phone |
| Admins | Website | built |

Two separate apps from shared code. Background location stays in the courier app only.

## Step 1: restaurant web app (done)

Restaurant pages link a manifest (`/app/restaurant/manifest.webmanifest`), so "Add to Home Screen" (iPhone: Safari's
Share menu; Android: Chrome's menu) opens the site full screen. It needs an `https` address. Order alerts while it is
closed are not part of this step.

## Step 2: shared code (done: `mobile_shared/`)

Move what both apps need (theme, API client, token storage, sign-in screens, web view screen) out of `courier_app/`
into a shared Flutter package. The courier app's tests must pass before and after.

## Step 3: customer app (built)

A new Flutter project that shows the existing customer site, with the current design. It needs:

- native sign-in with the same phone and code;
- location permission for "use my location" and the address map (when in use only, never in the background);
- links out of the site (WhatsApp support, maps) opened in their own apps;
- the Kigali Eats icon and launch screen;
- its own Codemagic builds and Android signing.

A new customer signing in through the app gets the website's "Tell us about you" screen (31 Dec 2026).

## Step 4: before the app stores

- **Account deletion**, needed by both stores. Built for customers on 30 Dec 2026 (More, Personal info, Security); couriers ask staff.
- **A sign-in for store reviewers**, who cannot receive our SMS. Not built.
- **Native features beyond the website** (order notifications first). Apple may reject an app that is only a website.
  Push needs a Firebase project and an Apple push key.
  Built for Android on 31 Dec 2026 (project `kigali-eats-9e467`); iPhone waits for the Apple push key.
- A real server with HTTPS, working SMS, real payments and an Apple Developer membership.

## Not planned

Native restaurant or admin apps.
