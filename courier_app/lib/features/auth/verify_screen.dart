import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../app/theme.dart';
import '../../core/api.dart';
import 'session.dart';

class VerifyScreen extends ConsumerStatefulWidget {
  const VerifyScreen({super.key, required this.phone});

  final String phone;

  @override
  ConsumerState<VerifyScreen> createState() => _VerifyScreenState();
}

class _VerifyScreenState extends ConsumerState<VerifyScreen> {
  final _code = TextEditingController();
  String? _error;
  bool _busy = false;

  @override
  void dispose() {
    _code.dispose();
    super.dispose();
  }

  Future<void> _verify() async {
    final code = _code.text.trim();
    if (code.length != 6) {
      setState(() => _error = 'Enter the 6 digits from the text message.');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await ref.read(sessionProvider.notifier).verify(widget.phone, code);
      // the router moves on by itself once the session is set
    } on ApiException catch (e) {
      setState(() => _error = switch (e.status) {
            401 => 'That code is not right, or it has expired.',
            403 => 'This number is not a courier account. Apply on the Kigali Eats courier site first.',
            _ => e.message,
          });
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Scaffold(
      appBar: AppBar(title: const Text('Enter your code')),
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.all(KeSpace.xl),
          children: [
            Text('We sent a code to ${widget.phone}.', style: text.bodyMedium?.copyWith(color: KeColors.mutedInk)),
            const SizedBox(height: KeSpace.xl),
            TextField(
              controller: _code,
              autofocus: true,
              keyboardType: TextInputType.number,
              autofillHints: const [AutofillHints.oneTimeCode],
              inputFormatters: [FilteringTextInputFormatter.digitsOnly, LengthLimitingTextInputFormatter(6)],
              textInputAction: TextInputAction.done,
              onSubmitted: (_) => _verify(),
              style: text.headlineSmall?.copyWith(letterSpacing: 8),
              decoration: InputDecoration(labelText: '6-digit code', errorText: _error),
            ),
            const SizedBox(height: KeSpace.lg),
            FilledButton(
              onPressed: _busy ? null : _verify,
              child: _busy
                  ? const SizedBox(
                      width: 20, height: 20, child: CircularProgressIndicator(strokeWidth: 2.4, color: KeColors.white))
                  : const Text('Sign in'),
            ),
          ],
        ),
      ),
    );
  }
}
