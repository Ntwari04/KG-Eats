import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:ke_shared/ke_shared.dart';

import 'session.dart';

class VerifyScreen extends ConsumerWidget {
  const VerifyScreen({super.key, required this.phone});

  final String phone;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return CodeScreen(
      phone: phone,
      refused: 'This number is not a courier account. Apply on the Kigali Eats courier site first.',
      verify: (phone, code) => ref.read(sessionProvider.notifier).verify(phone, code),
    );
  }
}
