import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:ke_shared/ke_shared.dart' show isAppPage;

import '../../app/providers.dart';
import '../../app/theme.dart';
import '../../widgets/brand_mark.dart';
import '../auth/session.dart';
import 'shift_controller.dart';

/// The courier's home: the online switch, whether the location is being shared, and the way into the courier site
/// (offers, deliveries, earnings, profile), which opens inside the app.
class HomeScreen extends ConsumerStatefulWidget {
  const HomeScreen({super.key});

  @override
  ConsumerState<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends ConsumerState<HomeScreen> with WidgetsBindingObserver {
  StreamSubscription<String>? _taps;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    // someone who just registered goes straight on to the application form
    final session = ref.read(sessionProvider.notifier);
    if (session.openApplication) {
      session.openApplication = false;
      if (ref.read(sessionProvider).value?.isCourier == false) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (mounted) context.push('/site', extra: '/app/courier/apply');
        });
      }
    }
    // a tapped notification (also the one that opened the app) shows its page of the courier site
    _taps = ref.read(phoneProvider).links().listen((link) {
      if (mounted && isAppPage(link) && link.startsWith('/app/courier/')) context.push('/site', extra: link);
    });
  }

  @override
  void dispose() {
    _taps?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    // back from the settings or another app: the courier may have changed something there
    if (state == AppLifecycleState.resumed) ref.read(shiftProvider.notifier).refresh();
  }

  Future<void> _signOut() async {
    final sure = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Sign out?'),
        content: const Text('You will go offline and stop sharing your location.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('Stay')),
          TextButton(onPressed: () => Navigator.pop(context, true), child: const Text('Sign out')),
        ],
      ),
    );
    if (sure != true) return;
    await ref.read(shiftProvider.notifier).endShift();
    await ref.read(sessionProvider.notifier).signOut();
  }

  @override
  Widget build(BuildContext context) {
    final session = ref.watch(sessionProvider).value;
    final applicant = session != null && !session.isCourier;
    return Scaffold(
      body: SafeArea(
        child: RefreshIndicator(
          onRefresh: () => ref.read(shiftProvider.notifier).refresh(),
          child: ListView(
            padding: const EdgeInsets.fromLTRB(KeSpace.lg, KeSpace.md, KeSpace.lg, KeSpace.xl),
            children: [
              Row(
                children: [
                  const Expanded(child: BrandMark()),
                  IconButton(
                    tooltip: 'Sign out',
                    onPressed: _signOut,
                    icon: const Icon(Icons.logout_rounded, color: KeColors.mutedInk),
                  ),
                ],
              ),
              const SizedBox(height: KeSpace.lg),
              if (applicant) const _ApplicationCard() else const _ShiftCard(),
              const SizedBox(height: KeSpace.xl),
              Text('Your work', style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: KeSpace.md),
              if (applicant)
                const _SiteTile(
                    icon: Icons.assignment_outlined, title: 'Your application', path: '/app/courier/apply')
              else ...const [
                _SiteTile(icon: Icons.two_wheeler_rounded, title: 'Deliveries', subtitle: 'New orders and the one you carry', path: '/app/courier/offers'),
                SizedBox(height: KeSpace.sm),
                _SiteTile(icon: Icons.payments_outlined, title: 'Earnings', subtitle: 'Today, this week and payouts', path: '/app/courier/earnings'),
                SizedBox(height: KeSpace.sm),
                _SiteTile(icon: Icons.person_outline_rounded, title: 'Profile', subtitle: 'Your details and vehicle', path: '/app/courier/profile'),
              ],
            ],
          ),
        ),
      ),
    );
  }
}

class _ShiftCard extends ConsumerWidget {
  const _ShiftCard();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final shift = ref.watch(shiftProvider);
    final controller = ref.read(shiftProvider.notifier);
    final text = Theme.of(context).textTheme;
    final online = shift.online;
    final busy = shift.phase == ShiftPhase.switching || shift.phase == ShiftPhase.loading;
    return Semantics(
      container: true,
      label: online ? 'You are online' : 'You are offline',
      child: Container(
        padding: const EdgeInsets.all(KeSpace.lg),
        decoration: BoxDecoration(
          color: KeColors.ink,
          borderRadius: BorderRadius.circular(KeRadius.card),
          gradient: const LinearGradient(
            begin: Alignment.topLeft,
            end: Alignment.bottomRight,
            colors: [KeColors.ink, Color(0xFF24224A)],
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                _StatusDot(online: online),
                const SizedBox(width: KeSpace.sm),
                Expanded(
                  child: Text(
                    switch (shift.phase) {
                      ShiftPhase.loading => 'Checking…',
                      ShiftPhase.notApproved => shift.suspended ? 'Account suspended' : 'Not yet approved',
                      _ => online ? 'You are online' : 'You are offline',
                    },
                    style: text.titleLarge?.copyWith(color: KeColors.white),
                  ),
                ),
              ],
            ),
            const SizedBox(height: KeSpace.sm),
            Text(
              online
                  ? 'New orders near you are offered to you. Your location is shared, even with the screen off.'
                  : 'Go online to get orders near you. Your location is only shared while you are online.',
              style: text.bodyMedium?.copyWith(color: const Color(0xFFD4D3E6)),
            ),
            if (online && shift.problem == null) ...[
              const SizedBox(height: KeSpace.md),
              _LastSent(at: shift.lastSentAt, trouble: shift.connectionTrouble),
            ],
            const SizedBox(height: KeSpace.lg),
            if (shift.phase != ShiftPhase.notApproved)
              online
                  ? OutlinedButton(
                      onPressed: busy ? null : controller.goOffline,
                      style: OutlinedButton.styleFrom(
                        backgroundColor: Colors.transparent,
                        foregroundColor: KeColors.white,
                        side: const BorderSide(color: Color(0x66FFFFFF)),
                      ),
                      child: Text(busy ? (shift.phase == ShiftPhase.loading ? 'Checking…' : 'Switching…') : 'Go offline'),
                    )
                  : FilledButton(
                      onPressed: busy ? null : controller.goOnline,
                      style: FilledButton.styleFrom(
                        backgroundColor: KeColors.lime,
                        foregroundColor: KeColors.ink,
                        disabledBackgroundColor: KeColors.lime.withValues(alpha: .5),
                        disabledForegroundColor: KeColors.ink,
                      ),
                      child: Text(busy ? (shift.phase == ShiftPhase.loading ? 'Checking…' : 'Switching…') : 'Go online'),
                    ),
            if (shift.message != null) ...[
              const SizedBox(height: KeSpace.md),
              _Notice(message: shift.message!, onFix: shift.problem != null ? controller.openSettings : null),
            ],
          ],
        ),
      ),
    );
  }
}

class _StatusDot extends StatelessWidget {
  const _StatusDot({required this.online});

  final bool online;

  @override
  Widget build(BuildContext context) {
    return AnimatedContainer(
      duration: const Duration(milliseconds: 200),
      width: 12,
      height: 12,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        color: online ? KeColors.lime : const Color(0xFF8E8DA6),
        boxShadow: online ? [BoxShadow(color: KeColors.lime.withValues(alpha: .45), blurRadius: 8)] : null,
      ),
    );
  }
}

/// "Last sent 12 s ago", refreshed every few seconds.
class _LastSent extends ConsumerStatefulWidget {
  const _LastSent({required this.at, required this.trouble});

  final DateTime? at;
  final bool trouble;

  @override
  ConsumerState<_LastSent> createState() => _LastSentState();
}

class _LastSentState extends ConsumerState<_LastSent> {
  Timer? _tick;

  @override
  void initState() {
    super.initState();
    _tick = Timer.periodic(const Duration(seconds: 5), (_) => setState(() {}));
  }

  @override
  void dispose() {
    _tick?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final at = widget.at;
    final String words;
    if (widget.trouble) {
      words = 'No connection. Trying again…';
    } else if (at == null) {
      words = 'Finding your position…';
    } else {
      final seconds = ref.read(clockProvider)().difference(at).inSeconds;
      words = seconds < 10 ? 'Location sent just now' : 'Location sent ${seconds < 60 ? '$seconds s' : '${seconds ~/ 60} min'} ago';
    }
    return Row(
      children: [
        Icon(widget.trouble ? Icons.cloud_off_rounded : Icons.my_location_rounded,
            size: 16, color: widget.trouble ? const Color(0xFFFFC56B) : KeColors.lime),
        const SizedBox(width: KeSpace.sm),
        Flexible(
          child: Text(words,
              style: Theme.of(context).textTheme.bodySmall?.copyWith(color: const Color(0xFFD4D3E6))),
        ),
      ],
    );
  }
}

class _Notice extends StatelessWidget {
  const _Notice({required this.message, this.onFix});

  final String message;
  final VoidCallback? onFix;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(KeSpace.md),
      decoration: BoxDecoration(color: KeColors.warningSoft, borderRadius: BorderRadius.circular(KeRadius.md)),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(message,
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(color: KeColors.warningInk), key: const Key('shift-message')),
          if (onFix != null)
            TextButton(onPressed: onFix, child: const Text('Open settings')),
        ],
      ),
    );
  }
}

class _ApplicationCard extends StatelessWidget {
  const _ApplicationCard();

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(KeSpace.lg),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Your application', style: text.titleMedium),
            const SizedBox(height: KeSpace.sm),
            Text('Finish or check your courier application. Once it is approved, you can go online here.',
                style: text.bodyMedium?.copyWith(color: KeColors.mutedInk)),
          ],
        ),
      ),
    );
  }
}

class _SiteTile extends StatelessWidget {
  const _SiteTile({required this.icon, required this.title, required this.path, this.subtitle});

  final IconData icon;
  final String title;
  final String? subtitle;
  final String path;

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Card(
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: () => context.push('/site', extra: path),
        child: ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 64),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: KeSpace.lg, vertical: KeSpace.md),
            child: Row(
              children: [
                Container(
                  width: 40,
                  height: 40,
                  decoration: BoxDecoration(color: KeColors.indigoSoft, borderRadius: BorderRadius.circular(KeRadius.sm)),
                  child: Icon(icon, color: KeColors.indigo, size: 22),
                ),
                const SizedBox(width: KeSpace.md),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(title, style: text.titleMedium),
                      if (subtitle != null) Text(subtitle!, style: text.bodySmall),
                    ],
                  ),
                ),
                const Icon(Icons.chevron_right_rounded, color: KeColors.muted),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
