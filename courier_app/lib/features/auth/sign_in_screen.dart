import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme.dart';
import '../../core/api.dart';
import '../../widgets/brand_mark.dart';
import 'session.dart';

class SignInScreen extends ConsumerStatefulWidget {
  const SignInScreen({super.key});

  @override
  ConsumerState<SignInScreen> createState() => _SignInScreenState();
}

class _SignInScreenState extends ConsumerState<SignInScreen> {
  final _phone = TextEditingController();
  String? _error;
  bool _busy = false;

  @override
  void dispose() {
    _phone.dispose();
    super.dispose();
  }

  Future<void> _send() async {
    final phone = _phone.text.trim();
    if (phone.replaceAll(RegExp(r'\D'), '').length < 9) {
      setState(() => _error = 'Enter your mobile number, for example 0788 123 456.');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await ref.read(sessionProvider.notifier).requestCode(phone);
      if (mounted) context.push('/verify', extra: phone);
    } on ApiException catch (e) {
      setState(() => _error = e.status == 400 ? 'That is not a Rwandan mobile number.' : e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Scaffold(
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.fromLTRB(KeSpace.xl, KeSpace.xxl, KeSpace.xl, KeSpace.xl),
          children: [
            const BrandMark(),
            const SizedBox(height: KeSpace.xxl),
            Text('Deliver with Kigali Eats', style: text.headlineSmall),
            const SizedBox(height: KeSpace.sm),
            Text('Sign in with the number you applied with. We send you a 6-digit code by text message.',
                style: text.bodyMedium?.copyWith(color: KeColors.mutedInk)),
            const SizedBox(height: KeSpace.xl),
            TextField(
              controller: _phone,
              keyboardType: TextInputType.phone,
              autofillHints: const [AutofillHints.telephoneNumber],
              inputFormatters: [FilteringTextInputFormatter.allow(RegExp(r'[0-9+ ]')), LengthLimitingTextInputFormatter(16)],
              textInputAction: TextInputAction.send,
              onSubmitted: (_) => _send(),
              style: text.bodyLarge,
              decoration: InputDecoration(labelText: 'Mobile number', hintText: '0788 123 456', errorText: _error),
            ),
            const SizedBox(height: KeSpace.lg),
            FilledButton(
              onPressed: _busy ? null : _send,
              child: _busy ? const _Spinner() : const Text('Send code'),
            ),
          ],
        ),
      ),
    );
  }
}

class _Spinner extends StatelessWidget {
  const _Spinner();

  @override
  Widget build(BuildContext context) =>
      const SizedBox(width: 20, height: 20, child: CircularProgressIndicator(strokeWidth: 2.4, color: KeColors.white));
}
