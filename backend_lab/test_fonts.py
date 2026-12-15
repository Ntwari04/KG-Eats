"""The fonts (Bricolage Grotesque for headings, Inter for text) are served by the app itself.

Loading them from Google Fonts sent every visitor's network address and page to Google, which the privacy notice had
to admit. The four files are variable fonts under the SIL Open Font License, so they are stored in
app/web/static/fonts/ and described by @font-face rules in style.css. Standard library only.
"""
import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / 'app' / 'web'
CSS = (WEB / 'static' / 'style.css').read_text(encoding='utf-8')
FONTS = WEB / 'static' / 'fonts'
EXPECTED = {
    'bricolage-grotesque-latin.woff2', 'bricolage-grotesque-latin-ext.woff2', 'inter-latin.woff2', 'inter-latin-ext.woff2',
}


def font_faces():
    return re.findall(r'@font-face\s*\{([^}]*)\}', CSS)


class FontFileTests(unittest.TestCase):
    def test_the_four_font_files_are_there_and_are_real_woff2_files(self):
        self.assertEqual({p.name for p in FONTS.glob('*.woff2')}, EXPECTED)
        for name in EXPECTED:
            data = (FONTS / name).read_bytes()
            with self.subTest(name):
                self.assertEqual(data[:4], b'wOF2')  # the WOFF2 signature
                self.assertGreater(len(data), 10_000)
                self.assertLess(len(data), 120_000)  # a font page should stay light

    def test_the_licence_and_where_the_files_came_from_are_recorded(self):
        notes = (FONTS / 'README.txt').read_text(encoding='utf-8')
        for needle in ('SIL Open Font License', 'Bricolage Grotesque', 'Inter', 'fonts.gstatic.com'):
            self.assertIn(needle, notes)


class FontRuleTests(unittest.TestCase):
    def test_each_family_has_a_latin_and_a_latin_ext_rule_pointing_at_our_own_files(self):
        faces = font_faces()
        self.assertEqual(len(faces), 4)
        seen = set()
        for face in faces:
            family = re.search(r"font-family:\s*'([^']+)'", face).group(1)
            url = re.search(r"url\(([^)]+)\)", face).group(1).strip('\'"')
            self.assertRegex(url, r'^/app/static/fonts/[a-z-]+\.woff2$')
            self.assertTrue((FONTS / url.rsplit('/', 1)[1]).is_file(), url)
            self.assertIn("format('woff2')", face)
            self.assertRegex(face, r'font-display:\s*swap')  # text shows at once in a fallback font
            self.assertRegex(face, r'unicode-range:')
            seen.add((family, url.rsplit('/', 1)[1]))
        self.assertEqual({f for f, _ in seen}, {'Bricolage Grotesque', 'Inter'})
        self.assertEqual({n for _, n in seen}, EXPECTED)

    def test_the_weights_the_app_uses_are_covered(self):
        for face in font_faces():
            family = re.search(r"font-family:\s*'([^']+)'", face).group(1)
            low, high = map(int, re.search(r'font-weight:\s*(\d+)\s+(\d+)', face).groups())
            want = (600, 700) if family.startswith('Bricolage') else (400, 700)
            self.assertLessEqual(low, want[0], family)
            self.assertGreaterEqual(high, want[1], family)

    def test_latin_is_the_default_so_the_big_file_is_only_fetched_when_a_page_needs_it(self):
        for face in font_faces():
            if 'latin-ext' in face.split('url(')[1]:
                self.assertRegex(face, r'unicode-range:[^;]*U\+0100-02BA')  # only the extra letters
            else:
                self.assertRegex(face, r'unicode-range:[^;]*U\+0000-00FF')

    def test_headings_and_text_still_use_the_same_families(self):
        self.assertRegex(CSS, r'h1[^{]*\{[^}]*Bricolage Grotesque')
        self.assertRegex(CSS, r'font-family:\s*Inter')


class NoGoogleTests(unittest.TestCase):
    def test_no_template_or_stylesheet_talks_to_google(self):
        files = list((WEB / 'templates').glob('*.html')) + [WEB / 'static' / 'style.css']
        for path in files:
            text = path.read_text(encoding='utf-8')
            with self.subTest(path.name):
                for host in ('googleapis', 'gstatic', 'google.com', 'googletagmanager', 'google-analytics'):
                    self.assertNotIn(host, text)

    def test_the_two_latin_files_are_preloaded_so_text_does_not_jump(self):
        base = (WEB / 'templates' / 'base.html').read_text(encoding='utf-8')
        for name in ('bricolage-grotesque-latin.woff2', 'inter-latin.woff2'):
            self.assertRegex(
                base, rf'<link rel="preload" href="/app/static/fonts/{name}" as="font" type="font/woff2" crossorigin>')
        self.assertNotIn('latin-ext.woff2" as="font"', base)  # the large rare-letter files are not preloaded


class PrivacyNoticeTests(unittest.TestCase):
    def test_the_notice_no_longer_names_google_and_says_the_fonts_are_ours(self):
        text = (WEB / 'templates' / 'privacy.html').read_text(encoding='utf-8')
        self.assertNotIn('Google', text)
        self.assertIn('fonts', text.lower())
        self.assertRegex(text, r'(?i)no third-party')


if __name__ == '__main__':
    unittest.main()
