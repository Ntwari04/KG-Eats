import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:ke_shared/ke_shared.dart';

import '../../app/providers.dart';
import '../site/opened_link.dart';

/// Who is signed in: the token, or null. It lives in secure storage.
class SessionController extends AsyncNotifier<String?> {
  /// Kept in memory only: after the app is closed the setup screen is not asked for again.
  String? start;

  /// Typed on the Register screen; saved once the code proves the number and the account is new.
  ({String name, String email})? details;

  @override
  Future<String?> build() async {
    start = null;
    final phone = ref.read(phoneProvider);
    final changes = phone.addressChanges().listen((_) => unawaited(registerPhone(ref.read(apiProvider), phone)));
    ref.onDispose(changes.cancel);
    final token = await ref.read(tokenStoreProvider).read();
    if (token == null) return null;
    final api = ref.read(apiProvider)..token = token;
    try {
      if (await api.me() == 'customer') {
        unawaited(registerPhone(api, phone));
        return token;
      }
    } on ApiException catch (e) {
      if (!e.signedOut) return token; // no connection yet: keep the customer signed in
    }
    api.token = null;
    await ref.read(tokenStoreProvider).clear();
    return null;
  }

  Future<void> requestCode(String phone) {
    details = null;
    return ref.read(apiProvider).requestCode(phone);
  }

  Future<void> verify(String phone, String code) async {
    final api = ref.read(apiProvider);
    final result = await api.verify(phone, code);
    api.token = result.token;
    if (result.role != 'customer') {
      await api.signOut();
      api.token = null;
      throw ApiException(403, 'This number is not a customer account.');
    }
    await ref.read(tokenStoreProvider).write(result.token);
    start = result.start;
    final typed = details;
    details = null;
    if (typed != null && result.start != null) {
      try {
        await api.saveStart(result.start!, typed.name, typed.email);
        start = null;
      } on ApiException {
        // the website's setup screen asks again
      }
    }
    state = AsyncData(result.token);
    unawaited(registerPhone(api, ref.read(phoneProvider)));
  }

  /// The site signed out, or refused the token: forget it here as well.
  Future<void> signedOut() async {
    start = null;
    ref.read(openedLinkProvider.notifier).forget(); // the next person starts on the home page
    ref.read(apiProvider).token = null;
    await ref.read(tokenStoreProvider).clear();
    await ref.read(forgetSiteProvider)();
    state = const AsyncData(null);
  }
}

final sessionProvider = AsyncNotifierProvider<SessionController, String?>(SessionController.new);
