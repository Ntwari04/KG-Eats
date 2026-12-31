import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:ke_shared/ke_shared.dart';

import '../../core/config.dart';
import '../auth/session.dart';
import '../shift/shift_controller.dart';

/// The courier site (offers, the delivery in hand, earnings, profile) inside the app, signed in with the app's
/// token. It sees the app in the user agent, so it leaves location sharing to the app (app/web/routes.py).
class SiteScreen extends ConsumerWidget {
  const SiteScreen({super.key, required this.path});

  final String path;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return SiteView(
      site: Uri.parse(courierSiteUrl),
      path: path,
      token: ref.read(sessionProvider).value?.token,
      // the courier site's own cookie, and the one a single all-in-one server reads
      cookieNames: const ['ke_session_courier', 'ke_session'],
      agentMark: appAgentMark,
      // a change of online state on the site (its own switch) shows on the home screen too
      onPageFinished: () => ref.read(shiftProvider.notifier).refresh(),
    );
  }
}
