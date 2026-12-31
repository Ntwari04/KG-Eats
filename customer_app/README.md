# Kigali Eats (customer app)

The customer site inside an Android and iPhone app, with sign-in by phone number and code in the app.
Shared code with the courier app is in `../mobile_shared`.

## Run it on an Android phone over USB

1. Start the sites on the computer: `python run_sites.py` (the customer site is on port 8010).
2. `adb reverse tcp:8010 tcp:8010`
3. In this folder: `flutter run`

## Build for real use

    flutter build appbundle --dart-define=KE_SITE_URL=https://your-customer-site

Android release signing works as in `../courier_app/README.md`: `android/key.properties` names your keystore.
iPhone builds run on Codemagic (`../codemagic.yaml`).

## Not done yet

- Order notifications (the website's notifications do not work inside an app).
- Not yet tried on a real phone.
## Order notifications

The app registers with Firebase after sign-in and the server sends order updates to it.

- **Android:** put `google-services.json` in `android/app/` (Firebase console, project settings).
- **Server:** set `KE_FIREBASE_KEY_FILE` to the path of the service account key. Keep that file out of the
  repository. Apply migration 0038.
- **iPhone:** not switched on yet. It needs an Apple Developer membership: an Apple push key uploaded to
  Firebase, the Push Notifications capability, and `GoogleService-Info.plist` added to the Xcode project.
