import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// Keeps the sign-in token between launches. On the phone it is encrypted (Android Keystore, iOS Keychain).
abstract interface class TokenStore {
  Future<String?> read();
  Future<void> write(String token);
  Future<void> clear();
}

class SecureTokenStore implements TokenStore {
  SecureTokenStore({required this.key, FlutterSecureStorage? storage})
      : _storage = storage ?? const FlutterSecureStorage();

  final String key; // each app keeps its own
  final FlutterSecureStorage _storage;

  @override
  Future<String?> read() => _storage.read(key: key);

  @override
  Future<void> write(String token) => _storage.write(key: key, value: token);

  @override
  Future<void> clear() => _storage.delete(key: key);
}

class MemoryTokenStore implements TokenStore {
  MemoryTokenStore([this._token]);

  String? _token;

  @override
  Future<String?> read() async => _token;

  @override
  Future<void> write(String token) async => _token = token;

  @override
  Future<void> clear() async => _token = null;
}
