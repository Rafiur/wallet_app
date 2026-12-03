"""End-to-end route tests over synthetic PDFs built from the bundled fonts.

The upstream corpus of real Bangladeshi documents lives outside every checkout,
so these tests generate their own inputs instead of skipping silently:

  Bijoy  — SutonnyMJ embedded with ASCII keystroke bytes and no /ToUnicode.
           This is a faithful reproduction of a legacy ANSI PDF: the bytes are
           plain Latin that only look Bangla through the font.
  Type0  — Kalpurush embedded as a subset carrying real Unicode Bangla.
           NOTE this is only a PARTIAL reproduction: reportlab applies no
           OpenType shaping, so the glyph run is in logical order with an
           intact /ToUnicode, whereas a real-world producer writes visually
           reordered, GSUB-shaped runs. See test_type0_route below.

Requires reportlab (requirements-dev.txt). Skipped when it isn't installed.
"""
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVICE_ROOT))

FONTS = SERVICE_ROOT / "bangla_decoder" / "fonts"

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
except ImportError:  # pragma: no cover
    canvas = None

from decoder_service import classify_only, decode_and_spans_stream  # noqa: E402

# Bijoy keystrokes -> the Bangla they render as. Hand-verified against Bijoy
# (SutonnyMJ) keyboard semantics; these are the independent correctness floor.
BIJOY_LINES = [
    ("Avwg evsjv", "আমি বাংলা"),
    ("e¨vsK weeiYx", "ব্যাংক বিবরণী"),          # "bank statement"
    ("†gvU UvKv 1,23,456.78", "মোট টাকা ১,২৩,৪৫৬.৭৮"),
]

UNICODE_LINES = [bn for _, bn in BIJOY_LINES]
ENGLISH_LINE = "Account Statement 2025"


def _nfc(s):
    return unicodedata.normalize("NFC", s)


def _write_pdf(path, font_name, font_file, lines):
    pdfmetrics.registerFont(TTFont(font_name, str(FONTS / font_file)))
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont(font_name, 16)
    y = 760
    for line in lines:
        c.drawString(60, y, line)
        y -= 30
    c.setFont("Helvetica", 12)      # a Latin span that must survive verbatim
    c.drawString(60, y, ENGLISH_LINE)
    c.save()


@unittest.skipIf(canvas is None, "reportlab not installed (see requirements-dev.txt)")
class DecodeRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _decode(self, pdf_path):
        data = pdf_path.read_bytes()
        meta, pages = decode_and_spans_stream(data, self.tmp / "job")
        return meta, list(pages)

    def test_bijoy_route(self):
        """A legacy ANSI PDF is detected and converted to Unicode Bangla.

        This is the path with no /ToUnicode at all — the bytes are ASCII and
        only the font makes them look Bangla, so getting text out at all is
        entirely the decoder's doing.
        """
        pdf = self.tmp / "bijoy.pdf"
        _write_pdf(pdf, "SutonnyMJ", "SutonnyMJ Regular.ttf",
                   [keys for keys, _ in BIJOY_LINES])

        self.assertEqual(classify_only(pdf.read_bytes(), self.tmp / "c")["route"], "bijoy")

        meta, pages = self._decode(pdf)
        self.assertEqual(meta["route"], "bijoy")
        self.assertTrue(meta["decodable"])
        self.assertFalse(meta["needs_ocr"])
        self.assertEqual(len(pages), 1)

        text = _nfc(pages[0]["text"])
        for _, expected in BIJOY_LINES:
            self.assertIn(_nfc(expected), text)
        # The English span must pass through untouched, not be run through the
        # Bijoy tables — these documents are bilingual throughout.
        self.assertIn(ENGLISH_LINE, text)

    def test_type0_route_resolves_family_and_writes_corrected_pdf(self):
        """A Type0 Kalpurush PDF is identified and a corrected PDF is emitted.

        Asserts the service CONTRACT (route, family, fixed.pdf) rather than
        exact text, because this fixture cannot represent the real Type0 input:
        reportlab writes a logically-ordered run with a working /ToUnicode,
        while the route exists for GSUB-stripped subsets whose conjuncts
        extract as `(cid:412)` junk.

        Known observation on this fixture: `বিবরণী` comes back as `ববিরণী` —
        the pre-base vowel ি is moved past the following consonant by the
        visual->logical reorder, which has nothing to undo here. Raw pdfplumber
        reads this fixture correctly. Not asserted either way until it can be
        checked against a real GSUB-shaped document.
        """
        pdf = self.tmp / "type0.pdf"
        _write_pdf(pdf, "Kalpurush", "kalpurush.ttf", UNICODE_LINES)

        triage = classify_only(pdf.read_bytes(), self.tmp / "c")
        self.assertEqual(triage["route"], "type0")
        self.assertEqual(triage["family"], "kalpurush")

        meta, pages = self._decode(pdf)
        self.assertEqual(meta["family"], "kalpurush")
        self.assertTrue(meta["decodable"])
        self.assertTrue(meta["fixed_pdf_written"], "Type0 route must emit input.fixed.pdf")
        self.assertIn(ENGLISH_LINE, pages[0]["text"])
        self.assertTrue(pages[0]["spans"], "spans carry the bboxes the review UI highlights")

    def test_spans_carry_geometry(self):
        """Every span exposes the bbox a reviewer needs to locate a figure."""
        pdf = self.tmp / "bijoy.pdf"
        _write_pdf(pdf, "SutonnyMJ", "SutonnyMJ Regular.ttf",
                   [keys for keys, _ in BIJOY_LINES])
        _, pages = self._decode(pdf)
        for span in pages[0]["spans"]:
            for key in ("x", "y", "w", "h", "size", "text"):
                self.assertIn(key, span)
            self.assertGreater(span["w"], 0)


class ReferenceFontTests(unittest.TestCase):
    def test_every_registered_family_has_its_reference_font(self):
        """A missing TTF silently disables that family's Type0 rebuild, so the
        bundled set is part of the deployment contract, not an optional asset."""
        from bangla_decoder.config import REFERENCES, reference_path

        for family in REFERENCES:
            with self.subTest(family=family):
                self.assertTrue(reference_path(family).is_file())


if __name__ == "__main__":
    unittest.main()