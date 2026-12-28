# Android and iOS: audit, compatibility report and plan (28 December 2026)

Status: **steps 1 to 4 approved and done on 28 December 2026** (section 5). Sections 1 to 4 describe the app before them.

## 1. What exists

Project: `C:\KATU-LINK\KG-Eats`. The other Flutter projects in the workspace (`Finpilot/mobile`, `flutter-standard/template`)
are not Kigali Eats.

| Part | Technology | Runs on iPhone today |
|---|---|---|
| Customer, restaurant and admin | Web pages rendered by the server (`app/web`), installable where the browser allows | Yes, in Safari (not tested on a real iPhone) |
| Courier site | Web pages, same server | Yes, in Safari; location stops when the screen locks |
| Courier companion app | Flutter (`courier_app/`, about 1,450 lines in `lib/`) | No: never built |
| Backend | Python, FastAPI, Postgres (hosted on Supabase for this copy) | Not a phone concern |

**There is no Flutter app for customers, restaurants or admins.** One Flutter codebase can cover Android and iPhone
for couriers only, unless new apps are written.

Courier app: Riverpod, GoRouter, `http` to the server's JSON API (bearer token), token in Keystore/Keychain,
`geolocator` for sharing while online, and the courier website in a web view for offers, deliveries, pickup and delivery
codes, earnings and profile.

Not in the app: Supabase SDK, SQLite or offline storage, realtime subscriptions, push notifications, payment SDK,
deep links, camera code. The app holds no database or provider credentials. Row level security is on every table and
the phone never talks to the database.

## 2. Checks run on Windows

| Check | Result |
|---|---|
| `flutter analyze` (Flutter 3.44.4) | No issues |
| `flutter test` | 27 passed |
| `flutter build apk --debug` | Built |
| `flutter build appbundle --release` (placeholder address) | Built, 49 MB, **signed with debug keys** |
| iOS build | Not possible on Windows |

Both Android builds first failed with "Unable to establish loopback connection" from Java in the shell used for the
audit. Setting `JAVA_TOOL_OPTIONS=-Djdk.net.unixdomain.tmpdir=<a short folder>` for that shell fixed it. No project
file was changed.

Customer, cart, checkout and order tests belong to the Python suite (`backend_lab`, 2,355 passed on 27 December 2026).

## 3. Compatibility report

All findings come from reading the code and plugin sources. None was tried on a phone.

### Problems that exist on Android today

| # | Finding | Effect |
|---|---|---|
| A1 | The web view sets no file selector (`site_screen.dart`) | A courier applicant cannot attach ID photos inside the app |
| A2 | The release build uses the debug signing key | Google Play rejects it |

### iPhone problems to fix

| # | Finding | Effect |
|---|---|---|
| I1 | No `NSCameraUsageDescription` in `Info.plist`, while the apply form accepts images | Choosing "Take Photo" would close the app |
| I2 | Every location fix is sent (`shift_controller.dart`); only Android limits fixes to one per 15 seconds | On iPhone, many requests while moving, using battery and data |
| I3 | The 5-second repeat timer may be suspended by iOS when the courier stands still | The admin map may show "location paused" |
| I4 | Edge swipe back is off in the web view screen | Does not behave like an iPhone app |
| I5 | App icon is the default Flutter logo; launch screen is the template | App Review would reject it |
| I6 | iPad and landscape are enabled | They would have to be designed and reviewed too |
| I7 | No signing team, no `codemagic.yaml` | No build or TestFlight |

Already fine: location usage texts and background mode are present; Navigate uses Apple Maps on iPhone; the tightest
plugin minimum is iOS 13.0, which matches the project; the token uses the Keychain.

### App Store risks (business decisions, not only code)

- **Reviewer sign-in:** sign-in is by SMS only. Apple's reviewers need a working test account, which needs a
  deliberate server feature and a live server.
- **Account deletion:** applying as a courier creates an account and there is no way to delete it. Apple requires one.
- **Web-view apps** can be rejected as too thin. The background location and online switch help, but approval is
  not certain.
- **No push:** new-order alerts do not reach a courier whose app is in the background.
- **Privacy:** the privacy page needs company contacts, and App Store privacy answers must cover location and ID photos.

## 4. Migration plan

| Step | Work | Needs from you |
|---|---|---|
| 1 | Fix A1, I1, I2, I4, I6 with tests; keep the design | Approval |
| 2 | Company icon and launch screen in the existing colours (I5) | Approve the artwork |
| 3 | `codemagic.yaml`: analyze, test, unsigned iOS build | A Codemagic account connected to the GitHub repository |
| 4 | Android release signing from a keystore kept outside the repository | You create and keep the keystore |
| 5 | Apple signing and TestFlight | Apple Developer Program membership (paid, yearly), an App Store Connect API key entered in Codemagic |
| 6 | Test on a real iPhone and Android phone, above all I3 | Phones, and a server with HTTPS |
| 7 | Account deletion and reviewer account | Your decision; server changes |

Steps 1 to 4 need no Apple account. The bundle identifier is `rw.kigalieats.kigaliEatsCourier` (Android uses
`rw.kigalieats.kigali_eats_courier`); confirm both before the first upload, because they cannot be changed afterwards.

Out of scope unless you ask: new Flutter apps for customers, restaurants or admins. That would be new development, not
a migration, and the web pages already work on iPhone.

## 5. Steps 1 to 4, done

- A1: the web view now opens the Android picker for photo fields (`MainActivity.kt`, `file_chooser.dart`). No new plugin.
  It chooses existing images; a courier takes the selfie with the camera app first if the picker offers no camera.
- I1, I6: camera usage text added; portrait, iPhone only.
- I2: one position per 15 seconds on both platforms. After a failed send the next try waits the same interval.
- I4: swipe back leaves the site screen from its first page; inside the site it goes back a page.
- A2, step 4: release builds use `android/key.properties` when it exists. Tried with a temporary key, then deleted.
- I5: iPhone icon and launch screen use the Android app's lime mark on Soft Cloud.
- I7, step 3: `codemagic.yaml` builds an unsigned iPhone app (first successful run below).
- `webview_flutter_android` and `webview_flutter_wkwebview` are now named in `pubspec.yaml`; both were already
  installed as parts of `webview_flutter`.

Checks: `flutter analyze` clean, 41 tests passed, debug APK and release bundle built. Nothing was tried on a phone.

Still open: I3, TestFlight signing, account deletion, a reviewer sign-in, push alerts.

The first Codemagic build (28 December 2026) passed analyze and test, then stopped: current Xcode builds for iOS 15
and later only, and the project targeted 13.0. The target is now 15.0, so iPhones on iOS 13 or 14 are not supported.

With iOS 15 (commit `7992779`) the Codemagic workflow passed on 28 December 2026: analyze, test, unsigned iPhone build
and zip. This shows the app compiles for iOS. It has not been installed or run on an iPhone.
