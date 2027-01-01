# Kigali Eats courier app

A small Flutter app for couriers. Browsers stop sharing the location when the courier site is closed or the phone
locks. This app keeps sharing it **for as long as the courier is online**, with the screen off and the app in the
background.

What it does:

- **Sign in** with the phone number and the 6-digit text-message code (the same `/auth` API as the sites).
- **Go online / Go offline.** While online, the phone's position is sent to `POST /courier/position` every 15
  seconds. On Android this runs as a foreground service, so a "You are online" notification stays visible the whole
  time. Android requires that notification, and it tells the courier the location is being shared.
- **Deliveries, Earnings and Profile** open the existing courier site inside the app, already signed in. The site
  sees the app in the user agent (`KigaliEatsCourierApp/1.0`), so it hides its own "Share your location" box and
  install prompt. Call and Navigate open the phone's dialer and maps.

Sharing stops when the courier goes offline anywhere: in the app, on the courier site (the next position gets 409),
or when an admin suspends them. A token signed out on the site signs the app out too (401).

## Build

The app needs Flutter 3.41 or later and the Android SDK.

```sh
cd courier_app
flutter pub get
flutter test                      # unit and screen tests
flutter build apk --release --dart-define=KE_COURIER_URL=https://courier.your-domain.rw
```

`KE_COURIER_URL` is the courier site's address. Release builds must use `https`. Debug builds also allow plain
`http`, for a local server.

### Signing the Android release

Without a key, release builds are signed with debug keys and Google Play refuses them. Create a keystore once, keep
it and its password somewhere safe (losing it means you cannot update the app without Google's help), and never commit
it. In `courier_app/android`:

```powershell
keytool -genkeypair -v -keystore upload-keystore.jks -keyalg RSA -keysize 2048 -validity 10000 -alias upload
```

Then create `courier_app/android/key.properties` (git ignores it, and `*.jks`):

```properties
storeFile=upload-keystore.jks
storePassword=your password
keyAlias=upload
keyPassword=your password
```

### Trying it on your own iPhone, without the Apple Developer Program

The workflow "Courier app, iPhone test file (.ipa)" makes an unsigned `.ipa`. A sideloading tool on your PC, such as
Sideloadly, signs it with a free Apple ID and installs it over USB. The install stops working after 7 days. The tool
receives your Apple ID password, so use a spare Apple ID. This route has not been tried yet.

1. Give the phone an `https` address for the courier site. For a test from your PC, with the courier site on port 8012:
   `cloudflared tunnel --url http://localhost:8012`. It prints a `trycloudflare.com` address. While it runs, anyone
   with the address can reach that site, so use demo data only, and stop it with Ctrl+C afterwards.
2. In Codemagic, open the app's **Environment variables**, add `KE_COURIER_URL` with that address to a group named
   `courier`, and start the `.ipa` workflow. A new tunnel has a new address, so it needs a new value and a new build.
3. Download the `.ipa`, install it with the sideloading tool, then on the iPhone turn on
   **Settings > Privacy & Security > Developer Mode** and trust your Apple ID under
   **Settings > General > VPN & Device Management**.

### iPhone builds on Codemagic

`codemagic.yaml` in the repository root has a check and an `.ipa` workflow for each app. The check workflow analyzes, tests and builds for iPhone **without
signing**, so it needs no Apple account but its output cannot be installed. Connect the GitHub repository at
codemagic.io and start "Courier app, iPhone check". For your own iPhone, Sideloadly and the `.ipa` workflow are enough (above). Giving the app to
other people needs an Apple Developer membership.

**Firebase files.** The repository is public, so every iPhone build (courier and customer) takes its
`GoogleService-Info.plist` from a Codemagic variable. In the app's **Environment variables**, add both to a group named
`firebase` and mark them secret. **The group must exist, or the builds do not start.**

| Variable | Value: base64 of |
|---|---|
| `FIREBASE_COURIER_PLIST_BASE64` | `courier_app/ios/Runner/GoogleService-Info.plist` |
| `FIREBASE_CUSTOMER_PLIST_BASE64` | `customer_app/ios/Runner/GoogleService-Info.plist` |

This copies one to the clipboard without showing it (PowerShell, in the repository root):

```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes("$PWD\courier_app\ios\Runner\GoogleService-Info.plist")) | Set-Clipboard
```

A build without a value still works, with no phone notifications. iPhones receive none anyway until there is an Apple
push key. Codemagic builds no Android app; Android builds made on a PC that holds `google-services.json` have them.

## Try it against your local sites

1. Start the sites: `.\start` (the courier site is on port 8012).
2. Plug in the phone with USB debugging on, or start an emulator, then forward the port:
   `adb reverse tcp:8012 tcp:8012`
3. Run the app: `flutter run` (its default address is `http://127.0.0.1:8012`).

## Permissions

- **Android:** precise location and "while using the app" permission only. Background location is not requested:
  the foreground service keeps sharing after the app leaves the screen. The app also asks to show notifications
  (Android 13 and later).
- **iPhone:** the project carries the location and camera usage texts and the `location` background mode, and is
  portrait, iPhone only. The unsigned Codemagic build passed on 28 December 2026. It has not been installed or tried on an iPhone, which
  needs an Apple developer account. iOS 15 or later.

## Limits

- If the courier **force-stops** the app, or swipes it away on some phones, sharing stops. The admin map then shows
  "location paused" after a minute. Opening the app again resumes sharing at once, with no tap, while the courier
  is still online.
- Some Android makers (Tecno, Infinix, Xiaomi and others) close background apps to save battery. On those phones
  the courier may need to set battery use for Kigali Eats to "No restrictions" in the phone settings.

## Layout

```
lib/
  main.dart                 app entry
  app/theme.dart            design tokens (indigo, lime, cloud, ink; Plus Jakarta Sans)
  app/router.dart           GoRouter: sign-in until there is a session, then home and the site
  app/providers.dart        API, token store, location source and clock, swappable in tests
  core/api.dart             the courier API client
  core/token_store.dart     the sign-in token, encrypted on the phone
  features/auth/            sign-in, code and session
  features/shift/           online switch, background location, home screen
  features/site/            the courier site in a web view
assets/fonts/               Plus Jakarta Sans (SIL Open Font License, OFL.txt)
```
## Order notifications

Tapping one opens its page of the courier site (a new delivery opens Deliveries).

The app registers with Firebase after sign-in and the server sends order updates to it.

- **Android:** put `google-services.json` in `android/app/` (Firebase console, project settings).
- **Server:** set `KE_FIREBASE_KEY_FILE` to the path of the service account key. Keep that file out of the
  repository. Apply migration 0038.
- **iPhone:** not switched on yet. It needs an Apple Developer membership: an Apple push key uploaded to
  Firebase, the Push Notifications capability, and `GoogleService-Info.plist` added to the Xcode project.
