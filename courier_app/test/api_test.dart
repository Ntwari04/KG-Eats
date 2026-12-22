import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:kigali_eats_courier/core/api.dart';

void main() {
  late List<http.Request> sent;

  CourierApi api(int status, Object? body, {String? token = 'tok'}) {
    sent = [];
    return CourierApi(
      baseUrl: 'http://127.0.0.1:8012',
      token: token,
      client: MockClient((request) async {
        sent.add(request);
        return http.Response(body == null ? '' : jsonEncode(body), status,
            headers: {'content-type': 'application/json'});
      }),
    );
  }

  test('signing in sends the phone and code and returns the token and role', () async {
    final client = api(200, {'token': 'abc', 'user_id': 'u1', 'role': 'courier'}, token: null);
    final result = await client.verify('0788123456', '123456');
    expect(result.token, 'abc');
    expect(result.role, 'courier');
    expect(sent.single.url.path, '/auth/verify');
    expect(jsonDecode(sent.single.body), {'phone': '0788123456', 'code': '123456'});
    expect(sent.single.headers.containsKey('Authorization'), isFalse);
  });

  test('a position goes with the bearer token, six decimals and whole metres', () async {
    final client = api(200, {'ok': true});
    await client.sendPosition(-1.94412345678, 30.06191234, accuracy: 12.6);
    final request = sent.single;
    expect(request.method, 'POST');
    expect(request.url.path, '/courier/position');
    expect(request.headers['Authorization'], 'Bearer tok');
    expect(jsonDecode(request.body), {'lat': -1.944123, 'lng': 30.061912, 'accuracy_m': 13});
  });

  test('a bad accuracy is left out rather than sent', () async {
    final client = api(200, {'ok': true});
    await client.sendPosition(-1.9, 30.1, accuracy: double.nan);
    expect(jsonDecode(sent.single.body), {'lat': -1.9, 'lng': 30.1});
  });

  test('the online state is read from the server', () async {
    final state = await api(200, {'online': true, 'may_go_online': true, 'status': 'approved', 'on_delivery': true})
        .onlineState();
    expect(state.onDelivery, isTrue);
    expect(state.online, isTrue);
    expect(state.mayGoOnline, isTrue);
    expect(state.status, 'approved');
    expect(sent.single.url.path, '/courier/online');
  });

  test('a refusal carries the status and the server words', () async {
    final client = api(409, {'detail': 'You are offline, so your location is not shared.'});
    final error = await client.sendPosition(1, 2).then<ApiException?>((_) => null, onError: (Object e) => e as ApiException);
    expect(error!.offline, isTrue);
    expect(error.message, 'You are offline, so your location is not shared.');
  });

  test('a refusal without words gets a plain sentence', () async {
    final error = await api(401, null).onlineState().then<ApiException?>((_) => null, onError: (Object e) => e as ApiException);
    expect(error!.signedOut, isTrue);
    expect(error.message, 'Please sign in again.');
  });

  test('no connection is status 0', () async {
    final client = CourierApi(
      baseUrl: 'http://127.0.0.1:8012',
      client: MockClient((_) async => throw http.ClientException('down')),
    );
    final error = await client.onlineState().then<ApiException?>((_) => null, onError: (Object e) => e as ApiException);
    expect(error!.noConnection, isTrue);
  });

  test('signing out never throws', () async {
    await api(500, null).signOut();
    expect(sent.single.url.path, '/auth/sign-out');
  });
}
