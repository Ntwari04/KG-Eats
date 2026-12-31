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
}

void main() {
  late FakeApi api;
  late MemoryTokenStore store;
  late VoidCallback siteSignsOut;
  String? siteToken, siteStart;
  var forgotten = 0;

  setUp(() {
    api = FakeApi();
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
        tokenStoreProvider.overrideWithValue(store),
        forgetSiteProvider.overrideWithValue(() async => forgotten++),
        siteBuilderProvider.overrideWithValue((token, onSignedOut, start) {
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

  Future<void> signIn(WidgetTester tester) async {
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
    expect(find.text('Send code'), findsOneWidget);
    expect(await store.read(), isNull);
  });

  testWidgets('without a connection the customer stays signed in', (tester) async {
    api.meError = ApiException(0, 'offline');
    await start(tester, token: 'kept');
    expect(find.text('THE SITE'), findsOneWidget);
    expect(await store.read(), 'kept');
  });

  testWidgets('signing out on the site signs the app out and clears its cookies', (tester) async {
    await start(tester, token: 'kept');
    siteSignsOut();
    await tester.pumpAndSettle();
    expect(find.text('Send code'), findsOneWidget);
    expect(await store.read(), isNull);
    expect(forgotten, 1);
  });
}
