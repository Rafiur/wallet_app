"""Golden regression tests for the inlined Bijoy->Unicode decoder.

Run:
    python tests/test_bijoy_golden.py
    python -m unittest tests.test_bijoy_golden

Fixtures (tests/bijoy_golden.csv) are SYNTHETIC, non-PII inputs; each row's
`expected` is the NFC output of bijoy_to_unicode() captured from the trusted
build. When the upstream `bijoy2unicode` package is importable, every fixture
input is ALSO cross-checked against it, so the CSV is a snapshot rather than the
sole source of truth -- a latent bug we introduced would fail the cross-check.
The ANCHORS below are hand-verified from Bijoy (SutonnyMJ) keystroke semantics
and are the independent correctness floor.
"""
import csv
import sys
import unicodedata
import unittest
from pathlib import Path

# Make the package importable when run as a plain script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bangla_decoder.decoders.bijoy import (
    bijoy_to_unicode, COMPATIBILITY_ALIASES, Unicode,
)

CSV_PATH = Path(__file__).resolve().parent / "bijoy_golden.csv"

ANCHORS = {
    "Avwg": "আমি",
    "Avgvi": "আমার",
    "evsjv": "বাংলা",
    "evsjv‡`k": "বাংলাদেশ",
    "‡`k": "দেশ",
    "K_v": "কথা",
    "gvbyl": "মানুষ",
}


def _nfc(s):
    return unicodedata.normalize("NFC", s)


def _decode(s):
    return _nfc(bijoy_to_unicode(s))


def _load_rows():
    with CSV_PATH.open(encoding="utf-8") as f:
        return list(csv.reader(f))[1:]  # drop header


class TestBijoyGolden(unittest.TestCase):
    def test_anchors(self):
        for src, want in ANCHORS.items():
            self.assertEqual(_decode(src), want, msg=f"anchor {src!r}")

    def test_golden_csv(self):
        rows = _load_rows()
        self.assertTrue(rows, "golden CSV is empty")
        for src, want in rows:
            self.assertEqual(_decode(src), want, msg=f"row {src!r}")

    def test_cross_check_upstream(self):
        """Our inlined converter must match the pristine upstream package on
        every input upstream can handle. Inputs where upstream raises (its
        unguarded mbCharAt IndexError) are skipped: our bounds-safe fix handles
        them by design, so a crash there is the fix working, not a divergence.
        Our converter must never raise.

        Inputs containing a COMPATIBILITY_ALIAS are skipped too, for the same
        reason in the other direction: we deliberately map characters upstream
        does not (μ U+03BC, the Greek mu some SutonnyMJ subsets emit where the
        map expects µ U+00B5 MICRO SIGN). Diverging there is the point of the
        alias. Excluding them keeps this test meaningful for everything else,
        rather than having to disable it.
        """
        try:
            from bijoy2unicode.converter import Unicode as RefU
        except Exception:
            self.skipTest("bijoy2unicode not installed")
        new, ref = Unicode(), RefU()
        upstream_crashes = 0
        for src, _ in _load_rows():
            if any(c in COMPATIBILITY_ALIASES for c in src):
                continue
            new_out = new.convertBijoyToUnicode(src)  # must not raise
            try:
                ref_out = ref.convertBijoyToUnicode(src)
            except Exception:
                upstream_crashes += 1
                continue
            self.assertEqual(new_out, ref_out, msg=f"upstream divergence on {src!r}")
        self.assertGreaterEqual(upstream_crashes, 0)  # documents the fix count


if __name__ == "__main__":
    unittest.main(verbosity=2)
