import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/foundation.dart';

import 'api.dart';

/// Order notifications that reach a closed app. The server sends them (app/fcm.py) to the address registered here.
abstract class PhoneNotifications {
  /// Asks the person, the first time, whether to notify them. Returns this install's address, or null when they said
  /// no or the build has no Firebase settings.
  Future<String?> address();

  /// A new address, when the service replaces the old one.
  Stream<String> addressChanges();

  /// The page of each tapped notification, the one that opened the app included.
  Stream<String> links();
}

class FirebaseNotifications implements PhoneNotifications {
  static Future<bool>? _ready;

  // Without google-services.json (or, on iPhone, the plist and an Apple push key) the app works, just without these.
  Future<bool> _start() => _ready ??= () async {
        try {
          await Firebase.initializeApp();
          return true;
        } catch (_) {
          return false;
        }
      }();

  @override
  Future<String?> address() async {
    if (!await _start()) return null;
    try {
      final messaging = FirebaseMessaging.instance;
      final answer = await messaging.requestPermission();
      if (answer.authorizationStatus == AuthorizationStatus.denied) return null;
      // The token API is Firebase's default and what app/fcm.py sends to. Its replacement (installation ids) has to be
      // switched on in each app and on the server together.
      return await messaging.getToken(); // ignore: deprecated_member_use
    } catch (_) {
      return null;
    }
  }

  @override
  Stream<String> addressChanges() async* {
    if (await _start()) yield* FirebaseMessaging.instance.onTokenRefresh; // ignore: deprecated_member_use
  }

  @override
  Stream<String> links() async* {
    if (!await _start()) return;
    final opened = await FirebaseMessaging.instance.getInitialMessage();
    if (opened?.data['link'] case final String link) yield link;
    await for (final message in FirebaseMessaging.onMessageOpenedApp) {
      if (message.data['link'] case final String link) yield link;
    }
  }
}

// only a page of our own site: nothing with a host, a scheme, a query or ".."
final _page = RegExp(r'^/app/[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*$');

bool isAppPage(String link) => _page.hasMatch(link);

/// Tells the server where this phone is, for the session [api] is signed in with. Never gets in the person's way:
/// whatever goes wrong, the app carries on and tries again at its next start.
Future<void> registerPhone(KeApi api, PhoneNotifications phone) async {
  try {
    if (api.token == null) return; // signed out: nothing to register, and no permission question yet
    final address = await phone.address();
    if (address == null || api.token == null) return;
    await api.registerDevice(address, defaultTargetPlatform == TargetPlatform.iOS ? 'ios' : 'android');
  } catch (_) {}
}
