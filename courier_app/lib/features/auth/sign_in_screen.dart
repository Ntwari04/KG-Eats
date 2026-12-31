import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:ke_shared/ke_shared.dart';

import 'session.dart';

class SignInScreen extends ConsumerWidget {
  const SignInScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return PhoneScreen(
      brand: 'Kigali Eats Courier',
      heading: 'Deliver with Kigali Eats',
      intro: 'Sign in with the number you applied with. We send you a 6-digit code by text message.',
      requestCode: (phone) => ref.read(sessionProvider.notifier).requestCode(phone),
      onSent: (phone) => context.push('/verify', extra: phone),
    );
  }
}
