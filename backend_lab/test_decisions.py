"""docs/open-decisions.md lists every number in config/ that the team still has to decide.

The sheet is only useful if it is complete and current, so this test fails when a setting is added to a config
file without a row, when a row names a setting that no longer exists, or when a row's "Now" column has fallen
behind the value in the file. It needs no database.
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / 'config'
SHEET = ROOT / 'docs' / 'open-decisions.md'
ROW = re.compile(r'^\| `(?P<file>[\w-]+\.json)` `(?P<key>\w+)` \| (?P<now>[^|]*) \|', re.M)
WHOLE_SHEET_FILES = {'demo.json'}  # demo data is described as a whole, not setting by setting


def settings():
    found = {}
    for path in sorted(CONFIG.glob('*.json')):
        if path.name not in WHOLE_SHEET_FILES:
            for key, value in json.loads(path.read_text(encoding='utf-8')).items():
                found[(path.name, key)] = value
    return found


def rows():
    return {(m['file'], m['key']): m['now'] for m in ROW.finditer(SHEET.read_text(encoding='utf-8'))}


class DecisionSheetTests(unittest.TestCase):
    def test_every_setting_has_a_row(self):
        missing = sorted(set(settings()) - set(rows()))
        self.assertEqual(missing, [], 'add these to docs/open-decisions.md: ' + ', '.join(f'{f} {k}' for f, k in missing))

    def test_no_row_names_a_setting_that_is_gone(self):
        stale = sorted(set(rows()) - set(settings()))
        self.assertEqual(stale, [], 'remove these from docs/open-decisions.md: ' + ', '.join(f'{f} {k}' for f, k in stale))

    def test_each_whole_number_in_the_sheet_matches_the_file(self):
        shown = rows()
        for (name, key), value in settings().items():
            if type(value) is not int:
                continue
            cell = shown[(name, key)].replace(',', '')
            with self.subTest(setting=f'{name} {key}'):
                self.assertRegex(cell, rf'(?<![\d.]){value}(?!\d)',
                                 f'{name} {key} is {value} in the file but the sheet says {shown[(name, key)].strip()!r}')

    def test_the_demo_file_and_the_sheet_itself_exist_and_are_described(self):
        text = SHEET.read_text(encoding='utf-8')
        for name in WHOLE_SHEET_FILES:
            self.assertTrue((CONFIG / name).exists())
            self.assertIn(f'`{name}`', text)

    def test_the_other_docs_point_to_the_sheet(self):
        for doc in ('docs/build-plan.md', 'docs/qa-report.md'):
            with self.subTest(doc):
                self.assertIn('open-decisions.md', (ROOT / doc).read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
