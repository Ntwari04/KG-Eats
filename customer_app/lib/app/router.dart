import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:ke_shared/ke_shared.dart';

import '../features/auth/session.dart';
import '../features/site/home_screen.dart';

/// Signed out: phone and code. Signed in: the Kigali Eats site. The session decides.
final routerProvider = Provider<GoRouter>((ref) {
  final refresh = ValueNotifier<int>(0);
  ref.listen(sessionProvider, (_, _) => refresh.value++);
  ref.onDispose(refresh.dispose);
  return GoRouter(
    initialLocation: '/',
    refreshListenable: refresh,
    redirect: (context, state) {
      final session = ref.read(sessionProvider);
      if (session.isLoading) return state.matchedLocation == '/' ? null : '/';
      final atSignIn = const {'/welcome', '/register', '/sign-in', '/verify'}.contains(state.matchedLocation);
      if (session.value == null) return atSignIn ? null : '/welcome';
      if (atSignIn || state.matchedLocation == '/') return '/home';
      return null;
    },
    routes: [
      GoRoute(
        path: '/',
        builder: (context, state) =>
            const Scaffold(body: Center(child: CircularProgressIndicator(color: KeColors.indigo))),
      ),
      GoRoute(
        path: '/welcome',
        builder: (context, state) => WelcomeScreen(
          brand: 'Kigali Eats',
          heading: 'Food from Kigali kitchens',
          intro: 'Order from restaurants near you and follow your delivery.',
          onCreate: () => context.push('/register'),
          onSignIn: () => context.push('/sign-in'),
        ),
      ),
      GoRoute(
        path: '/register',
        builder: (context, state) => PhoneScreen(
          brand: 'Kigali Eats',
          heading: 'Create your account',
          intro: 'We send a 6-digit code by text message to confirm your mobile number.',
          requestCode: (phone) => ref.read(sessionProvider.notifier).requestCode(phone),
          onDetails: (name, email) => ref.read(sessionProvider.notifier).details = (name: name, email: email),
          onSent: (phone) => context.push('/verify', extra: phone),
        ),
      ),
      GoRoute(
        path: '/sign-in',
        builder: (context, state) => PhoneScreen(
          brand: 'Kigali Eats',
          heading: 'Welcome back',
          intro: 'Sign in with your mobile number. We send you a 6-digit code by text message.',
          requestCode: (phone) => ref.read(sessionProvider.notifier).requestCode(phone),
          onSent: (phone) => context.push('/verify', extra: phone),
        ),
      ),
      GoRoute(
        path: '/verify',
        builder: (context, state) => CodeScreen(
          phone: state.extra is String ? state.extra as String : '',
          refused: 'This number is not a customer account. Use the courier app or the restaurant site.',
          verify: (phone, code) => ref.read(sessionProvider.notifier).verify(phone, code),
        ),
      ),
      GoRoute(path: '/home', builder: (context, state) => const HomeScreen()),
    ],
  );
});
