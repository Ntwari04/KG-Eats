/// Where the customer site is. Set it when building:
///   flutter build apk --dart-define=KE_SITE_URL=https://eats.example.rw
/// The default suits a phone plugged in by USB with `adb reverse tcp:8010 tcp:8010` while run_sites.py runs.
const siteUrl = String.fromEnvironment('KE_SITE_URL', defaultValue: 'http://127.0.0.1:8010');

/// Added to the web view's user agent, so the server can tell the app from a browser.
const appAgentMark = 'KigaliEatsApp/1.0';
