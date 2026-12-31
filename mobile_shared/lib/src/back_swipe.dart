import 'package:flutter/foundation.dart';

/// On iPhone the edge swipe leaves the site screen only from its first page; deeper in, the web view's own swipe goes
/// back a page. Android keeps its back button handling.
bool canSwipeBack(TargetPlatform platform, {required bool canGoBack}) => platform == TargetPlatform.iOS && !canGoBack;
