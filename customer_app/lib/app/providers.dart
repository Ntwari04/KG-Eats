import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:ke_shared/ke_shared.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:webview_flutter/webview_flutter.dart';

import '../core/config.dart';

/// The app's outside world, one provider each, so tests can swap any of them.
final tokenStoreProvider = Provider<TokenStore>((ref) => SecureTokenStore(key: 'ke_customer_token'));

final apiProvider = Provider<KeApi>((ref) => KeApi(baseUrl: siteUrl));

final phoneProvider = Provider<PhoneNotifications>((ref) => FirebaseNotifications());

/// Drops the site's cookies (sign-in, cart, delivery spot), so the next person on this phone starts clean.
final forgetSiteProvider = Provider<Future<void> Function()>((ref) => () async {
      await WebViewCookieManager().clearCookies();
    });

/// [start] is set right after a first sign-in, and opens the "Tell us about you" screen. [link] is the page of a
/// tapped notification.
typedef SiteBuilder = Widget Function(String token, VoidCallback onSignedOut, String? start, String? link);

final siteBuilderProvider = Provider<SiteBuilder>((ref) => (token, onSignedOut, start, link) => SiteView(
      key: ValueKey(link), // another notification loads its page
      site: Uri.parse(siteUrl),
      path: link ?? (start == null ? '/app/' : '/app/start'),
      extraCookies: {'ke_start': ?start},
      token: token,
      // the customer site's own cookie, and the one a single all-in-one server reads
      cookieNames: const ['ke_session_customer', 'ke_session'],
      agentMark: appAgentMark,
      showAppBar: false,
      signedOutPaths: const {'/app/sign-in'},
      onSignedOut: onSignedOut,
      askLocation: () async => (await Permission.locationWhenInUse.request()).isGranted,
    ));
