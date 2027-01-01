import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/misc.dart' show Override;
import 'package:ke_shared/ke_shared.dart' show PhoneNotifications;
import 'package:kigali_eats_courier/app/providers.dart';
import 'package:kigali_eats_courier/core/api.dart';
import 'package:kigali_eats_courier/core/token_store.dart';
import 'package:kigali_eats_courier/features/shift/location_source.dart';

/// The server, as far as the courier app sees it.
class FakeApi extends CourierApi {
  FakeApi() : super(baseUrl: 'http://test', token: 'tok');

  bool online = false;
  bool mayGoOnline = true;
  bool onDelivery = false;
  String status = 'approved';
  String role = 'courier';
  final positions = <(double, double)>[];
  final onlineCalls = <bool>[];
  ApiException? nextPositionError;
  ApiException? nextOnlineError;
  ApiException? stateError;

  @override
  Future<void> requestCode(String phone) async {}

  @override
  Future<SignInResult> verify(String phone, String code) async => SignInResult(token: 'new-token', role: role);

  @override
  Future<String> me() async => role;

  @override
  Future<OnlineState> onlineState() async {
    if (stateError != null) throw stateError!;
    return OnlineState(online: online, mayGoOnline: mayGoOnline, status: status, onDelivery: onDelivery);
  }

  @override
  Future<bool> setOnline(bool value) async {
    onlineCalls.add(value);
    final error = nextOnlineError;
    if (error != null) {
      nextOnlineError = null;
      throw error;
    }
    online = value;
    return value;
  }

  @override
  Future<void> sendPosition(double lat, double lng, {double? accuracy}) async {
    final error = nextPositionError;
    if (error != null) {
      nextPositionError = null;
      throw error;
    }
    positions.add((lat, lng));
  }

  @override
  Future<void> signOut() async {}

  final phones = <(String, String)>[];

  @override
  Future<void> registerDevice(String address, String platform) async => phones.add((address, platform));
}

class FakePhone implements PhoneNotifications {
  @override
  Future<String?> address() async => 'phone-address';

  @override
  Stream<String> addressChanges() => const Stream.empty();

  final taps = StreamController<String>.broadcast();

  @override
  Stream<String> links() => taps.stream;
}

class FakeLocation implements LocationSource {
  LocationProblem? problem;
  final controller = StreamController<Fix>.broadcast();
  int watching = 0;
  LocationProblem? openedSettingsFor;
  int prepared = 0;

  @override
  Future<LocationProblem?> prepare() async {
    prepared++;
    return problem;
  }

  @override
  Stream<Fix> watch() {
    watching++;
    return controller.stream;
  }

  @override
  Future<void> openSettings(LocationProblem problem) async => openedSettingsFor = problem;

  void move(double lat, double lng) => controller.add(Fix(lat, lng, 8));
}

class Clock {
  DateTime now = DateTime(2026, 12, 21, 10);
  DateTime call() => now;
  void pass(int seconds) => now = now.add(Duration(seconds: seconds));
}

List<Override> fakes(FakeApi api, FakeLocation location, Clock clock, {String? token = 'tok', FakePhone? phone}) => [
      apiProvider.overrideWithValue(api),
      phoneProvider.overrideWithValue(phone ?? FakePhone()),
      // the courier site is a web view, which a test cannot draw: show which page was asked for instead
      siteBuilderProvider.overrideWithValue((path) => Scaffold(body: Text('SITE $path'))),
      locationSourceProvider.overrideWithValue(location),
      clockProvider.overrideWithValue(clock.call),
      tokenStoreProvider.overrideWithValue(MemoryTokenStore(token)),
    ];

/// Let the microtasks and stream events run.
Future<void> settle() async {
  for (var i = 0; i < 5; i++) {
    await Future<void>.delayed(Duration.zero);
  }
}
