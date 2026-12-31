// The phone-specific parts: choosing a photo on Android, swipe back on iPhone, and the two platforms' project files.
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kigali_eats_courier/features/site/back_swipe.dart';
import 'package:kigali_eats_courier/features/site/file_chooser.dart';

String read(String path) => File(path).readAsStringSync();

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  group('file chooser', () {
    final calls = <MethodCall>[];
    void answer(Future<Object?> Function() reply) => messenger.setMockMethodCallHandler(filesChannel, (call) {
          calls.add(call);
          return reply();
        });

    tearDown(() {
      calls.clear();
      messenger.setMockMethodCallHandler(filesChannel, null);
    });

    test('passes the accepted types to the phone and returns what was chosen', () async {
      answer(() async => ['content://media/photo/1']);
      expect(await chooseImages(['image/jpeg', 'image/png', '']), ['content://media/photo/1']);
      expect(calls.single.method, 'pickImages');
      expect(calls.single.arguments, {'types': ['image/jpeg', 'image/png']});
    });

    test('asks for any image when the page names no type', () async {
      answer(() async => <String>[]);
      expect(await chooseImages([]), isEmpty);
      expect(calls.single.arguments, {'types': ['image/*']});
    });

    test('a chooser that fails or returns nothing chooses nothing', () async {
      answer(() async => throw PlatformException(code: 'busy'));
      expect(await chooseImages(['image/*']), isEmpty);
      answer(() async => null);
      expect(await chooseImages(['image/*']), isEmpty);
    });

    test('the web view and the Android activity are wired to it', () {
      expect(read('../mobile_shared/lib/src/site_view.dart'), contains('setOnShowFileSelector'));
      final activity = read('android/app/src/main/kotlin/rw/kigalieats/kigali_eats_courier/MainActivity.kt');
      expect(activity, contains('"ke/files"'));
      expect(activity, contains('"pickImages"'));
      expect(activity, contains('ACTION_GET_CONTENT'));
    });
  });

  test('only an iPhone at the first page of the site may swipe back to the app', () {
    expect(canSwipeBack(TargetPlatform.iOS, canGoBack: false), isTrue);
    expect(canSwipeBack(TargetPlatform.iOS, canGoBack: true), isFalse);
    expect(canSwipeBack(TargetPlatform.android, canGoBack: false), isFalse);
    expect(read('../mobile_shared/lib/src/site_view.dart'), contains('setAllowsBackForwardNavigationGestures(true)'));
  });

  group('iPhone project', () {
    final plist = read('ios/Runner/Info.plist');

    test('targets iOS 15 or later, the oldest current Xcode builds for', () {
      final project = read('ios/Runner.xcodeproj/project.pbxproj');
      final targets = RegExp(r'IPHONEOS_DEPLOYMENT_TARGET = (\d+)').allMatches(project).map((m) => int.parse(m[1]!));
      expect(targets, isNotEmpty);
      expect(targets, everyElement(greaterThanOrEqualTo(15)));
    });

    test('says why the camera is used', () => expect(plist, contains('NSCameraUsageDescription')));

    test('is an upright iPhone app', () {
      expect(plist, isNot(contains('UIInterfaceOrientationLandscape')));
      expect(plist, isNot(contains('~ipad')));
      final project = read('ios/Runner.xcodeproj/project.pbxproj');
      expect(project, contains('TARGETED_DEVICE_FAMILY = 1;'));
      expect(project, isNot(contains('TARGETED_DEVICE_FAMILY = "1,2";')));
    });

    test('has an opaque 1024 px icon, as the App Store requires', () {
      final png = File('ios/Runner/Assets.xcassets/AppIcon.appiconset/Icon-App-1024x1024@1x.png').readAsBytesSync();
      final header = ByteData.sublistView(png, 16, 26);
      expect(header.getUint32(0), 1024);
      expect(header.getUint32(4), 1024);
      expect(header.getUint8(9), 2, reason: 'RGB with no transparency');
    });

    test('starts on Soft Cloud, not white', () {
      expect(read('ios/Runner/Base.lproj/LaunchScreen.storyboard'), contains('red="0.972'));
    });
  });

  test('Codemagic checks and builds the app and holds no secret', () {
    final yaml = read('../codemagic.yaml');
    for (final part in ['working_directory: courier_app', 'flutter analyze', 'flutter test', 'flutter build ios', '--no-codesign']) {
      expect(yaml, contains(part));
    }
    expect(yaml, isNot(matches(RegExp('PRIVATE KEY|password:', caseSensitive: false))));
  });

  test('the sideload build makes an .ipa for a site named in Codemagic, never a placeholder', () {
    final yaml = read('../codemagic.yaml').replaceAll('\r', '');
    final sideload = yaml.substring(yaml.indexOf('courier-ios-sideload:'));
    for (final part in ['- courier', 'https://*', 'Payload', '.ipa', '--no-codesign']) {
      expect(sideload, contains(part));
    }
    expect(sideload, isNot(contains('example.rw')));
  });

  test('Android release is signed with the keystore named in key.properties, which git never sees', () {
    final gradle = read('android/app/build.gradle.kts');
    expect(gradle, contains('key.properties'));
    expect(gradle, contains('create("release")'));
    expect(read('android/.gitignore'), contains('key.properties'));
  });
}
