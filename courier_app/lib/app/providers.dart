import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:ke_shared/ke_shared.dart' show FirebaseNotifications, PhoneNotifications;

import '../core/api.dart';
import '../core/config.dart';
import '../core/token_store.dart';
import '../features/shift/location_source.dart';
import '../features/site/site_screen.dart';

/// The app's outside world, one provider each, so tests can swap any of them.
final tokenStoreProvider = Provider<TokenStore>((ref) => SecureTokenStore(key: 'ke_courier_token'));

final apiProvider = Provider<CourierApi>((ref) => CourierApi(baseUrl: courierSiteUrl));

final phoneProvider = Provider<PhoneNotifications>((ref) => FirebaseNotifications());

/// The courier site at a page. Tests swap it: a web view cannot be drawn there.
final siteBuilderProvider = Provider<Widget Function(String path)>((ref) => (path) => SiteScreen(path: path));

final locationSourceProvider = Provider<LocationSource>((ref) => DeviceLocationSource());

final clockProvider = Provider<DateTime Function()>((ref) => DateTime.now);
