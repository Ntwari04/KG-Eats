// The two platforms' project files.
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

String read(String path) => File(path).readAsStringSync();

void main() {
  test('Android asks for the internet and location while in use, and never in the background', () {
    final manifest = read('android/app/src/main/AndroidManifest.xml');
    for (final name in ['INTERNET', 'ACCESS_FINE_LOCATION', 'ACCESS_COARSE_LOCATION']) {
      expect(manifest, contains('android.permission.$name'));
    }
    expect(manifest, isNot(contains('BACKGROUND_LOCATION')));
    expect(manifest, isNot(contains('FOREGROUND_SERVICE')));
    expect(manifest, contains('android:label="Kigali Eats"'));
    expect(manifest, isNot(contains('usesCleartextTraffic'))); // only debug builds may speak plain http
  });

  test('the iPhone app says why it asks for location, and only while in use', () {
    final plist = read('ios/Runner/Info.plist');
    expect(plist, contains('NSLocationWhenInUseUsageDescription'));
    expect(plist, isNot(contains('NSLocationAlways')));
    expect(plist, isNot(contains('UIBackgroundModes')));
    expect(plist, isNot(contains('UIInterfaceOrientationLandscape')));
    final project = read('ios/Runner.xcodeproj/project.pbxproj');
    expect(project, contains('TARGETED_DEVICE_FAMILY = 1;'));
    final targets = RegExp(r'IPHONEOS_DEPLOYMENT_TARGET = (\d+)').allMatches(project).map((m) => int.parse(m[1]!));
    expect(targets, everyElement(greaterThanOrEqualTo(15)));
  });

  test('Android release is signed with the keystore named in key.properties, which git never sees', () {
    final gradle = read('android/app/build.gradle.kts');
    expect(gradle, contains('key.properties'));
    expect(gradle, contains('create("release")'));
    expect(read('android/.gitignore'), contains('key.properties'));
  });
}
