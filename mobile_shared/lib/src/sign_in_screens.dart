import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'api.dart';
import 'brand_mark.dart';
import 'theme.dart';

/// The first screen when signed out: create an account, or sign in to one.
class WelcomeScreen extends StatelessWidget {
  const WelcomeScreen({
    super.key,
    required this.brand,
    required this.heading,
    required this.intro,
    required this.onCreate,
    required this.onSignIn,
  });

  final String brand, heading, intro;
  final VoidCallback onCreate, onSignIn;

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Scaffold(
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.fromLTRB(KeSpace.xl, KeSpace.xxl, KeSpace.xl, KeSpace.xl),
          children: [
            BrandMark(label: brand),
            const SizedBox(height: KeSpace.xxl),
            Text(heading, style: text.headlineSmall),
            const SizedBox(height: KeSpace.sm),
            Text(intro, style: text.bodyMedium?.copyWith(color: KeColors.mutedInk)),
            const SizedBox(height: KeSpace.xxl),
            FilledButton(onPressed: onCreate, child: const Text('Create account')),
            const SizedBox(height: KeSpace.md),
            OutlinedButton(onPressed: onSignIn, child: const Text('Sign in')),
          ],
        ),
      ),
    );
  }
}

/// Phone number first. [requestCode] asks the server; [onSent] moves to the code screen.
class PhoneScreen extends StatefulWidget {
  const PhoneScreen({
    super.key,
    required this.brand,
    required this.heading,
    required this.intro,
    required this.requestCode,
    required this.onSent,
    this.onDetails,
  });

  final String brand, heading, intro;

  /// Given when registering a customer: the screen then asks for a name and an email as well.
  final void Function(String name, String email)? onDetails;
  final Future<void> Function(String phone) requestCode;
  final void Function(String phone) onSent;

  @override
  State<PhoneScreen> createState() => _PhoneScreenState();
}

class _PhoneScreenState extends State<PhoneScreen> {
  final _phone = TextEditingController();
  final _name = TextEditingController();
  final _email = TextEditingController();
  String? _error, _nameError, _emailError;
  bool _busy = false;

  @override
  void dispose() {
    _phone.dispose();
    _name.dispose();
    _email.dispose();
    super.dispose();
  }

  Future<void> _send() async {
    if (_busy) return;
    final phone = _phone.text.trim();
    final name = _name.text.trim(), email = _email.text.trim();
    if (widget.onDetails != null) {
      final nameError = name.isEmpty ? 'Enter your name.' : null;
      final emailError = email.isEmpty || RegExp(r'^[^@\s]+@[^@\s]+\.[^@\s]+$').hasMatch(email)
          ? null
          : 'Enter an email such as name@example.com, or leave it empty.';
      setState(() {
        _nameError = nameError;
        _emailError = emailError;
      });
      if (nameError != null || emailError != null) return;
    }
    if (phone.replaceAll(RegExp(r'\D'), '').length < 9) {
      setState(() => _error = 'Enter your mobile number, for example 0788 123 456.');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.requestCode(phone);
      widget.onDetails?.call(name, email);
      if (mounted) widget.onSent(phone);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.status == 400 ? 'That is not a Rwandan mobile number.' : e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Scaffold(
      appBar: Navigator.canPop(context) ? AppBar() : null,
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.fromLTRB(KeSpace.xl, KeSpace.xxl, KeSpace.xl, KeSpace.xl),
          children: [
            BrandMark(label: widget.brand),
            const SizedBox(height: KeSpace.xxl),
            Text(widget.heading, style: text.headlineSmall),
            const SizedBox(height: KeSpace.sm),
            Text(widget.intro, style: text.bodyMedium?.copyWith(color: KeColors.mutedInk)),
            const SizedBox(height: KeSpace.xl),
            if (widget.onDetails != null) ...[
              TextField(
                controller: _name,
                textCapitalization: TextCapitalization.words,
                autofillHints: const [AutofillHints.name],
                inputFormatters: [LengthLimitingTextInputFormatter(80)],
                textInputAction: TextInputAction.next,
                style: text.bodyLarge,
                decoration: InputDecoration(labelText: 'Full name', errorText: _nameError),
              ),
              const SizedBox(height: KeSpace.lg),
              TextField(
                controller: _email,
                keyboardType: TextInputType.emailAddress,
                autofillHints: const [AutofillHints.email],
                autocorrect: false,
                textInputAction: TextInputAction.next,
                style: text.bodyLarge,
                decoration: InputDecoration(labelText: 'Email (optional)', errorText: _emailError),
              ),
              const SizedBox(height: KeSpace.lg),
            ],
            TextField(
              controller: _phone,
              keyboardType: TextInputType.phone,
              autofillHints: const [AutofillHints.telephoneNumber],
              inputFormatters: [
                FilteringTextInputFormatter.allow(RegExp(r'[0-9+ ]')),
                LengthLimitingTextInputFormatter(16),
              ],
              textInputAction: TextInputAction.send,
              onSubmitted: (_) => _send(),
              style: text.bodyLarge,
              decoration: InputDecoration(labelText: 'Mobile number', hintText: '0788 123 456', errorText: _error),
            ),
            const SizedBox(height: KeSpace.lg),
            FilledButton(onPressed: _busy ? null : _send, child: _busy ? const _Spinner() : const Text('Send code')),
          ],
        ),
      ),
    );
  }
}

/// The 6-digit code. [verify] signs in; [refused] words the app's own answer to "wrong account type".
class CodeScreen extends StatefulWidget {
  const CodeScreen({super.key, required this.phone, required this.verify, required this.refused});

  final String phone, refused;
  final Future<void> Function(String phone, String code) verify;

  @override
  State<CodeScreen> createState() => _CodeScreenState();
}

class _CodeScreenState extends State<CodeScreen> {
  final _code = TextEditingController();
  String? _error;
  bool _busy = false;

  @override
  void dispose() {
    _code.dispose();
    super.dispose();
  }

  Future<void> _verify() async {
    if (_busy) return;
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
      await widget.verify(widget.phone, code); // the app's router moves on once the session is set
    } on ApiException catch (e) {
      if (mounted) {
        setState(() => _error = switch (e.status) {
              401 => 'That code is not right, or it has expired.',
              403 => widget.refused,
              _ => e.message,
            });
      }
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
            FilledButton(onPressed: _busy ? null : _verify, child: _busy ? const _Spinner() : const Text('Sign in')),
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
