import 'package:flutter/services.dart';

/// Android's web view shows nothing for `<input type="file">` until the app answers. MainActivity.kt opens the phone's
/// own picker and returns what was chosen. (iPhone's web view does this by itself.)
const filesChannel = MethodChannel('ke/files');

/// The chosen images as content URIs; empty when nothing was chosen or the picker could not open.
Future<List<String>> chooseImages(List<String> acceptTypes) async {
  final types = acceptTypes.where((t) => t.isNotEmpty).toList();
  try {
    final chosen = await filesChannel.invokeListMethod<String>('pickImages', {
      'types': types.isEmpty ? ['image/*'] : types,
    });
    return chosen ?? const [];
  } on PlatformException {
    return const [];
  }
}
