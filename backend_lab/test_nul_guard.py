"""A NUL character in typed text is bad input (a 400 with plain words), and no other database error is hidden."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sqlalchemy.exc import DataError, OperationalError  # noqa: E402

from app import nul_guard  # noqa: E402

NUL_ERROR = 'PostgreSQL text fields cannot contain NUL (0x00) bytes'


def refusal(message=NUL_ERROR):
    return DataError('INSERT ...', {}, Exception(message))


def request(path):
    state = SimpleNamespace(error_page=lambda req, status, text: ('page', status, text))
    return SimpleNamespace(url=SimpleNamespace(path=path), app=SimpleNamespace(state=state))


class NulGuardTests(unittest.TestCase):
    def test_a_page_gets_the_branded_error_with_a_400(self):
        self.assertEqual(nul_guard.handler(request('/app/checkout'), refusal()), ('page', 400, nul_guard.MESSAGE))

    def test_the_json_api_gets_a_400_with_the_same_words(self):
        response = nul_guard.handler(request('/orders'), refusal())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.body), {'detail': nul_guard.MESSAGE})

    def test_any_other_data_error_is_not_hidden(self):
        error = refusal('numeric field overflow')
        with self.assertRaises(DataError) as caught:
            nul_guard.handler(request('/app/checkout'), error)
        self.assertIs(caught.exception, error)

    def test_other_database_errors_are_not_hidden_even_if_the_words_mention_nul(self):
        error = OperationalError('SELECT 1', {}, Exception('connection lost; NUL'))
        self.assertFalse(nul_guard.is_nul_refusal(error))
        with self.assertRaises(OperationalError):
            nul_guard.handler(request('/app/checkout'), error)

    def test_the_message_asks_for_the_text_to_be_changed_and_shows_nothing_typed(self):
        self.assertIn('Remove it', nul_guard.MESSAGE)
        self.assertNotIn('\x00', nul_guard.MESSAGE)


if __name__ == '__main__':
    unittest.main()
