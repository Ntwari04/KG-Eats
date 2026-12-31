import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kigali_eats_courier/main.dart';

import 'support/fakes.dart';

void main() {
  late FakeApi api;
  late FakeLocation location;
  late Clock clock;

  setUp(() {
    api = FakeApi();
    location = FakeLocation();
    clock = Clock();
  });

  Future<void> start(WidgetTester tester, {String? token = 'tok'}) async {
    await tester.binding.setSurfaceSize(const Size(390, 844));
    await tester.pumpWidget(ProviderScope(overrides: fakes(api, location, clock, token: token), child: const CourierApp()));
    await tester.pumpAndSettle();
  }

  testWidgets('without a token the courier signs in first', (tester) async {
    await start(tester, token: null);
    expect(find.text('Deliver with Kigali Eats'), findsOneWidget);
    expect(find.text('Send code'), findsOneWidget);
    await tester.tap(find.text('Send code'));
    await tester.pump();
    expect(find.textContaining('Enter your mobile number'), findsOneWidget);
  });

  testWidgets('a signed-in courier\'s phone is registered for notifications', (tester) async {
    await start(tester);
    expect(api.phones, [('phone-address', 'android')]);
  });

  testWidgets('the switch takes the courier online and back', (tester) async {
    await start(tester);
    expect(find.text('You are offline'), findsOneWidget);
    expect(find.text('Deliveries'), findsOneWidget);
    await tester.tap(find.text('Go online'));
    await tester.pumpAndSettle();
    expect(find.text('You are online'), findsOneWidget);
    expect(find.text('Finding your position…'), findsOneWidget);
    location.move(-1.94, 30.06);
    await tester.pumpAndSettle();
    expect(find.text('Location sent just now'), findsOneWidget);
    expect(api.positions, isNotEmpty);
    await tester.tap(find.text('Go offline'));
    await tester.pumpAndSettle();
    expect(find.text('You are offline'), findsOneWidget);
  });

  testWidgets('the go online button is at least 44 px tall', (tester) async {
    await start(tester);
    expect(tester.getSize(find.widgetWithText(FilledButton, 'Go online')).height, greaterThanOrEqualTo(44));
  });

  testWidgets('an applicant sees the application, not the switch', (tester) async {
    api.role = 'customer';
    api.mayGoOnline = false;
    api.status = 'pending';
    await start(tester);
    expect(find.text('Go online'), findsNothing);
    expect(find.text('Your application'), findsWidgets);
  });

  testWidgets('an applicant approved while the app is open gets the switch on return', (tester) async {
    api.role = 'customer';
    api.mayGoOnline = false;
    api.status = 'pending';
    await start(tester);
    expect(find.text('Go online'), findsNothing);
    api.role = 'courier';
    api.mayGoOnline = true;
    api.status = 'approved';
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(find.text('Go online'), findsOneWidget);
    expect(find.text('Your application'), findsNothing);
  });
}
