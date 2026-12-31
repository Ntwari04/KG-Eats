import 'package:ke_shared/ke_shared.dart';

export 'package:ke_shared/ke_shared.dart' show ApiException, SignInResult;

class OnlineState {
  const OnlineState({required this.online, required this.mayGoOnline, required this.status, this.onDelivery = false});

  final bool online;
  final bool mayGoOnline;
  final String status; // approved, pending, suspended...
  final bool onDelivery; // carrying an order: its location is still shared, online or not
}

/// The Kigali Eats courier API (app/api.py).
class CourierApi extends KeApi {
  CourierApi({required super.baseUrl, super.client, super.token});

  Future<OnlineState> onlineState() async {
    final data = await send('GET', '/courier/online');
    return OnlineState(
      online: data['online'] == true,
      mayGoOnline: data['may_go_online'] == true,
      status: data['status'] is String ? data['status'] as String : '',
      onDelivery: data['on_delivery'] == true,
    );
  }

  Future<bool> setOnline(bool online) async {
    final data = await send('PATCH', '/courier/online', {'online': online});
    return data['online'] == true;
  }

  /// Coordinates with 6 decimals (about 10 cm), as the web page sends them.
  Future<void> sendPosition(double lat, double lng, {double? accuracy}) => send('POST', '/courier/position', {
        'lat': double.parse(lat.toStringAsFixed(6)),
        'lng': double.parse(lng.toStringAsFixed(6)),
        if (accuracy != null && accuracy.isFinite && accuracy >= 0) 'accuracy_m': accuracy.round(),
      });
}
