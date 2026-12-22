import 'dart:convert';

import 'package:http/http.dart' as http;

/// A refused request, with the server's words when it gave some.
class ApiException implements Exception {
  ApiException(this.status, this.message);

  final int status; // 0: no connection
  final String message;

  bool get signedOut => status == 401;
  bool get offline => status == 409; // POST /courier/position while offline
  bool get noConnection => status == 0;

  @override
  String toString() => 'ApiException($status, $message)';
}

class SignInResult {
  const SignInResult({required this.token, required this.role});

  final String token;
  final String role; // courier, or customer while an application waits
}

class OnlineState {
  const OnlineState({required this.online, required this.mayGoOnline, required this.status, this.onDelivery = false});

  final bool online;
  final bool mayGoOnline;
  final String status; // approved, pending, suspended...
  final bool onDelivery; // carrying an order: its location is still shared, online or not
}

/// The Kigali Eats courier API (app/api.py). Every call but sign-in sends the bearer token.
class CourierApi {
  CourierApi({required this.baseUrl, http.Client? client, this.token}) : _client = client ?? http.Client();

  final String baseUrl;
  final http.Client _client;
  String? token;

  static const _timeout = Duration(seconds: 20);

  Map<String, String> get _headers => {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        if (token != null) 'Authorization': 'Bearer $token',
      };

  Future<Map<String, dynamic>> _send(String method, String path, [Object? body]) async {
    final uri = Uri.parse(baseUrl).replace(path: path);
    http.Response response;
    try {
      final request = http.Request(method, uri)..headers.addAll(_headers);
      if (body != null) request.body = jsonEncode(body);
      response = await http.Response.fromStream(await _client.send(request).timeout(_timeout));
    } on Exception {
      throw ApiException(0, 'No connection. Check your internet and try again.');
    }
    Object? data;
    try {
      data = response.body.isEmpty ? null : jsonDecode(response.body);
    } on FormatException {
      data = null;
    }
    if (response.statusCode >= 200 && response.statusCode < 300) {
      return data is Map<String, dynamic> ? data : <String, dynamic>{};
    }
    final detail = data is Map && data['detail'] is String ? data['detail'] as String : null;
    throw ApiException(response.statusCode, detail ?? _fallback(response.statusCode));
  }

  static String _fallback(int status) => switch (status) {
        401 => 'Please sign in again.',
        403 => 'This account cannot do that.',
        429 => 'Too many tries. Wait a little and try again.',
        _ => 'Something went wrong. Try again.',
      };

  Future<void> requestCode(String phone) => _send('POST', '/auth/request-code', {'phone': phone});

  Future<SignInResult> verify(String phone, String code) async {
    final data = await _send('POST', '/auth/verify', {'phone': phone, 'code': code});
    final token = data['token'], role = data['role'];
    if (token is! String || role is! String) throw ApiException(500, 'Something went wrong. Try again.');
    return SignInResult(token: token, role: role);
  }

  /// The signed-in person's role.
  Future<String> me() async {
    final data = await _send('GET', '/me');
    return data['role'] is String ? data['role'] as String : '';
  }

  Future<OnlineState> onlineState() async {
    final data = await _send('GET', '/courier/online');
    return OnlineState(
      online: data['online'] == true,
      mayGoOnline: data['may_go_online'] == true,
      status: data['status'] is String ? data['status'] as String : '',
      onDelivery: data['on_delivery'] == true,
    );
  }

  Future<bool> setOnline(bool online) async {
    final data = await _send('PATCH', '/courier/online', {'online': online});
    return data['online'] == true;
  }

  /// Coordinates with 6 decimals (about 10 cm), as the web page sends them.
  Future<void> sendPosition(double lat, double lng, {double? accuracy}) => _send('POST', '/courier/position', {
        'lat': double.parse(lat.toStringAsFixed(6)),
        'lng': double.parse(lng.toStringAsFixed(6)),
        if (accuracy != null && accuracy.isFinite && accuracy >= 0) 'accuracy_m': accuracy.round(),
      });

  Future<void> signOut() async {
    try {
      await _send('POST', '/auth/sign-out');
    } on ApiException {
      // signing out here never fails: the token is forgotten on the phone either way
    }
  }
}
