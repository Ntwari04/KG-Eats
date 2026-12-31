import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_android/webview_flutter_android.dart';
import 'package:webview_flutter_wkwebview/webview_flutter_wkwebview.dart';

import 'back_swipe.dart';
import 'file_chooser.dart';
import 'theme.dart';

/// Whether an address belongs to the site itself; anything else opens in the phone's own apps.
bool isOnSite(Uri uri, Uri site) =>
    (uri.scheme == 'http' || uri.scheme == 'https') && uri.host == site.host && uri.port == site.port;

/// One of the Kigali Eats sites inside an app, signed in with the app's token.
class SiteView extends StatefulWidget {
  const SiteView({
    super.key,
    required this.site,
    required this.path,
    required this.token,
    required this.cookieNames,
    required this.agentMark,
    this.showAppBar = true,
    this.signedOutPaths = const {},
    this.onSignedOut,
    this.onPageFinished,
    this.askLocation,
    this.extraCookies = const {},
  });

  final Uri site;
  final String path;
  final String? token;
  final List<String> cookieNames;
  final Map<String, String> extraCookies; // set once, beside the sign-in cookie
  final String agentMark;
  final bool showAppBar; // the courier app has its own bar; the customer site brings its own navigation
  final Set<String> signedOutPaths; // the site sends people here once their session has ended
  final VoidCallback? onSignedOut;
  final VoidCallback? onPageFinished;
  final Future<bool> Function()? askLocation; // Android: the page asks where the phone is (iPhone asks by itself)

  @override
  State<SiteView> createState() => _SiteViewState();
}

class _SiteViewState extends State<SiteView> {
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
    final cookies = WebViewCookieManager();
    final token = widget.token;
    if (token != null) {
      for (final name in widget.cookieNames) {
        await cookies.setCookie(WebViewCookie(name: name, value: token, domain: widget.site.host, path: '/'));
      }
    }
    for (final extra in widget.extraCookies.entries) {
      await cookies.setCookie(WebViewCookie(name: extra.key, value: extra.value, domain: widget.site.host, path: '/'));
    }
    final web = WebViewController()..setJavaScriptMode(JavaScriptMode.unrestricted);
    final agent = await web.getUserAgent();
    await web.setUserAgent('${agent ?? 'Mozilla/5.0'} ${widget.agentMark}');
    await web.setBackgroundColor(KeColors.cloud);
    final platform = web.platform;
    if (platform is AndroidWebViewController) {
      await platform.setOnShowFileSelector((params) => chooseImages(params.acceptTypes));
      final ask = widget.askLocation;
      if (ask != null) {
        await platform.setGeolocationPermissionsPromptCallbacks(
          onShowPrompt: (request) async {
            final ours = isOnSite(Uri.parse(request.origin), widget.site); // only our own site may ask
            return GeolocationPermissionsResponse(allow: ours && await ask(), retain: false);
          },
        );
      }
    } else if (platform is WebKitWebViewController) {
      await platform.setAllowsBackForwardNavigationGestures(true);
    }
    await web.setNavigationDelegate(NavigationDelegate(
      onProgress: (p) => mounted ? setState(() => _progress = p) : null,
      onUrlChange: (_) => _checkHistory(web),
      onPageFinished: (url) async {
        await _checkHistory(web);
        final title = await web.getTitle();
        if (mounted) setState(() => _title = (title == null || title.isEmpty) ? 'Kigali Eats' : title);
        final uri = Uri.tryParse(url);
        if (uri != null && isOnSite(uri, widget.site) && widget.signedOutPaths.contains(uri.path)) {
          widget.onSignedOut?.call();
        }
        widget.onPageFinished?.call();
      },
      onWebResourceError: (error) {
        if (error.isForMainFrame == true && mounted) {
          setState(() => _failed = 'We could not open this page. Check your connection and try again.');
        }
      },
      onNavigationRequest: (request) {
        final uri = Uri.tryParse(request.url);
        if (uri == null) return NavigationDecision.prevent;
        if (isOnSite(uri, widget.site)) return NavigationDecision.navigate;
        // tel: for the Call button, geo: and map links, WhatsApp, anything else outside the site
        launchUrl(uri, mode: LaunchMode.externalApplication);
        return NavigationDecision.prevent;
      },
    ));
    await web.loadRequest(widget.site.replace(path: widget.path));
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
    final body = _failed != null
        ? _Failed(message: _failed!, onRetry: _reload)
        : web == null
            ? const Center(child: CircularProgressIndicator(color: KeColors.indigo))
            : WebViewWidget(controller: web);
    return PopScope(
      canPop: canSwipeBack(defaultTargetPlatform, canGoBack: _canGoBack),
      onPopInvokedWithResult: (didPop, _) async {
        if (didPop) return;
        if (web != null && await web.canGoBack()) {
          await web.goBack();
        } else if (context.mounted && Navigator.of(context).canPop()) {
          Navigator.of(context).pop();
        } else {
          await SystemNavigator.pop(); // nothing left to go back to: leave the app
        }
      },
      child: Scaffold(
        appBar: widget.showAppBar
            ? AppBar(
                title: Text(_title, overflow: TextOverflow.ellipsis),
                actions: [IconButton(tooltip: 'Reload', onPressed: _reload, icon: const Icon(Icons.refresh_rounded))],
                bottom: _progress > 0 && _progress < 100
                    ? PreferredSize(
                        preferredSize: const Size.fromHeight(2),
                        child: LinearProgressIndicator(value: _progress / 100, minHeight: 2, color: KeColors.indigo),
                      )
                    : null,
              )
            : null,
        body: widget.showAppBar ? body : SafeArea(child: body),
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
