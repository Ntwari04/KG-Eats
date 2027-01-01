import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:ke_shared/ke_shared.dart' show isAppPage;

import '../../app/providers.dart';

/// The page of the last tapped notification, or null.
class OpenedLink extends Notifier<String?> {
  @override
  String? build() {
    final taps = ref.read(phoneProvider).links().listen((link) {
      if (isAppPage(link)) state = link;
    });
    ref.onDispose(taps.cancel);
    return null;
  }

  void forget() => state = null;
}

final openedLinkProvider = NotifierProvider<OpenedLink, String?>(OpenedLink.new);
