import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:ke_shared/ke_shared.dart' show WelcomeScreen;

import '../features/auth/session.dart';
import '../features/auth/sign_in_screen.dart';
import '../features/auth/verify_screen.dart';
import '../features/shift/home_screen.dart';
import 'providers.dart';
import 'theme.dart';

/// Signed out: sign-in and the code screen. Signed in: home and the courier site. The session decides.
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
      final signedIn = session.value != null;
      final atSignIn = const {'/welcome', '/register', '/sign-in', '/verify'}.contains(state.matchedLocation);
      if (!signedIn) return atSignIn ? null : '/welcome';
      if (atSignIn || state.matchedLocation == '/') return '/home';
      return null;
    },
    routes: [
      GoRoute(path: '/', builder: (context, state) => const _Starting()),
      GoRoute(
        path: '/welcome',
        builder: (context, state) => WelcomeScreen(
          brand: 'Kigali Eats Courier',
          heading: 'Deliver with Kigali Eats',
          intro: 'Apply to deliver, or sign in to start your shift.',
          onCreate: () => context.push('/register'),
          onSignIn: () => context.push('/sign-in'),
        ),
      ),
      GoRoute(path: '/register', builder: (context, state) => const RegisterScreen()),
      GoRoute(path: '/sign-in', builder: (context, state) => const SignInScreen()),
      GoRoute(
        path: '/verify',
        builder: (context, state) => VerifyScreen(phone: state.extra is String ? state.extra as String : ''),
      ),
      GoRoute(path: '/home', builder: (context, state) => const HomeScreen()),
      GoRoute(
        path: '/site',
        builder: (context, state) =>
            ref.read(siteBuilderProvider)(state.extra is String ? state.extra as String : '/app/courier/offers'),
      ),
    ],
  );
});

class _Starting extends StatelessWidget {
  const _Starting();

  @override
  Widget build(BuildContext context) =>
      const Scaffold(body: Center(child: CircularProgressIndicator(color: KeColors.indigo)));
}
