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

### iPhone builds on Codemagic

`codemagic.yaml` in the repository root has one workflow. It analyzes, tests and builds for iPhone **without
signing**, so it needs no Apple account but its output cannot be installed. Connect the GitHub repository at
codemagic.io and start "Courier app, iPhone check". TestFlight needs an Apple Developer membership and an App Store
Connect API key added in the Codemagic dashboard; that workflow is not written yet.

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
