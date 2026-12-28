import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_android/webview_flutter_android.dart';
import 'package:webview_flutter_wkwebview/webview_flutter_wkwebview.dart';

import '../../app/theme.dart';
import '../../core/config.dart';
import '../auth/session.dart';
import '../shift/shift_controller.dart';
import 'back_swipe.dart';
import 'file_chooser.dart';

/// The courier site (offers, the delivery in hand, earnings, profile) inside the app, signed in with the app's
/// token. It sees the app in the user agent, so it leaves location sharing to the app (app/web/routes.py).
/// Phone calls and maps open in the phone's own apps.
class SiteScreen extends ConsumerStatefulWidget {
  const SiteScreen({super.key, required this.path});

  final String path;

  @override
  ConsumerState<SiteScreen> createState() => _SiteScreenState();
}

class _SiteScreenState extends ConsumerState<SiteScreen> {
  WebViewController? _web;
  int _progress = 0;
  String? _failed;
  String _title = 'Kigali Eats';
  bool _canGoBack = false;

  @override
  void initState() {
    super.initState();
    _open();
  }

  Future<void> _open() async {
    final token = ref.read(sessionProvider).value?.token;
    final site = Uri.parse(courierSiteUrl);
    final cookies = WebViewCookieManager();
    if (token != null) {
      // the courier site's own cookie, and the one a single all-in-one server reads
      for (final name in ['ke_session_courier', 'ke_session']) {
        await cookies.setCookie(WebViewCookie(name: name, value: token, domain: site.host, path: '/'));
      }
    }
    final web = WebViewController()..setJavaScriptMode(JavaScriptMode.unrestricted);
    final agent = await web.getUserAgent();
    await web.setUserAgent('${agent ?? 'Mozilla/5.0'} $appAgentMark');
    await web.setBackgroundColor(KeColors.cloud);
    final platform = web.platform;
    if (platform is AndroidWebViewController) {
      await platform.setOnShowFileSelector((params) => chooseImages(params.acceptTypes));
    } else if (platform is WebKitWebViewController) {
      await platform.setAllowsBackForwardNavigationGestures(true);
    }
    await web.setNavigationDelegate(NavigationDelegate(
      onProgress: (p) => mounted ? setState(() => _progress = p) : null,
      onUrlChange: (_) => _checkHistory(web),
      onPageFinished: (_) async {
        await _checkHistory(web);
        final title = await web.getTitle();
        if (mounted) setState(() => _title = (title == null || title.isEmpty) ? 'Kigali Eats' : title);
        // a change of online state on the site (its own switch) shows on the home screen too
        ref.read(shiftProvider.notifier).refresh();
      },
      onWebResourceError: (error) {
        if (error.isForMainFrame == true && mounted) {
          setState(() => _failed = 'We could not open this page. Check your connection and try again.');
        }
      },
      onNavigationRequest: (request) {
        final uri = Uri.tryParse(request.url);
        if (uri == null) return NavigationDecision.prevent;
        final ours = (uri.scheme == 'http' || uri.scheme == 'https') && uri.host == site.host && uri.port == site.port;
        if (ours) return NavigationDecision.navigate;
        // tel: for the Call button, geo: and map links for Navigate, anything else outside the site
        launchUrl(uri, mode: LaunchMode.externalApplication);
        return NavigationDecision.prevent;
      },
    ));
    await web.loadRequest(siteUri(widget.path));
    if (mounted) setState(() => _web = web);
  }

  Future<void> _checkHistory(WebViewController web) async {
    final canGoBack = await web.canGoBack();
    if (mounted && canGoBack != _canGoBack) setState(() => _canGoBack = canGoBack);
  }

  Future<void> _reload() async {
    setState(() => _failed = null);
    await _web?.reload();
  }

  @override
  Widget build(BuildContext context) {
    final web = _web;
    return PopScope(
      canPop: canSwipeBack(defaultTargetPlatform, canGoBack: _canGoBack),
      onPopInvokedWithResult: (didPop, _) async {
        if (didPop) return;
        if (web != null && await web.canGoBack()) {
          await web.goBack();
        } else if (context.mounted) {
          Navigator.of(context).pop();
        }
      },
      child: Scaffold(
        appBar: AppBar(
          title: Text(_title, overflow: TextOverflow.ellipsis),
          actions: [IconButton(tooltip: 'Reload', onPressed: _reload, icon: const Icon(Icons.refresh_rounded))],
          bottom: _progress > 0 && _progress < 100
              ? PreferredSize(
                  preferredSize: const Size.fromHeight(2),
                  child: LinearProgressIndicator(value: _progress / 100, minHeight: 2, color: KeColors.indigo),
                )
              : null,
        ),
        body: _failed != null
            ? _Failed(message: _failed!, onRetry: _reload)
            : web == null
                ? const Center(child: CircularProgressIndicator(color: KeColors.indigo))
                : WebViewWidget(controller: web),
      ),
    );
  }
}

class _Failed extends StatelessWidget {
  const _Failed({required this.message, required this.onRetry});

  final String message;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(KeSpace.xl),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Icon(Icons.wifi_off_rounded, size: 40, color: KeColors.muted),
            const SizedBox(height: KeSpace.md),
            Text(message, textAlign: TextAlign.center, style: Theme.of(context).textTheme.bodyMedium),
            const SizedBox(height: KeSpace.lg),
            SizedBox(width: 200, child: FilledButton(onPressed: onRetry, child: const Text('Try again'))),
          ],
        ),
      ),
    );
  }
}
