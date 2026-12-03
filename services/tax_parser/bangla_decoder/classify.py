"""Decide which decode path a PDF needs, by its dominant text font."""
import re
from collections import Counter

from .fonts import font_kind

_BANGLA_KINDS = ("unicode-bangla", "bijoy")

# Thresholds for content-based triage (classify_detailed only).
_IMG_COVER_SCANNED = 0.80   # a sampled page whose largest image covers >= this
_MIN_REAL_TEXT = 12         # fewer non-space chars than this => "no real text"
_MIN_BENGALI_FRAC = 0.15    # of alpha chars, to count as genuine Unicode Bangla
_MIN_ENGLISH_FRAC = 0.10    # of words, to accept a non-Bangla doc as real English
# ...or, failing that word list, accept a document whose letters are
# overwhelmingly ASCII. _ENGLISH_WORDS is a 40-word stoplist tuned for
# Bangladeshi government forms (application, father, national), so ordinary
# business or technical English misses it: a 16-page English report scored
# 0.082 and was declared undecodable. Legacy-ANSI mojibake cannot pass this
# second test, because the Bengali glyphs decode into the cp1252 high range
# -- measured 14-19% non-ASCII across the corpus against 0-3% for real
# English.
_MAX_NON_ASCII_FRAC = 0.05
_MIN_LATIN_WORDS = 20       # ...and enough of them to judge
_BIJOY_UNICODE_GUARD = 0.30  # bijoy-named spans this Bengali-Unicode => not legacy
_ENGLISH_WORDS = frozenset(
    "the of and to in for a an is are on by with name date form no yes this from "
    "as at or be application number address signature father mother national id "
    "bank account please you your office department government".split())


def sample_pages(page_count, k=10):
    """Up to `k` page indices spread across the document."""
    if page_count <= k:
        return range(page_count)
    step = page_count / k
    return [int(i * step) for i in range(k)]


def looks_latin_script(text):
    """Is this a plain Latin-script document rather than mis-decoded Bangla?

    Judged on the share of ALPHABETIC characters that are non-ASCII. Real
    English is essentially all ASCII; text produced by reading a legacy ANSI
    Bengali font through the wrong encoding is full of cp1252 high characters
    (Avwg, evsjv, ‡`k). Requires a minimum word count so a stray caption cannot
    decide the document.
    """
    words = re.findall(r"[A-Za-z]{2,}", text)
    if len(words) < _MIN_LATIN_WORDS:
        return False
    ascii_letters = sum(1 for c in text if c.isascii() and c.isalpha())
    other = sum(1 for c in text if not c.isascii() and not c.isspace())
    total = ascii_letters + other
    return bool(total) and other / total <= _MAX_NON_ASCII_FRAC


def classify(doc):
    """Return the decode route for an open document.

    One of:
      ("type0", family)  — repairable Type0 Unicode font (Kalpurush, Nikosh)
      ("bijoy", None)    — legacy ANSI font (SutonnyMJ, ...)
      ("passthrough", None)
    The decision is made by whichever font carries the most characters.
    """
    chars_by_kind = Counter()
    chars_by_family = Counter()
    bijoy_chars = bijoy_bengali = 0
    for pno in sample_pages(doc.page_count):
        for blk in doc[pno].get_text("rawdict").get("blocks", []):
            for line in blk.get("lines", []):
                for span in line.get("spans", []):
                    kind, family = font_kind(span.get("font", ""))
                    chars = span.get("chars", [])
                    n = len(chars)
                    chars_by_kind[kind] += n
                    if family:
                        chars_by_family[family] += n
                    if kind == "bijoy":
                        bijoy_chars += n
                        bijoy_bengali += sum(1 for ch in chars
                                             if "ঀ" <= ch.get("c", "") <= "৿")

    bangla = {k: v for k, v in chars_by_kind.items() if k in _BANGLA_KINDS}
    if not bangla:
        return "passthrough", None
    kind = max(bangla.items(), key=lambda kv: kv[1])[0]
    if kind == "bijoy":
        # Guard: a font whose NAME matches a legacy family but that actually
        # emits Unicode Bangla (e.g. SutonnyOMJ, an OpenType Sutonny) must not be
        # fed to the ASCII Bijoy converter -- that would corrupt correct text.
        # True legacy ANSI spans extract as Latin bytes (~0 Bengali codepoints).
        if bijoy_chars and bijoy_bengali / bijoy_chars >= _BIJOY_UNICODE_GUARD:
            return "passthrough", None
        return "bijoy", None
    family = max(chars_by_family.items(), key=lambda kv: kv[1])[0]
    return "type0", family


def _largest_image_coverage(page):
    """Fraction of the page area covered by its single largest raster image."""
    page_area = abs(page.rect.width * page.rect.height) or 1.0
    best = 0.0
    for img in page.get_images(full=True):
        for rect in page.get_image_rects(img[0]):
            best = max(best, abs(rect.width * rect.height) / page_area)
    return best


def classify_detailed(doc):
    """Finer route for triage/organisation; refines the passthrough fallback.

    Returns (route, family) where route is one of:
      "type0" / "bijoy"   — decodable, as classify() (family set only for type0)
      "unicode"           — already-correct Unicode (the genuine passthrough)
      "scanned"           — page is mostly a raster image -> needs OCR (no text)
      "empty"             — no extractable text and no image
      "unknown-encoding"  — has substantial text that is neither Bengali nor
                            English (e.g. an unrecognised legacy ANSI font whose
                            bytes extract as junk) -> not decodable here

    The last three are NOT decodable by this no-OCR pipeline; surfacing them
    keeps `passthrough` honest instead of silently emitting empty/garbage text.
    """
    route, family = classify(doc)
    if route in ("type0", "bijoy"):
        return route, family

    pages = list(sample_pages(doc.page_count))
    cover = max((_largest_image_coverage(doc[p]) for p in pages), default=0.0)
    text = "".join(doc[p].get_text("text") for p in pages)
    nonspace = sum(1 for c in text if not c.isspace())
    bengali = sum(1 for c in text if "ঀ" <= c <= "৿")
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    alpha = bengali + latin

    # Mostly-image page with no real Bengali text layer -> scanned (needs OCR).
    if cover >= _IMG_COVER_SCANNED and bengali == 0:
        return "scanned", None
    if nonspace < _MIN_REAL_TEXT:
        return ("scanned" if cover >= _IMG_COVER_SCANNED else "empty"), None
    # Real Bengali present -> genuinely-correct Unicode.
    if alpha and bengali / alpha >= _MIN_BENGALI_FRAC:
        return "unicode", None
    # Substantial non-Bengali text: real English is fine; otherwise it is an
    # unrecognised legacy encoding extracted as junk.
    words = re.findall(r"[a-z]+", text.lower())
    en_frac = sum(w in _ENGLISH_WORDS for w in words) / len(words) if words else 0.0
    if en_frac >= _MIN_ENGLISH_FRAC or looks_latin_script(text):
        return "unicode", None
    return "unknown-encoding", None
