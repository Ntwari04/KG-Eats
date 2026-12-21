/// Where the courier site is. Set it when building:
///   flutter build apk --dart-define=KE_COURIER_URL=https://courier.example.rw
/// The default suits a phone plugged in by USB with `adb reverse tcp:8012 tcp:8012` while run_sites.py runs.
const courierSiteUrl = String.fromEnvironment('KE_COURIER_URL', defaultValue: 'http://127.0.0.1:8012');

/// The courier site hides its own location sharing and install prompt when it sees this (app/web/routes.py).
const appAgentMark = 'KigaliEatsCourierApp/1.0';

/// How often a position is sent while online. The admin map calls a courier "location paused" after a minute.
const positionInterval = Duration(seconds: 15);

/// How often the app checks whether a still courier's position is due again.
const keepAliveTick = Duration(seconds: 5);

Uri siteUri(String path) {
  final base = Uri.parse(courierSiteUrl);
  return base.replace(path: path);
}
