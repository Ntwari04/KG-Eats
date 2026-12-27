"""Ages and date limits follow the date in Kigali, not in UTC: late in the evening UTC it is already tomorrow there."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import test_web  # noqa: E402  (the module, so its own tests are not collected here again)


@unittest.skipUnless(test_web.READY, test_web.SKIP)
class LocalDateTests(test_web.PageHarness, unittest.TestCase):
    URL = '/app/more/personal'

    def verified(self):
        b = self.browser()
        b.post(f'{self.URL}/verify/send')
        r = b.post(f'{self.URL}/verify', data={'code': self.sender.last(b.phone)})
        self.assertEqual(r.status_code, 303, r.text)
        return b

    def save(self, b, born):
        return b.post(f'{self.URL}/edit', data={'full_name': 'Aline', 'email': '', 'date_of_birth': born,
                                                 'gender': '', 'phone': b.phone})

    def test_a_thirteenth_birthday_counts_from_midnight_in_kigali(self):
        late = datetime(2026, 12, 3, 22, 30, tzinfo=timezone.utc)  # 00:30 on the 4th in Kigali
        with mock.patch.object(test_web, 'NOW', late):
            b = self.verified()
            self.assertIn('max="2026-12-04"', b.get(f'{self.URL}/edit').text)
            self.assertEqual(self.save(b, '2013-12-05').status_code, 400)  # still twelve
            self.assertEqual(self.save(b, '2013-12-04').status_code, 303)  # thirteen today

    def test_before_midnight_in_kigali_it_is_still_the_same_day(self):
        evening = datetime(2026, 12, 3, 21, 30, tzinfo=timezone.utc)  # 23:30 on the 3rd in Kigali
        with mock.patch.object(test_web, 'NOW', evening):
            b = self.verified()
            self.assertIn('max="2026-12-03"', b.get(f'{self.URL}/edit').text)
            self.assertEqual(self.save(b, '2013-12-04').status_code, 400)
