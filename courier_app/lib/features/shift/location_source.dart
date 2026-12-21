import 'dart:async';
import 'dart:io' show Platform;

import 'package:geolocator/geolocator.dart';
import 'package:permission_handler/permission_handler.dart';

import '../../core/config.dart';

class Fix {
  const Fix(this.lat, this.lng, [this.accuracy]);

  final double lat;
  final double lng;
  final double? accuracy;
}

enum LocationProblem { serviceOff, denied, deniedForever }

/// Where the phone is, while online. On Android it runs as a foreground service with a notification, so it keeps
/// going with the screen off and the app in the background; that is what a browser could not do.
abstract interface class LocationSource {
  /// null when location may be used; otherwise what stops it.
  Future<LocationProblem?> prepare();

  Stream<Fix> watch();

  Future<void> openSettings(LocationProblem problem);
}

class DeviceLocationSource implements LocationSource {
  @override
  Future<LocationProblem?> prepare() async {
    if (!await Geolocator.isLocationServiceEnabled()) return LocationProblem.serviceOff;
    var permission = await Geolocator.checkPermission();
    if (permission == LocationPermission.denied) permission = await Geolocator.requestPermission();
    if (permission == LocationPermission.deniedForever) return LocationProblem.deniedForever;
    if (permission == LocationPermission.denied) return LocationProblem.denied;
    if (Platform.isAndroid) {
      // Android 13+: without this the "sharing your location" notification is hidden. Sharing still works.
      await Permission.notification.request();
    }
    return null;
  }

  @override
  Stream<Fix> watch() {
    final LocationSettings settings;
    if (Platform.isAndroid) {
      settings = AndroidSettings(
        accuracy: LocationAccuracy.high,
        distanceFilter: 0,
        intervalDuration: positionInterval,
        foregroundNotificationConfig: const ForegroundNotificationConfig(
          notificationTitle: 'You are online',
          notificationText: 'Kigali Eats is sharing your location. Go offline in the app to stop.',
          notificationChannelName: 'Location while online',
          enableWakeLock: true,
          setOngoing: true,
        ),
      );
    } else if (Platform.isIOS) {
      settings = AppleSettings(
        accuracy: LocationAccuracy.high,
        distanceFilter: 0,
        activityType: ActivityType.automotiveNavigation,
        pauseLocationUpdatesAutomatically: false,
        showBackgroundLocationIndicator: true,
        allowBackgroundLocationUpdates: true,
      );
    } else {
      settings = const LocationSettings(accuracy: LocationAccuracy.high);
    }
    return Geolocator.getPositionStream(locationSettings: settings)
        .map((p) => Fix(p.latitude, p.longitude, p.accuracy));
  }

  @override
  Future<void> openSettings(LocationProblem problem) async {
    if (problem == LocationProblem.serviceOff) {
      await Geolocator.openLocationSettings();
    } else {
      await Geolocator.openAppSettings();
    }
  }
}
