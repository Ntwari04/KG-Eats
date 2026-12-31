import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../app/providers.dart';

/// The page of the last tapped notification, or null.
class OpenedLink extends Notifier<String?> {
  // only a page of our own site: nothing with a host, a scheme, a query or ".."
  static final _page = RegExp(r'^/app/[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*$');

  @override
  String? build() {
    final taps = ref.read(phoneProvider).links().listen((link) {
      if (_page.hasMatch(link)) state = link;
    });
    ref.onDispose(taps.cancel);
    return null;
  }

  void forget() => state = null;
}

final openedLinkProvider = NotifierProvider<OpenedLink, String?>(OpenedLink.new);
