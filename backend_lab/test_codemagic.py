"""Codemagic builds from the public repository, which holds no Firebase files: each iPhone build adds its app's file
from a Codemagic variable (codemagic/add_firebase.sh) before building."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def workflows():
    text = (ROOT / 'codemagic.yaml').read_text(encoding='utf-8')
    parts = re.split(r'(?m)^  ([a-z][a-z-]+):\s*$', text.split('workflows:', 1)[1])
    return dict(zip(parts[1::2], parts[2::2]))


class CodemagicTests(unittest.TestCase):
    def test_every_iphone_build_adds_its_own_firebase_file_before_building(self):
        found = workflows()
        self.assertEqual(len(found), 4)
        for name, body in found.items():
            with self.subTest(name):
                app = name.split('-')[0]
                step = f'add_firebase.sh" "$FIREBASE_{app.upper()}_PLIST_BASE64"'
                self.assertIn(step, body)
                self.assertLess(body.index('flutter pub get'), body.index(step))
                self.assertLess(body.index(step), body.index('flutter build ios'))
                self.assertIn('- firebase\n', body)  # the variable group that holds it

    def test_each_app_has_a_file_to_sideload_that_insists_on_an_https_site(self):
        found = workflows()
        for app, address in (('courier', 'KE_COURIER_URL'), ('customer', 'KE_SITE_URL')):
            with self.subTest(app):
                body = found[f'{app}-ios-sideload']
                self.assertIn(f'case "${address}" in', body)
                self.assertIn(f'--dart-define={address}="${address}"', body)
                self.assertIn(f'- {app}\n', body)  # the variable group holding that address
                self.assertIn(f'{app}_app/build/ios/kigali-eats-{app}.ipa', body)

    def test_analyze_skips_the_build_folder(self):
        # on Codemagic it holds the Firebase plugins' own sources and tests, which do not analyze on their own
        for app in ('courier_app', 'customer_app'):
            with self.subTest(app):
                options = (ROOT / app / 'analysis_options.yaml').read_text(encoding='utf-8')
                self.assertIn('analyzer:\n  exclude:\n    - build/**\n', options)

    def test_artifacts_are_named_by_their_full_path(self):
        # a path from the repository root found nothing in a workflow with a working_directory
        for name, body in workflows().items():
            if 'artifacts:' not in body:
                continue
            with self.subTest(name):
                app = name.split('-')[0]
                listed = re.findall(r'(?m)^      - (\S+)\s*$', body.split('artifacts:', 1)[1])
                self.assertTrue(listed)
                for path in listed:
                    self.assertTrue(path.startswith(f'$CM_BUILD_DIR/{app}_app/build/'), path)

    def test_the_script_keeps_unix_line_endings_and_the_settings_stay_out_of_git(self):
        self.assertNotIn(b'\r', (ROOT / 'codemagic' / 'add_firebase.sh').read_bytes())
        self.assertIn('codemagic/*.sh text eol=lf', (ROOT / '.gitattributes').read_text(encoding='utf-8'))
        self.assertIn('GoogleService-Info.plist', (ROOT / '.gitignore').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
