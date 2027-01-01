import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:ke_shared/ke_shared.dart' show registerPhone;

import '../../app/providers.dart';
import '../../core/api.dart';

class Session {
  const Session({required this.token, required this.role});

  final String token;
  final String role; // courier; customer while the courier application is still open

  bool get isCourier => role == 'courier';
}

/// Who is signed in. The token lives in secure storage; the server is asked who it belongs to at start.
class SessionController extends AsyncNotifier<Session?> {
  /// Set by the Register screen: the application form opens once the code is accepted.
  bool openApplication = false;

  @override
  Future<Session?> build() async {
    final phone = ref.read(phoneProvider);
    final changes = phone.addressChanges().listen((_) => unawaited(registerPhone(ref.read(apiProvider), phone)));
    ref.onDispose(changes.cancel);
    final token = await ref.read(tokenStoreProvider).read();
    if (token == null) return null;
    final api = ref.read(apiProvider)..token = token;
    try {
      final me = await api.me();
      unawaited(registerPhone(api, phone));
      return Session(token: token, role: me);
    } on ApiException catch (e) {
      if (e.signedOut) {
        await ref.read(tokenStoreProvider).clear();
        api.token = null;
        return null;
      }
      return Session(token: token, role: 'courier'); // no connection yet: keep the courier signed in
    }
  }

  Future<void> requestCode(String phone) => ref.read(apiProvider).requestCode(phone);

  Future<Session> verify(String phone, String code) async {
    final api = ref.read(apiProvider);
    final result = await api.verify(phone, code);
    await ref.read(tokenStoreProvider).write(result.token);
    api.token = result.token;
    final session = Session(token: result.token, role: result.role);
    state = AsyncData(session);
    unawaited(registerPhone(api, ref.read(phoneProvider)));
    return session;
  }

  /// An applicant may have been approved since the app started: ask the server again.
  Future<void> reload() async {
    final session = state.value;
    if (session == null || session.isCourier) return;
    try {
      final role = await ref.read(apiProvider).me();
      if (role != session.role) state = AsyncData(Session(token: session.token, role: role));
    } on ApiException {
      // no connection: the next refresh asks again
    }
  }

  /// Forget the token here and end it on the server. Callers stop location sharing first.
  Future<void> signOut() async {
    final api = ref.read(apiProvider);
    if (api.token != null) await api.signOut();
    api.token = null;
    await ref.read(tokenStoreProvider).clear();
    state = const AsyncData(null);
  }

  /// The server said the token no longer works (signed out on the site, or everywhere).
  Future<void> expired() async {
    ref.read(apiProvider).token = null;
    await ref.read(tokenStoreProvider).clear();
    state = const AsyncData(null);
  }
}

final sessionProvider = AsyncNotifierProvider<SessionController, Session?>(SessionController.new);
