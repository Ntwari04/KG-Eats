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

- A new customer who signs in through the app is not shown the "Tell us about you" screen; they can add details under More.
- Order notifications (the website's notifications do not work inside an app).
- Not yet tried on a real phone.
