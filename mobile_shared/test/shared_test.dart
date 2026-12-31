import 'package:flutter_test/flutter_test.dart';
import 'package:ke_shared/ke_shared.dart';

void main() {
  test('only the site itself stays inside the app', () {
    final site = Uri.parse('https://eats.example.test');
    expect(isOnSite(Uri.parse('https://eats.example.test/app/orders'), site), isTrue);
    for (final out in [
      'https://eats.example.test.evil.test/app/',
      'https://eats.example.test:8443/app/',
      'https://wa.me/250788000000',
      'tel:+250788000000',
      'javascript:alert(1)',
    ]) {
      expect(isOnSite(Uri.parse(out), site), isFalse, reason: out);
    }
  });
}
