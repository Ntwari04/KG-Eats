import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:ke_shared/ke_shared.dart';
import 'package:kigali_eats/app/providers.dart';
import 'package:kigali_eats/main.dart';

class FakeApi extends KeApi {
  FakeApi() : super(baseUrl: 'http://test');

  String role = 'customer';
  String? start;
  ApiException? meError, verifyError;
  int signedOut = 0;
  final phones = <(String, String)>[];

  @override
  Future<void> registerDevice(String address, String platform) async => phones.add((address, platform));
  final codesAsked = <String>[];

  @override
  Future<void> requestCode(String phone) async => codesAsked.add(phone);

  @override
  Future<SignInResult> verify(String phone, String code) async {
    if (verifyError != null) throw verifyError!;
    return SignInResult(token: 'new-token', role: role, start: start);
  }

  @override
  Future<String> me() async {
    if (meError != null) throw meError!;
    return role;
  }

  @override
  Future<void> signOut() async => signedOut++;

  ApiException? detailsError;
  final details = <(String, String, String)>[]; // start claim, name, email

  @override
  Future<void> saveStart(String start, String name, String email) async {
    if (detailsError != null) throw detailsError!;
    details.add((start, name, email));
  }
}

class FakePhone implements PhoneNotifications {
  String? mine = 'phone-address';
  int asked = 0; // each time could show the permission question
  final changes = StreamController<String>.broadcast();
  final taps = StreamController<String>.broadcast();

  @override
  Future<String?> address() async {
    asked++;
    return mine;
  }

  @override
  Stream<String> addressChanges() => changes.stream;

  @override
  Stream<String> links() => taps.stream;
}

void main() {
  late FakeApi api;
  late FakePhone phone;
  String? siteLink;
  late MemoryTokenStore store;
  late VoidCallback siteSignsOut;
  String? siteToken, siteStart;
  var forgotten = 0;

  setUp(() {
    api = FakeApi();
    phone = FakePhone();
    siteLink = null;
    siteToken = null;
    siteStart = null;
    forgotten = 0;
  });

  Future<void> start(WidgetTester tester, {String? token}) async {
    store = MemoryTokenStore(token);
    await tester.binding.setSurfaceSize(const Size(390, 844));
    await tester.pumpWidget(ProviderScope(
      overrides: [
        apiProvider.overrideWithValue(api),
        phoneProvider.overrideWithValue(phone),
        tokenStoreProvider.overrideWithValue(store),
        forgetSiteProvider.overrideWithValue(() async => forgotten++),
        siteBuilderProvider.overrideWithValue((token, onSignedOut, start, link) {
          siteLink = link;
          siteToken = token;
          siteStart = start;
          siteSignsOut = onSignedOut;
          return const Scaffold(body: Text('THE SITE'));
        }),
      ],
      child: const CustomerApp(),
    ));
    await tester.pumpAndSettle();
  }

  Future<void> finishCode(WidgetTester tester) async {
    await tester.enterText(find.byType(TextField), '123456');
    await tester.tap(find.text('Sign in'));
    await tester.pumpAndSettle();
  }

  Future<void> register(WidgetTester tester, {String name = 'Aline Uwase', String email = 'a@example.test'}) async {
    await tester.tap(find.text('Create account'));
    await tester.pumpAndSettle();
    await tester.enterText(find.widgetWithText(TextField, 'Full name'), name);
    await tester.enterText(find.widgetWithText(TextField, 'Email (optional)'), email);
    await tester.enterText(find.widgetWithText(TextField, 'Mobile number'), '0788 123 456');
    await tester.tap(find.text('Send code'));
    await tester.pumpAndSettle();
  }

  Future<void> signIn(WidgetTester tester) async {
    await tester.tap(find.text('Sign in'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), '0788 123 456');
    await tester.tap(find.text('Send code'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), '123456');
    await tester.tap(find.text('Sign in'));
    await tester.pumpAndSettle();
  }

  testWidgets('a new customer signs in by phone and code, then sees the site', (tester) async {
    await start(tester);
    expect(find.text('Food from Kigali kitchens'), findsOneWidget);
    await signIn(tester);
    expect(api.codesAsked, ['0788 123 456']);
    expect(find.text('THE SITE'), findsOneWidget);
    expect(siteToken, 'new-token');
    expect(await store.read(), 'new-token');
  });

  testWidgets('registering saves the name and email, and skips the website setup screen', (tester) async {
    api.start = 'claim';
    await start(tester);
    await register(tester);
    await finishCode(tester);
    expect(api.details, [('claim', 'Aline Uwase', 'a@example.test')]);
    expect(find.text('THE SITE'), findsOneWidget);
    expect(siteStart, isNull);
  });

  testWidgets('registering asks for the name before any code is sent', (tester) async {
    await start(tester);
    await register(tester, name: '  ');
    expect(find.text('Enter your name.'), findsOneWidget);
    expect(api.codesAsked, isEmpty);
  });

  testWidgets('if the details cannot be saved, the setup screen asks again', (tester) async {
    api.start = 'claim';
    api.detailsError = ApiException(400, 'Enter a valid email.');
    await start(tester);
    await register(tester);
    await finishCode(tester);
    expect(siteStart, 'claim');
  });

  testWidgets('registering a number that already has an account just signs in', (tester) async {
    await start(tester);
    await register(tester);
    await finishCode(tester);
    expect(api.details, isEmpty);
    expect(find.text('THE SITE'), findsOneWidget);
  });

  testWidgets('what was typed to register is not saved by a later sign-in', (tester) async {
    api.start = 'claim';
    await start(tester);
    await register(tester);
    await tester.pageBack();
    await tester.pumpAndSettle();
    await tester.pageBack();
    await tester.pumpAndSettle();
    await signIn(tester);
    expect(api.details, isEmpty);
    expect(siteStart, 'claim');
  });

  testWidgets('a first sign-in opens the setup screen, a later launch does not', (tester) async {
    api.start = 'claim';
    await start(tester);
    await signIn(tester);
    expect(siteStart, 'claim');
    await tester.pumpWidget(const SizedBox()); // the app is closed and opened again
    await start(tester, token: 'new-token');
    expect(siteStart, isNull);
  });

  testWidgets('a courier, restaurant or admin number is turned away and its session ended', (tester) async {
    api.role = 'courier';
    await start(tester);
    await signIn(tester);
    expect(find.text('THE SITE'), findsNothing);
    expect(find.textContaining('not a customer account'), findsOneWidget);
    expect(await store.read(), isNull);
    expect(api.signedOut, 1);
  });

  testWidgets('a kept token goes straight to the site', (tester) async {
    await start(tester, token: 'kept');
    expect(find.text('THE SITE'), findsOneWidget);
    expect(siteToken, 'kept');
  });

  testWidgets('a token the server refuses is forgotten', (tester) async {
    api.meError = ApiException(401, 'no');
    await start(tester, token: 'old');
    expect(find.text('Create account'), findsOneWidget);
    expect(await store.read(), isNull);
  });

  testWidgets('without a connection the customer stays signed in', (tester) async {
    api.meError = ApiException(0, 'offline');
    await start(tester, token: 'kept');
    expect(find.text('THE SITE'), findsOneWidget);
    expect(await store.read(), 'kept');
  });

  testWidgets('the phone is registered for notifications after sign-in and at each start', (tester) async {
    await start(tester);
    expect(api.phones, isEmpty);
    await signIn(tester);
    expect(api.phones, [('phone-address', 'android')]);
    await tester.pumpWidget(const SizedBox());
    await start(tester, token: 'new-token');
    expect(api.phones.length, 2);
  });

  testWidgets('nobody is asked about notifications before signing in', (tester) async {
    await start(tester);
    phone.changes.add('first-address'); // Firebase announces one as soon as the app starts
    await tester.pumpAndSettle();
    expect(phone.asked, 0);
    await signIn(tester);
    phone.changes.add('replaced-address');
    await tester.pumpAndSettle();
    expect(api.phones.length, 2);
  });

  testWidgets('saying no to notifications changes nothing else', (tester) async {
    phone.mine = null;
    await start(tester, token: 'kept');
    expect(find.text('THE SITE'), findsOneWidget);
    expect(api.phones, isEmpty);
  });

  testWidgets('tapping a notification opens its page, and only a page of ours', (tester) async {
    await start(tester, token: 'kept');
    phone.taps.add('/app/orders/o-1');
    await tester.pumpAndSettle();
    expect(siteLink, '/app/orders/o-1');
    for (final bad in ['https://evil.example/app/', '//evil.example', '/app/../admin', 'javascript:alert(1)']) {
      phone.taps.add(bad);
      await tester.pumpAndSettle();
      expect(siteLink, '/app/orders/o-1', reason: bad);
    }
  });

  testWidgets('signing out on the site signs the app out and clears its cookies', (tester) async {
    await start(tester, token: 'kept');
    siteSignsOut();
    await tester.pumpAndSettle();
    expect(find.text('Create account'), findsOneWidget);
    expect(await store.read(), isNull);
    expect(forgotten, 1);
  });
}
