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

### Trying it on your own iPhone with Sideloadly

No TestFlight or Apple Developer membership is needed for your own phone. "Customer app, iPhone test file (.ipa)"
makes an unsigned `.ipa`; Sideloadly signs it with a free Apple ID and installs it over USB.

1. Give the phone an `https` address for the customer site (port 8010 on your PC):
   `cloudflared tunnel --url http://localhost:8010`. Anyone with the address can reach the site while it runs, so use
   demo data only, and stop it with Ctrl+C.
2. In Codemagic, add `KE_SITE_URL` with that address to a variable group named `customer`, and make sure the
   `firebase` group exists (`../courier_app/README.md`). Start the `.ipa` workflow.
3. Install the downloaded `.ipa` as the courier README describes.

The app stops opening after 7 days until you install it again, a free Apple ID allows 3 sideloaded apps at a time, and
notifications do not arrive. Other people's phones, and the App Store, need the Apple Developer membership.

## Not done yet

- Not yet tried on a real phone.
## Order notifications

The app registers with Firebase after sign-in and the server sends order updates to it.

- **Android:** put `google-services.json` in `android/app/` (Firebase console, project settings).
- **Server:** set `KE_FIREBASE_KEY_FILE` to the path of the service account key. Keep that file out of the
  repository. Apply migration 0038.
- **iPhone:** not switched on yet. It needs an Apple Developer membership: an Apple push key uploaded to
  Firebase, the Push Notifications capability, and `GoogleService-Info.plist` added to the Xcode project.
