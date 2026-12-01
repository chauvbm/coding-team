import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import ct_rules  # noqa: E402


class LegacyMarkerTests(unittest.TestCase):
    def test_cuts_only_the_marker_span(self):
        block = b'<!-- coding-team-policy:start -->\r\nold\r\n<!-- coding-team-policy:end -->'
        for before, after in ((b'', b''), (b'\xef\xbb\xbf', b''), (b'\xef\xbb\xbf# mine\r\n', b'\n'),
                              (b'\xff\r\n', b'\r\n# other rules\n'), (b'\n', b'')):
            with self.subTest(before=before, after=after):
                original = before + block + after
                start, end = ct_rules._markers(original)
                self.assertEqual(original[start:end], block)
                self.assertEqual(original[:start] + original[end:], before + after)

    def test_no_legacy_block(self):
        self.assertIsNone(ct_rules._markers(b'# Instructions\r\n'))

    def test_inline_marker_example_is_refused(self):
        example = b'Use `' + ct_rules.START.encode() + b'` and `' + ct_rules.END.encode() + b'`.'
        with self.assertRaisesRegex(ValueError, 'markers'):
            ct_rules._markers(example)

    def test_malformed_and_duplicate_markers(self):
        start, end = ct_rules.START.encode(), ct_rules.END.encode()
        for original in (start, end, start + end + start + end, end + b'text' + start,
                         start + start + end, start + end + end):
            with self.subTest(original=original), self.assertRaises(ValueError):
                ct_rules._markers(original)


if __name__ == '__main__':
    unittest.main()
