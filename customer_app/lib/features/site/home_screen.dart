import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../app/providers.dart';
import '../auth/session.dart';
import 'opened_link.dart';

/// The customer site, filling the app.
class HomeScreen extends ConsumerWidget {
  const HomeScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final token = ref.watch(sessionProvider).value;
    final link = ref.watch(openedLinkProvider);
    if (token == null) return const Scaffold(body: SizedBox.shrink()); // the router is moving to sign-in
    final session = ref.read(sessionProvider.notifier);
    return ref.read(siteBuilderProvider)(token, session.signedOut, session.start, link);
  }
}
