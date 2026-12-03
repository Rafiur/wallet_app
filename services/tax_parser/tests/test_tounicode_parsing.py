"""Unit tests for /ToUnicode CMap parsing.

Needs no corpus, so this runs on a fresh checkout and in CI. A /ToUnicode stream
is untrusted input taken straight from a user's file, and the parser has to
survive whatever is in it — including perfectly legal constructs it does not
support.
"""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bangla_decoder.decoders.type0 import parse_simple_tounicode    # noqa: E402


def _cmap(body):
    return ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            + body + "\nendcmap\nend\nend\n").encode("latin-1")


class TestParseSimpleToUnicode(unittest.TestCase):
    def test_plain_bfchar(self):
        tu = parse_simple_tounicode(_cmap(
            "2 beginbfchar\n<0041> <0995>\n<0042> <09A4>\nendbfchar"))
        self.assertEqual(tu, {0x41: [0x0995], 0x42: [0x09A4]})

    def test_bfrange_expands(self):
        tu = parse_simple_tounicode(_cmap(
            "1 beginbfrange\n<0003> <0006> <0020>\nendbfrange"))
        self.assertEqual(tu, {3: [0x20], 4: [0x21], 5: [0x22], 6: [0x23]})

    def test_multibyte_range_is_refused_not_expanded(self):
        """The regression this file exists for.

        A bfrange's bounds must be the same byte width, and this parser handles
        only short codes. 34-BCS's Kalpurush contains the legal line below,
        whose bounds read as a range of 4.6e22 codes; the parser used to expand
        every range unconditionally, so it allocated until the process died —
        1.2 GB and climbing, no error, no output. Eighteen Type0 fonts in the
        corpus carry such a line.

        The assertion is the absence of a hang, so it is timed: an unguarded
        parser does not fail here, it never returns.
        """
        body = ("1 beginbfrange\n"
                "<09B709CD099F> <09B709CD099F09CD09B0> <09BF>\n"
                "endbfrange")
        start = time.monotonic()
        tu = parse_simple_tounicode(_cmap(body))
        self.assertLess(time.monotonic() - start, 5.0, "parser did not return promptly")
        self.assertEqual(tu, {}, "a range it cannot represent must be skipped, not guessed")

    def test_mismatched_bound_widths_are_refused(self):
        tu = parse_simple_tounicode(_cmap(
            "1 beginbfrange\n<0003> <FFFFFF> <0020>\nendbfrange"))
        self.assertEqual(tu, {})

    def test_a_good_range_beside_a_bad_one_still_parses(self):
        """Refusing one line must not discard the rest of the stream."""
        tu = parse_simple_tounicode(_cmap(
            "2 beginbfrange\n"
            "<09B709CD099F> <09B709CD099F09CD09B0> <09BF>\n"
            "<0003> <0004> <0020>\n"
            "endbfrange"))
        self.assertEqual(tu, {3: [0x20], 4: [0x21]})

    def test_empty_and_junk_input(self):
        self.assertEqual(parse_simple_tounicode(b""), {})
        self.assertEqual(parse_simple_tounicode(b"not a cmap at all"), {})


if __name__ == "__main__":
    unittest.main()
