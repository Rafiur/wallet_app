"""Unit tests for the glyph-order offset match behind `_fill_unmapped_by_glyph_order`.

Needs no corpus: it works from the bundled reference fonts, so unlike the golden
suites this runs on a fresh checkout and in CI. That matters here — the rule it
guards decides what characters get INVENTED for codes a producer gave up on, so
the cost of it firing loosely is wrong text that reads as right.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bangla_decoder.fonts import reference_codepoint_by_gid          # noqa: E402
from bangla_decoder.permissive import (                              # noqa: E402
    _OFFSET_MIN_PAIRS, _glyph_order_offset,
)

_FAMILY = "balooda2-v164-order"
_OFFSET = -12          # the shift Open_Model_Test's embedded release sits at


def _pairs_from_reference(family, offset, count, low, high):
    """`count` (code, codepoint) pairs that line up with `family` at `offset`.

    Mirrors what a real /ToUnicode looks like: the code is the subset's own,
    which reaches the reference's glyph at `code + offset`.
    """
    order, cp_by_name = reference_codepoint_by_gid(family)
    out = []
    for gid, name in enumerate(order):
        cp = cp_by_name.get(name)
        if cp is None or not low <= cp <= high:
            continue
        code = gid - offset
        if code < 0:
            continue
        out.append((code, cp))
        if len(out) == count:
            break
    return out


class TestGlyphOrderOffset(unittest.TestCase):
    def test_finds_the_family_and_offset_from_bengali_agreement(self):
        pairs = _pairs_from_reference(_FAMILY, _OFFSET, 30, 0x0980, 0x09FF)
        self.assertEqual(len(pairs), 30, "reference lacks enough Bengali glyphs")
        found = _glyph_order_offset(pairs)
        self.assertIsNotNone(found)
        family, offset, agreement = found
        self.assertEqual(family, _FAMILY)
        self.assertEqual(offset, _OFFSET)
        self.assertGreaterEqual(agreement, 0.99)

    def test_ascii_only_agreement_is_not_evidence(self):
        """The regression this file exists for.

        Every font orders the ASCII region the same way, so a perfect match on
        it identifies nothing. Open_Model_Test's Kalpurush subset agreed with
        the Baloo Da 2 order on 58 of 62 codes — 94%, comfortably past the
        threshold — and not one of the 58 was a Bengali character. Counting all
        codepoints, that subset would have had its gaps filled from a font it
        has nothing to do with.
        """
        pairs = _pairs_from_reference(_FAMILY, -29, 40, 0x0020, 0x007E)
        self.assertGreaterEqual(len(pairs), _OFFSET_MIN_PAIRS,
                                "need more ASCII pairs than the gate allows")
        self.assertIsNone(_glyph_order_offset(pairs))

    def test_too_few_bengali_pairs_is_not_evidence(self):
        pairs = _pairs_from_reference(_FAMILY, _OFFSET,
                                      _OFFSET_MIN_PAIRS - 1, 0x0980, 0x09FF)
        self.assertIsNone(_glyph_order_offset(pairs))

    def test_disagreeing_pairs_are_rejected(self):
        """Bengali, plentiful, and aligned with nothing."""
        pairs = [(code, 0x0995 + (code % 32))
                 for code in range(500, 500 + 3 * _OFFSET_MIN_PAIRS)]
        self.assertIsNone(_glyph_order_offset(pairs))


if __name__ == "__main__":
    unittest.main()
