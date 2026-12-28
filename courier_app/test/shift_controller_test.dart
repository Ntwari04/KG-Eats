import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kigali_eats_courier/core/api.dart';
import 'package:kigali_eats_courier/features/auth/session.dart';
import 'package:kigali_eats_courier/features/shift/location_source.dart';
import 'package:kigali_eats_courier/features/shift/shift_controller.dart';

import 'support/fakes.dart';

void main() {
  late FakeApi api;
  late FakeLocation location;
  late Clock clock;
  late ProviderContainer container;

  setUp(() async {
    api = FakeApi();
    location = FakeLocation();
    clock = Clock();
    container = ProviderContainer(overrides: fakes(api, location, clock));
    await container.read(sessionProvider.future);
    container.listen(shiftProvider, (_, _) {});
    await settle();
  });

  tearDown(() => container.dispose());

  ShiftController shift() => container.read(shiftProvider.notifier);
  ShiftState state() => container.read(shiftProvider);

  test('an offline courier starts offline and shares nothing', () async {
    expect(state().phase, ShiftPhase.offline);
    location.move(-1.94, 30.06);
    await settle();
    expect(api.positions, isEmpty);
    expect(location.watching, 0);
  });

  test('going online switches the server on and sends the position', () async {
    await shift().goOnline();
    expect(api.onlineCalls, [true]);
    expect(state().phase, ShiftPhase.online);
    location.move(-1.94, 30.06);
    await settle();
    clock.pass(15);
    location.move(-1.95, 30.07);
    await settle();
    expect(api.positions, [(-1.94, 30.06), (-1.95, 30.07)]);
    expect(state().lastSentAt, clock.now);
  });

  test('a phone reporting every second still sends only one position per interval', () async {
    await shift().goOnline();
    for (var second = 0; second < 31; second++) {
      location.move(-1.94 - second / 10000, 30.06);
      await settle();
      clock.pass(1);
    }
    expect(api.positions.length, 3); // at 0, 14 and 28 seconds
  });

  test('a fix arriving a moment early is not held back a whole interval', () async {
    await shift().goOnline();
    location.move(-1.94, 30.06);
    await settle();
    clock.pass(14);
    location.move(-1.95, 30.07);
    await settle();
    expect(api.positions.length, 2);
  });

  test('going offline and online again sends at once', () async {
    await shift().goOnline();
    location.move(-1.94, 30.06);
    await settle();
    await shift().goOffline();
    await shift().goOnline();
    location.move(-1.95, 30.07);
    await settle();
    expect(api.positions.length, 2);
  });

  test('going offline stops the sharing', () async {
    await shift().goOnline();
    await shift().goOffline();
    expect(api.onlineCalls, [true, false]);
    expect(state().phase, ShiftPhase.offline);
    location.move(-1.94, 30.06);
    await settle();
    expect(api.positions, isEmpty);
  });

  test('going offline while carrying an order keeps sharing until it is delivered', () async {
    await shift().goOnline();
    api.onDelivery = true;
    await shift().goOffline();
    expect(state().phase, ShiftPhase.offline);
    expect(state().message, contains('until you deliver'));
    location.move(-1.94, 30.06);
    await settle();
    expect(api.positions, [(-1.94, 30.06)]);
    expect(state().message, contains('until you deliver'));
    // delivered: the server refuses the next position and the sharing ends
    clock.pass(15);
    api.nextPositionError = ApiException(409, 'You are offline, so your location is not shared.');
    location.move(-1.95, 30.07);
    await settle();
    location.move(-1.96, 30.08);
    await settle();
    expect(api.positions, [(-1.94, 30.06)]);
    expect(state().phase, ShiftPhase.offline);
  });

  test('a suspended courier carrying an order keeps sharing', () async {
    await shift().goOnline();
    api
      ..online = false
      ..mayGoOnline = false
      ..status = 'suspended'
      ..onDelivery = true;
    await shift().refresh();
    expect(state().phase, ShiftPhase.notApproved);
    location.move(-1.94, 30.06);
    await settle();
    expect(api.positions, [(-1.94, 30.06)]);
  });

  test('an online courier who reopens the app shares again without a tap', () async {
    container.dispose();
    api.online = true;
    container = ProviderContainer(overrides: fakes(api, location, clock));
    await container.read(sessionProvider.future);
    container.listen(shiftProvider, (_, _) {});
    await settle();
    expect(state().phase, ShiftPhase.online);
    location.move(-1.94, 30.06);
    await settle();
    expect(api.positions, [(-1.94, 30.06)]);
    expect(api.onlineCalls, isEmpty);
  });

  test('two checks at once ask for location only once', () async {
    api.online = true;
    location.prepared = 0;
    await Future.wait([shift().refresh(), shift().refresh()]);
    expect(location.prepared, 1);
    expect(location.watching, 1);
  });

  test('going offline on the site stops the app sharing at the next position', () async {
    await shift().goOnline();
    api.nextPositionError = ApiException(409, 'You are offline, so your location is not shared.');
    location.move(-1.94, 30.06);
    await settle();
    expect(state().phase, ShiftPhase.offline);
    expect(state().message, contains('offline'));
    location.move(-1.95, 30.07);
    await settle();
    expect(api.positions, isEmpty);
  });

  test('no connection keeps sharing and says so', () async {
    await shift().goOnline();
    api.nextPositionError = ApiException(0, 'No connection.');
    location.move(-1.94, 30.06);
    await settle();
    expect(state().phase, ShiftPhase.online);
    expect(state().connectionTrouble, isTrue);
    clock.pass(15);
    location.move(-1.95, 30.07);
    await settle();
    expect(api.positions, [(-1.95, 30.07)]);
    expect(state().connectionTrouble, isFalse);
  });

  test('a signed-out token signs the app out', () async {
    await shift().goOnline();
    api.nextPositionError = ApiException(401, 'Please sign in again.');
    location.move(-1.94, 30.06);
    await settle();
    expect(container.read(sessionProvider).value, isNull);
  });

  test('without location permission the courier stays offline and can open the settings', () async {
    location.problem = LocationProblem.deniedForever;
    await shift().goOnline();
    expect(api.onlineCalls, isEmpty);
    expect(state().phase, ShiftPhase.offline);
    expect(state().message, contains('blocked'));
    await shift().openSettings();
    expect(location.openedSettingsFor, LocationProblem.deniedForever);
  });

  test('a courier not yet approved is told why and cannot switch on', () async {
    container.dispose();
    api.mayGoOnline = false;
    api.status = 'pending';
    container = ProviderContainer(overrides: fakes(api, location, clock));
    await container.read(sessionProvider.future);
    container.listen(shiftProvider, (_, _) {});
    await settle();
    expect(state().phase, ShiftPhase.notApproved);
    expect(state().message, contains('being checked'));
  });

  test('if going offline fails the courier stays online and keeps sharing', () async {
    await shift().goOnline();
    api.nextOnlineError = ApiException(0, 'No connection. Check your internet and try again.');
    await shift().goOffline();
    expect(state().phase, ShiftPhase.online);
    expect(state().message, contains('No connection'));
    location.move(-1.94, 30.06);
    await settle();
    expect(api.positions, [(-1.94, 30.06)]);
  });

  test('ending the shift before signing out switches the server off', () async {
    await shift().goOnline();
    await shift().endShift();
    expect(api.onlineCalls, [true, false]);
    location.move(-1.94, 30.06);
    await settle();
    expect(api.positions, isEmpty);
  });
}
