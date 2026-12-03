"""AGPL-free decode path (pikepdf + pdfplumber + fontTools).

Phase 1 of the PyMuPDF migration (see MIGRATION.md). A self-contained,
PyMuPDF-free reimplementation of classification + the type0 / bijoy / unicode
decode routes, kept ALONGSIDE the PyMuPDF `pipeline.decode_pdf` so the two can
be compared. The font surgery (`Type0Decoder`) and Bijoy conversion are reused
UNCHANGED — only PDF I/O (open / font-byte extraction / `/ToUnicode` injection /
text extraction) moves to permissive libraries:

  - pikepdf (MPL-2.0): open, walk fonts, extract embedded font program bytes,
    inject corrected `/ToUnicode`, save.
  - pdfplumber + pdfminer.six (MIT): classification stats + text extraction.
    `extract_text(use_text_flow=True)` preserves PDF paint order, which is what
    `reorder()` expects (positional re-sorting breaks reph — see MIGRATION.md).

Not yet wired as the default backend; `decode_permissive()` mirrors
`decode_pdf()`'s contract (writes `<stem>.txt`, returns the path).
"""
from __future__ import annotations

import io
import logging
import re
import unicodedata
from collections import Counter
from pathlib import Path

import pikepdf
import pdfplumber
import pdfplumber.page as _pdfplumber_page
from fontTools.ttLib import TTFont
from pdfminer.layout import LTChar

from .config import REFERENCES
from .classify import (
    _BANGLA_KINDS, _BIJOY_UNICODE_GUARD, _ENGLISH_WORDS, _IMG_COVER_SCANNED,
    _MIN_BENGALI_FRAC, _MIN_ENGLISH_FRAC, _MIN_REAL_TEXT, looks_latin_script,
    sample_pages,
)
from .decoders.bijoy import bijoy_to_unicode, conversionMap
from .decoders.type0 import (Type0Decoder, glyph_outline_sig,
                             parse_simple_tounicode, utf16be_hex)
from .exceptions import DecodeError
from .fonts import (base_font, font_kind, family_by_program,
                    family_by_outline, gid_name,
                    _OUTLINE_STRONG, _OUTLINE_NAME_MAX,
                    _outline_coverage, reference_shape_codepoints,
                    reference_codepoint_by_gid)
from .reorder import looks_visual_order, reorder
from .structure import (
    _HEADING_MAX_WORDS, _HEADING_SIZE_RATIO, _cell_text, _center_in,
    join_line, reading_order as _reading_order,
    page_reading_order as _page_reading_order,
    Block, Document, Page, Span,
)
from statistics import median

log = logging.getLogger(__name__)

_PUA_LO, _PUA_HI = 0xE000, 0xF900
_BENGALI_LO, _BENGALI_HI = 0x0980, 0x09FF
# Marks that are not text and must go before anything reads the string.
#
# "(cid:N)" is what pdfminer emits for a glyph with no usable ToUnicode/cmap
# mapping (e.g. a non-embedded CID font's incomplete /ToUnicode) — unrecoverable
# noise (PyMuPDF dropped such glyphs rather than printing a token).
#
# DOTTED CIRCLE exists only to give an isolated combining mark something to sit
# on; it is never content. Sanchaypatra_Purchase_Form-edited paints 44 of them,
# and they are not harmless: in `ে◌ক্রতার` the circle stands between the
# pre-base vowel and the cluster it belongs to, so reorder() finds no consonant
# to move the vowel past and leaves the word broken. Dropped first, the same
# text reorders to `ক্রেতার`. (Unlike U+FFFD, which says "a character was here"
# and is kept — see test_no_replacement_or_null_chars.)
_NOISE = re.compile(r"\(cid:\d+\)|◌")
# Max advance width (pt) at which a word is treated as a combining mark
# rather than a glyph that occupies space. Marks are emitted with a zero
# advance; a hair of tolerance absorbs rounding in the extractor.
_MARK_MAX_ADVANCE = 0.05


# --------------------------------------------------------------------------- #
# /ActualText support. A producer that cannot express OpenType-shaped Bangla
# clusters in /ToUnicode (LibreOffice writes <0000> placeholders for them) puts
# the real text in an /ActualText marked-content span instead. pdfminer parses
# BDC but DISCARDS the property list, so those glyphs extract as U+0000 —
# `ব্যবহার` comes out `ব\x00বহার`. pdfplumber's aggregator already intercepts
# begin_tag(); it just keeps /MCID and drops /ActualText. We keep both.
# --------------------------------------------------------------------------- #
def _decode_actual(props):
    """The /ActualText of a BDC property list as str, or None."""
    if not isinstance(props, dict):
        return None
    val = props.get("ActualText")
    if isinstance(val, bytes):
        codec = "utf-16" if val[:2] in (b"\xfe\xff", b"\xff\xfe") else "latin-1"
        try:
            return val.decode(codec)
        except UnicodeDecodeError:
            # Strict on purpose. Replacing the bad bytes would put U+FFFD in the
            # output AND suppress the glyphs it covers; returning None leaves the
            # span on the ordinary glyph path, which is at worst no worse.
            return None
    return val if isinstance(val, str) else None


class _ActualTextAggregator(_pdfplumber_page.PDFPageAggregatorWithMarkedContent):
    """Emit /ActualText in place of the glyphs it covers.

    The span is collapsed into its FIRST char, which takes the whole string and
    the group's full bbox; the remaining glyphs are dropped. Collapsing (rather
    than blanking) matters: blanked glyphs keep their advance width, and
    extract_words() then reads the leftover gap as a space (`প্রধা  ন`).
    """

    _actual = _group = None

    def begin_tag(self, tag, props=None):
        super().begin_tag(tag, props)
        self._actual = _decode_actual(props)
        self._group = [] if self._actual is not None else None

    def end_tag(self):
        group, actual = self._group, self._actual
        self._group = self._actual = None
        if group and actual is not None:
            head = group[0]
            head._text = actual
            head.set_bbox((min(c.x0 for c in group), min(c.y0 for c in group),
                           max(c.x1 for c in group), max(c.y1 for c in group)))
            head.adv = head.x1 - head.x0
            drop = set(map(id, group[1:]))
            self.cur_item._objs = [o for o in self.cur_item._objs
                                   if id(o) not in drop]
        super().end_tag()

    def tag_cur_item(self):
        super().tag_cur_item()
        if self._group is not None and self.cur_item._objs:
            obj = self.cur_item._objs[-1]
            if isinstance(obj, LTChar):
                self._group.append(obj)


# Page.layout instantiates the device inline, with no injection point, so the
# subclass is installed by replacing the name pdfplumber looks up.
_pdfplumber_page.PDFPageAggregatorWithMarkedContent = _ActualTextAggregator


def _strip_pua(s):
    return "".join(c for c in s if not (_PUA_LO <= ord(c) < _PUA_HI))


def _is_bengali(c):
    return "ঀ" <= c <= "৿"


# --------------------------------------------------------------------------- #
# pikepdf font helpers
# --------------------------------------------------------------------------- #
def _font_descriptor(font_obj):
    """The FontDescriptor for a font dict (via DescendantFonts for Type0)."""
    if "/DescendantFonts" in font_obj:
        return font_obj.DescendantFonts[0].get("/FontDescriptor")
    return font_obj.get("/FontDescriptor")


def _font_program(font_obj):
    """Parse the embedded font program to a fontTools TTFont, or None."""
    fd = _font_descriptor(font_obj)
    if fd is None:
        return None
    for key in ("/FontFile2", "/FontFile3", "/FontFile"):
        if key in fd:
            try:
                tt = TTFont(io.BytesIO(bytes(fd[key].read_bytes())))
            except Exception:
                return None
            return _with_usable_glyph_order(tt)
    return None


def _with_usable_glyph_order(tt):
    """Ensure `tt.getGlyphOrder()` works, even on a subset with a broken cmap.

    fontTools derives glyph NAMES from the cmap, so a subset whose cmap cannot
    be decompiled (mPDF writes such SolaimanLipi subsets — fontTools raises
    "bytes length not a multiple of item size") makes every later glyph-order
    call raise, and the whole family is skipped. The names are irrelevant to us:
    the decoders address glyphs by GID placeholder anyway, and the outlines --
    which is what shape-matching needs -- are perfectly intact. So fall back to
    the placeholder order rather than losing the font.
    """
    try:
        tt.getGlyphOrder()
        return tt
    except Exception:
        pass
    try:
        order = [gid_name(i) for i in range(tt["maxp"].numGlyphs)]
        tt.setGlyphOrder(order)
        tt.getGlyphOrder()
        return tt
    except Exception:
        return None


def _font_ink_em(font_obj):
    """How far a font's glyphs reach PAST the span box, in em, or None.

    pdfminer gives every character a box exactly one em tall, sitting on the
    descent (pdfminer/layout.py LTChar.__init__)::

        descent = font.get_descent() * fontsize          # /Descent / 1000, forced negative
        bbox    = (0, descent + rise, adv, descent + rise + fontsize)

    so relative to the baseline the box runs from D to D+1 em, where D is the
    FontDescriptor's declared /Descent. That box is what pdfplumber reports as
    a word's top/bottom and therefore what a span's `y`/`h` are built from.

    The declared descent and ascent are metadata, though, and legacy Bangla
    fonts routinely draw outside them -- reph and the matra hooks above,
    subscript conjunct tails (র-ফলা, ব-ফলা) below. The font PROGRAM knows where
    the outlines really go: `head.yMin`/`yMax` are the extremes over every glyph
    in the file. The difference between the two is exactly the overshoot that a
    bbox-tight mask fails to cover, and it is the reason an em-fraction constant
    had to be guessed at all (see MASK_TOP_OVERSHOOT_EM in the frontend's
    lib/fonts.js, measured by rasterising a page and hunting for stray ink).

    Reported in em so the consumer scales by the span's own font size. The
    values bound EVERY glyph in the font, not just the ones this span uses, so
    they are conservative in the safe direction: never too small.

    Horizontal: `head.xMin` below zero means some glyph paints left of its
    origin -- a pre-base vowel (e-kar/o-kar), which is drawn before the
    consonant it belongs to. There is deliberately no `right`: bounding
    right-side overhang needs each glyph's own advance width, which head alone
    does not carry, and measurement showed the existing flat bleed already
    covers it.
    """
    tt = _font_program(font_obj)
    if tt is None:
        return None
    try:
        head = tt["head"]
        upem = float(head.unitsPerEm or 0)
        if upem <= 0:
            return None
        y_max, y_min, x_min = head.yMax / upem, head.yMin / upem, head.xMin / upem
    except Exception:
        return None                     # no head table, or it won't decompile
    fd = _font_descriptor(font_obj)
    try:
        descent = float(fd.get("/Descent", 0)) if fd is not None else 0.0
    except Exception:
        descent = 0.0
    descent = -abs(descent) / 1000.0    # pdfminer forces the sign the same way
    box_top, box_bottom = descent + 1.0, descent
    ink = {
        "top": y_max - box_top,
        "bottom": box_bottom - y_min,
        "left": -x_min,
    }
    # A broken or absurd head table must not produce a mask that swallows the
    # neighbouring lines; anything past a full em is not a real overshoot.
    ink = {k: min(max(v, 0.0), 1.0) for k, v in ink.items()}
    return ink if any(v > 0 for v in ink.values()) else None


def _ink_by_font(source):
    """{basefont-name: ink-em} for every font in the file, keyed as pdfplumber
    reports `fontname` -- i.e. the /BaseFont WITH its subset prefix and without
    the leading slash. Best-effort: a file that will not open yields {}.

    `source` is whatever `_corrected_source` returned, which is a PATH only on
    the routes that need no repair -- the bijoy and type0 paths hand back an
    in-memory BytesIO of the REBUILT file. Passing that through `str()` yields
    "<_io.BytesIO object ...>" and every lookup silently misses, so file-likes
    are handed to pikepdf directly, and rewound both before and after: the
    caller opens the very same object with pdfplumber straight afterwards.
    """
    out = {}
    if hasattr(source, "seek"):
        opener, rewind = source, True
    else:
        opener, rewind = str(source), False
    try:
        if rewind:
            opener.seek(0)
        with pikepdf.open(opener) as pdf:
            for font_obj, basefont, _subtype in _iter_fonts(pdf):
                name = basefont.lstrip("/")
                if not name or name in out:
                    continue
                try:
                    ink = _font_ink_em(font_obj)
                except Exception:
                    ink = None
                if ink is not None:
                    out[name] = ink
    except Exception as exc:
        log.warning("_ink_by_font: %s: %s", getattr(source, "name", source), exc)
    finally:
        if rewind:
            try:
                opener.seek(0)
            except Exception:
                pass
    return out


def _iter_fonts(pdf):
    """Yield (font_obj, basefont, subtype) for each UNIQUE font across pages."""
    seen = set()
    for page in pdf.pages:
        res = page.get("/Resources")
        if res is None or "/Font" not in res:
            continue
        for _name, font in res.Font.items():
            key = font.objgen
            if key in seen:
                continue
            seen.add(key)
            yield font, str(font.get("/BaseFont", "")), str(font.get("/Subtype", ""))


def _outline_coverage_for(tt, family):
    """How much of `tt`'s outline set the reference for `family` covers."""
    from .decoders.type0 import glyph_outline_sig
    try:
        glyf = tt["glyf"]
        order = tt.getGlyphOrder()
    except Exception:
        return 0.0
    sigs = frozenset(s for s in (glyph_outline_sig(glyf, gn) for gn in order)
                     if s is not None)
    return _outline_coverage(sigs, family)


def _resolve_family(base, tt):
    """The repairable family for one font: by BaseFont NAME, else by the embedded
    program's glyph-order FINGERPRINT. `tt` is the parsed program.

    The fingerprint also overrides a *bijoy* name — some PDFs embed a Unicode
    Nikosh program under a legacy name like "SutonnyOMJ"; the glyphs are
    authoritative. A genuine Bijoy font scores far below the fingerprint
    threshold against any reference, so it still resolves to None here."""
    kind, fam = font_kind(base)
    if kind == "unicode-bangla":
        # Verify the NAME against the glyphs. A producer can label a subset with
        # a family it is not: 133707d2's "SolaimanLipi" matches that reference
        # on 0 outlines and AdorshoLipi on 93%. Only override when the named
        # family has essentially no shape support AND another is a strong
        # match, so a correctly-named font is never second-guessed.
        if tt is not None:
            best, cov = family_by_outline(tt)
            if (best and best != fam and cov >= _OUTLINE_STRONG
                    and _outline_coverage_for(tt, fam) <= _OUTLINE_NAME_MAX):
                log.info("  %s: named %r but shapes as %r (%.0f%%) -> using %r",
                         base, fam, best, 100 * cov, best)
                return best
        return fam
    if tt is None:
        return None
    # An anonymised BaseFont (CIDFont+F1) tells us nothing, so ask the glyphs.
    # Shape matching works on a renumbered subset where family_by_program's
    # glyph-ORDER comparison does not: efe53fee's "F1" is SutonnyOMJ v0.22
    # subsetted to 912 glyphs and matches that reference on 89.7% of outlines.
    # NOT for a Bijoy-named font: that stays on the Bijoy path whatever its
    # glyphs look like (its /ToUnicode is repaired separately), and shape
    # matching would route it to the type0 rebuild, which assumes Unicode.
    # It must still reach family_by_program below, which is how SutonnyOMJ
    # resolves to nikosh in 20151213144103110510.
    if kind != "bijoy":
        best, cov = family_by_outline(tt)
        if best and cov >= _OUTLINE_STRONG:
            log.info("  %s: anonymous, shapes as %r (%.0f%%)", base, best, 100 * cov)
            return best
    return family_by_program(tt)


def _fingerprint_family(path):
    """Dominant repairable family among EMBEDDED Type0 fonts, by glyph-order
    fingerprint — independent of the (possibly lying) BaseFont name. Catches
    fonts renamed to e.g. "CIDFont+F1" (anonymized) or "SutonnyOMJ" (a legacy
    name on Unicode Nikosh glyphs), whose incomplete /ToUnicode otherwise drops
    conjuncts to (cid:N). Opens with pikepdf (needs the font program); returns a
    family key or None. Only reached when name-based classify found no type0."""
    if not path:
        return None
    counts = Counter()
    try:
        with pikepdf.open(str(path)) as pdf:
            for font, base, _sub in _iter_fonts(pdf):
                if "/DescendantFonts" not in font:
                    continue
                tt = _font_program(font)
                fam = family_by_program(tt)                     # glyph order
                if not fam and tt is not None:
                    # ...and by SHAPE, which survives the GID renumbering that
                    # defeats glyph-order comparison. efe53fee's "CIDFont+F1" is
                    # SutonnyOMJ v0.22 subsetted to 912 glyphs: order tells us
                    # nothing, outlines match the reference on 89.7%.
                    best, cov = family_by_outline(tt)
                    if best and cov >= _OUTLINE_STRONG:
                        fam = best
                if fam:
                    counts[fam] += 1
    except Exception:
        return None
    return counts.most_common(1)[0][0] if counts else None


# --------------------------------------------------------------------------- #
# pdfplumber text helpers
# --------------------------------------------------------------------------- #
def _page_text(page):
    """Plain text in paint order (honors any injected /ToUnicode). Used only for
    classification sampling; the decode/editor/export text comes from
    `_page_spans` (word-based, correctly spaced)."""
    return _NOISE.sub("", page.extract_text(use_text_flow=True) or "")


# --------------------------------------------------------------------------- #
# Classification (PyMuPDF-free port of classify / classify_detailed)
# --------------------------------------------------------------------------- #
def classify_permissive(pages):
    """`classify()` on pdfplumber pages. `pages` is the sampled page list."""
    by_kind, by_family = Counter(), Counter()
    bijoy_chars = bijoy_bengali = 0
    for page in pages:
        for ch in page.chars:
            kind, family = font_kind(ch.get("fontname", ""))
            by_kind[kind] += 1
            if family:
                by_family[family] += 1
            if kind == "bijoy":
                bijoy_chars += 1
                if _is_bengali((ch.get("text") or " ")[:1]):
                    bijoy_bengali += 1
    bangla = {k: v for k, v in by_kind.items() if k in _BANGLA_KINDS}
    if not bangla:
        return "passthrough", None
    kind = max(bangla.items(), key=lambda kv: kv[1])[0]
    if kind == "bijoy":
        if bijoy_chars and bijoy_bengali / bijoy_chars >= _BIJOY_UNICODE_GUARD:
            return "passthrough", None
        return "bijoy", None
    family = max(by_family.items(), key=lambda kv: kv[1])[0]
    return "type0", family


def _largest_image_coverage(page):
    area = abs(page.width * page.height) or 1.0
    best = 0.0
    for im in page.images:
        w = abs(im["x1"] - im["x0"])
        h = abs(im["bottom"] - im["top"])
        best = max(best, (w * h) / area)
    return best


def _page_images(page):
    """Embedded raster images on ONE pdfplumber page (top-left PDF-point
    rects) — the identification step for the image-removal feature. Folded
    into `extract_spans` (fires when the user opens Edit PDF) rather than a
    separate endpoint. pdfplumber's `page.images` bboxes are already
    normalized for the page's /Rotate (same handling as its text spans), so
    no manual rotation math is needed here unlike `extract_forms`'s pikepdf
    path."""
    images = []
    for im in page.images:
        x0, x1 = sorted((im["x0"], im["x1"]))
        top, bottom = sorted((im["top"], im["bottom"]))
        images.append({"x": x0, "y": top, "w": x1 - x0, "h": bottom - top})
    return images


def classify(path):
    """Route a PDF *by path* on the permissive stack — the public classifier.

    Returns ``(route, family)`` where route is one of ``type0`` / ``bijoy`` /
    ``unicode`` / ``scanned`` / ``empty`` / ``unknown-encoding`` (family set only
    for type0). Path-based replacement for the old fitz-doc-based `classify`.
    """
    with pdfplumber.open(str(path)) as pdfp:
        return classify_detailed_permissive(pdfp)


# Next PDF Editor's own export writes a `NPE_EDITS_V1:` prefixed blob into
# /Subject whenever a page was flattened to raster + invisible text (see the
# frontend's lib/editMetadata.js embedEditMetadata) — a reliable signal that
# every span on that page already has a real, correctly-shaped Unicode text
# layer drawn over it, regardless of what language it's in. Without this
# check, re-uploading such an export falls into the cover>=_IMG_COVER_SCANNED
# / bengali==0 branch below and gets misclassified "scanned": ANY image edit
# (crop/move/rotate/delete/replace) forces that page onto the same
# full-page-raster shape, so an all-English (zero Bengali chars) document
# would wrongly demand OCR on every re-open after a single image edit.
_OWN_EXPORT_MARKER = "NPE_EDITS_V1:"


def _has_own_export_marker(pdfp):
    subject = (pdfp.metadata or {}).get("Subject") or ""
    return subject.startswith(_OWN_EXPORT_MARKER)


# A document carrying at least this many /ActualText spans is stating its own
# text deliberately and comprehensively, rather than tagging the odd figure.
_ACTUALTEXT_MIN_SPANS = 20


def _actualtext_spans(path, max_pages=10):
    """How many /ActualText marked-content spans the document paints."""
    if not path:
        return 0
    try:
        with pikepdf.open(str(path)) as pdf:
            total = 0
            for page in list(pdf.pages)[:max_pages]:
                contents = page.get("/Contents")
                if contents is None:
                    continue
                items = contents if isinstance(contents, pikepdf.Array) else [contents]
                for item in items:
                    try:
                        total += bytes(item.read_bytes()).count(b"/ActualText")
                    except Exception:
                        continue
            return total
    except Exception:
        return 0


def classify_detailed_permissive(pdfp):
    """`classify_detailed()` on an open pdfplumber.PDF."""
    if _has_own_export_marker(pdfp):
        return "unicode", None

    # /ActualText outranks font surgery. Where a producer states the text
    # explicitly, that IS the text (the PDF spec makes it authoritative), and it
    # is in LOGICAL order -- whereas the type0 route rebuilds /ToUnicode from a
    # reference font and then applies reorder(), which assumes the visual order
    # an Identity-H embed normally paints in. Running that over ActualText
    # scrambles correct text (থেকে -> থকেে). So a document that declares its own
    # text takes the passthrough route, where the aggregator surfaces it intact.
    if _actualtext_spans(getattr(pdfp, "path", None)) >= _ACTUALTEXT_MIN_SPANS:
        return "unicode", None

    pages = [pdfp.pages[i] for i in sample_pages(len(pdfp.pages))]
    route, family = classify_permissive(pages)
    if route in ("type0", "bijoy"):
        return route, family

    # Name-based classify found no repairable Bangla font. But an anonymized
    # subset (e.g. "CIDFont+F1") hides a known family from font_kind(); if its
    # embedded glyphs fingerprint to a bundled reference, route type0 so the
    # /ToUnicode rebuild recovers the conjuncts the PDF's incomplete /ToUnicode
    # otherwise drops to (cid:N). These embeds are Identity-H (visual order), so
    # the type0 route's reorder() is correct for them.
    fam = _fingerprint_family(getattr(pdfp, "path", None))
    if fam:
        return "type0", fam

    cover = max((_largest_image_coverage(p) for p in pages), default=0.0)
    text = "".join(_page_text(p) for p in pages)
    nonspace = sum(1 for c in text if not c.isspace())
    bengali = sum(1 for c in text if _is_bengali(c))
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    alpha = bengali + latin
    if cover >= _IMG_COVER_SCANNED and bengali == 0:
        return "scanned", None
    if nonspace < _MIN_REAL_TEXT:
        return ("scanned" if cover >= _IMG_COVER_SCANNED else "empty"), None
    if alpha and bengali / alpha >= _MIN_BENGALI_FRAC:
        return "unicode", None
    words = re.findall(r"[a-z]+", text.lower())
    en_frac = sum(w in _ENGLISH_WORDS for w in words) / len(words) if words else 0.0
    if en_frac >= _MIN_ENGLISH_FRAC or looks_latin_script(text):
        return "unicode", None
    return "unknown-encoding", None


# --------------------------------------------------------------------------- #
# /ToUnicode rebuild + injection (pikepdf), reusing Type0Decoder unchanged
# --------------------------------------------------------------------------- #
# A Type0 subset must agree with the reference on at least this share of the
# glyph IDs it shape-matches, for GID-keyed decoding to be trustworthy. Below
# it, the subset was renumbered and every GID lookup returns a different glyph.
_GID_ALIGNMENT_MIN = 0.90
# ...and it must actually BE this reference's design: the share of its shapeable
# glyphs found in the reference at all. Deliberately loose (a genuine match
# scores ~1.0, a different design ~0.0), and only applied to subsets with enough
# glyphs to judge, so a small well-matched subset is never thrown away.
_OUTLINE_COVERAGE_MIN = 0.50
_OUTLINE_MIN_GLYPHS = 20


def _cid_to_gids(font):
    """{gid: [cids]} from a Type0 font's /CIDToGIDMap, or None when CID == GID.

    /CIDToGIDMap defaults to /Identity, and almost every producer leaves it
    there — but it may be a STREAM of big-endian uint16 GIDs indexed by CID
    (mPDF writes one). A /ToUnicode CMap is addressed by the CID that appears
    in the content stream, so when the two differ, a GID-keyed CMap decodes
    every glyph as a different glyph.
    """
    try:
        desc = font.DescendantFonts[0]
    except Exception:
        return None
    c2g = desc.get("/CIDToGIDMap")
    if c2g is None or not hasattr(c2g, "read_bytes"):
        return None                                   # /Identity (or absent)
    try:
        data = bytes(c2g.read_bytes())
    except Exception:
        return None
    out = {}
    for cid in range(len(data) // 2):
        gid = (data[2 * cid] << 8) | data[2 * cid + 1]
        if gid:                                       # 0 == .notdef, unmapped
            out.setdefault(gid, []).append(cid)
    return out or None


def _build_type0_cmap(dec, tt, gid2cids=None, orig=b"", by_name=False):
    """Rebuild one Type0 subset's /ToUnicode, by GID or by outline.

    The Type0 path normally addresses the reference by GID placeholder name,
    which assumes the subset kept the reference's glyph order. Most producers
    do. mPDF does not: its SolaimanLipi subsets match this reference on 199 of
    200 outlines but agree on under half the GIDs, and decoding those by GID
    turned every Bengali glyph into punctuation. Measure first, then pick — and
    fall back to GID when there is nothing to measure, which preserves the
    existing behaviour for every family that was already working.
    """
    matched, aligned, shapeable = dec.outline_alignment(tt)
    # A family picked from the font's NAME with zero outline evidence is a
    # different design wearing a familiar label: 133707d2 embeds a
    # SolaimanLipi that matches 0 of 44 outlines, and rebuilding it from
    # this reference emitted Latin-1 junk. A family picked by glyph
    # FINGERPRINT is exempt -- that evidence is already glyph-based, and
    # those subsets (SutonnyOMJ -> nikosh) decode correctly by GID while
    # matching no outlines, so vetoing them broke 20151213144103110510.
    if by_name and shapeable >= _OUTLINE_MIN_GLYPHS and matched == 0:
        log.info("  %s: named subset matches 0/%d outlines -> left alone",
                 dec.family, shapeable)
        return None
    # Take the outline path ONLY when it is confidently better: the subset must
    # both disagree with the reference about GIDs and be recognisably this
    # reference's design. Anything else falls through to the GID path, so this
    # can only ever ADD a route, never take one away from a family that already
    # decoded correctly. (An earlier version vetoed the GID path on low outline
    # coverage and silently broke 20151213144103110510, whose subset decodes
    # fine by GID while matching few outlines.)
    renumbered = matched and aligned / matched < _GID_ALIGNMENT_MIN
    recognised = (shapeable >= _OUTLINE_MIN_GLYPHS
                  and matched / shapeable >= _OUTLINE_COVERAGE_MIN)
    if renumbered and recognised:
        log.info("  %s: subset GIDs renumbered (%d/%d aligned, %d/%d outlines "
                 "matched) -> decoding by outline",
                 dec.family, aligned, matched, matched, shapeable)
        by_outline = dec.build_cmap_by_outline(tt, gid2cids, orig)
        if by_outline:
            return by_outline
    return dec.build_cmap(tt.getGlyphOrder(), gid2cids)


def _inject_tounicode(pdf, families):
    """Rebuild + inject /ToUnicode for every Type0 and simple-TrueType subset of
    the given families. Returns the set of BaseFont names actually rewritten.

    Names, not families, because the caller needs to know which SPANS carry a
    rebuilt mapping: a rebuild emits glyphs in visual order and must be passed
    through `reorder()`, while a font left alone keeps whatever order its
    producer wrote, which is normally already logical.

    TWO-PASS, mirroring decode_type0: first feed EVERY subset's own cmap into its
    family decoder (`add_subset_cmap`), THEN build each subset's CMap. Building
    before all subsets are registered would let one subset miss glyph mappings
    only another subset's cmap supplies (multi-subset families, e.g. Nikosh2 body
    + NikoshBAN headings).
    """
    decoders, collected, touched = {}, [], set()
    for font, base, _subtype in _iter_fonts(pdf):
        tt = _font_program(font)
        if tt is None:
            continue
        fam = _resolve_family(base, tt)   # by name, else by glyph fingerprint
        by_name = font_kind(base)[0] == "unicode-bangla"
        if fam is None or fam not in families:
            continue
        dec = decoders.get(fam) or decoders.setdefault(fam, Type0Decoder(fam))
        try:
            dec.add_subset_cmap(tt)
        except Exception:
            continue
        is_type0 = "/DescendantFonts" in font
        orig = b""
        # Read it for Type0 too: the outline-matched rebuild uses it as a base
        # layer for the codes it cannot speak for (a SPACE has no outline to
        # match, so rebuilding from shapes alone loses every word break).
        if "/ToUnicode" in font:
            try:
                orig = bytes(font.ToUnicode.read_bytes())
            except Exception:
                orig = b""
        collected.append((font, fam, tt, is_type0, orig, by_name, base))
    for font, fam, tt, is_type0, orig, by_name, base in collected:
        dec = decoders[fam]
        try:
            cmap = _build_type0_cmap(dec, tt, _cid_to_gids(font), orig,
                                     by_name) if is_type0 \
                else dec.build_simple_cmap(tt, orig)
        except Exception as exc:
            log.warning("  permissive: skip %s (%s)", fam, type(exc).__name__)
            continue
        if cmap:
            font.ToUnicode = pdf.make_stream(cmap)
            touched.add(base_font(base).lstrip("/"))
    return touched


def _present_unicode_families(pdf):
    """Repairable Type0 families in the doc — by name OR embedded-glyph
    fingerprint (so anonymized 'CIDFont+F1' subsets are included)."""
    fams = []
    for font, base, _sub in _iter_fonts(pdf):
        if "/DescendantFonts" not in font:
            continue
        fam = _resolve_family(base, _font_program(font))
        if fam and fam not in fams:
            fams.append(fam)
    return fams


# --------------------------------------------------------------------------- #
# Decode
# --------------------------------------------------------------------------- #
def decode_permissive(path, out_txt=None, fixed_pdf=None):
    """Decode `path` to NFC Unicode text using the permissive stack.

    Mirrors `pipeline.decode_pdf`: writes `<stem>.txt` (or `out_txt`) and returns
    the output path. For the Type0 route, when `fixed_pdf` is given the corrected
    (/ToUnicode-injected) PDF is also written there — the editor renders it.
    Raises DecodeError for scanned/empty/unknown-encoding.
    """
    path = Path(path)
    out_txt = Path(out_txt) if out_txt else path.with_suffix(".txt")

    source, tf, route, family = _corrected_source(path, fixed_pdf=fixed_pdf)
    log.info("%s (%dp) -> %s%s", path.name, _page_count(path), route,
             f":{family}" if family else "")
    if tf is None:
        reason = {"scanned": "image-only PDF, no text layer (needs OCR)",
                  "empty": "no extractable text",
                  "unknown-encoding": "text in an unrecognised legacy encoding"}.get(route, route)
        raise DecodeError(f"{route}: {reason}")

    # Flat text is built from the SAME word-based span reconstruction as the
    # editor/export (`_page_spans`), so spacing/order are consistent everywhere
    # (raw extract_text omits gap spaces on some fonts — e.g. Bijoy forms).
    with pdfplumber.open(source) as pp:
        pages = [_page_text_spaced(pp.pages[i], tf) for i in range(len(pp.pages))]
    text = "\n".join(pages)
    out_txt.write_text(text, encoding="utf-8")
    log.info("  wrote %s (%d chars)", out_txt.name, len(text))
    return out_txt


def _page_count(path):
    with pikepdf.open(str(path)) as p:
        return len(p.pages)


def _page_text_spaced(page, tf):
    """Flat page text from the word-based span reconstruction (see
    `_page_text_from_spans`)."""
    return _page_text_from_spans(_page_spans(page, tf))


def _page_text_from_spans(spans):
    """Flat text from already-computed spans: visual lines, each left-to-right,
    joined by the same gap rule `_page_spans` applies between words and by a
    newline across lines. Spans already carry route-corrected text."""
    return "\n".join(join_line(line) for line in _page_reading_order(spans))


# --------------------------------------------------------------------------- #
# Phase 2: structured document model (headings / paragraphs / tables), feeding
# the export renderers. Mirrors structure.build_document on the permissive stack
# by reconstructing PyMuPDF's get_text("dict") span hierarchy from pdfplumber
# chars (line clustering + same-font/size runs), with bold/italic inferred from
# the font name. The block-assembly helpers (Span/Block/_cell_text/_center_in)
# are reused UNCHANGED from structure.py.
# --------------------------------------------------------------------------- #
# A Bijoy subset must match a reference on this share of its outlines before
# that reference may correct its /ToUnicode.
_BIJOY_REPAIR_MIN = 0.80


def _append_bfchar(cmap_bytes, entries):
    """Append an overriding bfchar block to an existing /ToUnicode stream.

    Later mappings win in a CMap, so this corrects specific codes without
    touching -- or having to understand -- the rest of the producer's stream.
    Returns None if the stream has no endcmap to insert before.
    """
    try:
        text = cmap_bytes.decode("latin-1")
    except Exception:
        return None
    marker = text.rfind("endcmap")
    if marker < 0:
        return None
    block = []
    for i in range(0, len(entries), 100):
        chunk = entries[i:i + 100]
        block.append("%d beginbfchar" % len(chunk))
        block.extend("<%04X> <%s>" % (code, h) for code, h in chunk)
        block.append("endbfchar")
    joined = "\n".join(block) + "\n"
    return (text[:marker] + joined + text[marker:]).encode("latin-1")


# A producer that cannot name a cluster writes <FFFD> into /ToUnicode and the
# character is lost. It can still be recovered from a DIFFERENT VERSION of the
# same font, because a revision moves designs but rarely reorders glyphs: the
# subset's glyph IDs then line up with the reference's at a constant shift, and
# the font's own surviving entries say what that shift is. Deliberately strict —
# the evidence must be overwhelming, not merely best-available.
_OFFSET_MAX = 64             # how far two releases' glyph orders may drift
_OFFSET_MIN_PAIRS = 20       # BENGALI entries that must be comparable at all
_OFFSET_MIN_AGREE = 0.80     # ...and the share of them that must agree
_OFFSET_NEIGHBOURS = 4       # known codes near a gap that must ALL agree


def _glyph_order_offset(pairs):
    """(family, offset, agreement) for the reference whose glyph order these
    (code, codepoint) pairs line up with, or None.

    Agreement is measured against what the font ITSELF says, and counted over
    BENGALI codepoints only. The Bengali restriction is what makes the measure
    mean anything: every font orders the ASCII region the same way, so matching
    on it says only that both fonts have a space and a comma. Open_Model_Test's
    Kalpurush subset scores 58/62 against the Baloo Da 2 order -- 94%, a figure
    that would wave through an arbitrary reference -- and not one of those 58 is
    a Bengali character. Over Bengali alone the same subset scores 0, while the
    BalooDa2 subset this exists for scores 30 of 30.
    """
    bengali = [(code, cp) for code, cp in pairs
               if _BENGALI_LO <= cp <= _BENGALI_HI]
    if len(bengali) < _OFFSET_MIN_PAIRS:
        return None
    best = None
    for family in REFERENCES:
        order, cp_by_name = reference_codepoint_by_gid(family)
        if not order or not cp_by_name:
            continue
        for offset in range(-_OFFSET_MAX, _OFFSET_MAX + 1):
            agree = sum(1 for code, cp in bengali
                        if 0 <= code + offset < len(order)
                        and cp_by_name.get(order[code + offset]) == cp)
            if best is None or agree > best[2]:
                best = (family, offset, agree)
    if best is None or best[2] / len(bengali) < _OFFSET_MIN_AGREE:
        return None
    return best[0], best[1], best[2] / len(bengali)


# A producer that cannot map a subset at all sometimes emits a GENERATED
# FALLBACK: a stretch of consecutive codes mapped to consecutive code points.
# What gives it away is where that stretch lands -- it walks straight through
# code points Unicode does not assign, and nothing can decode to those. Such a
# table is not merely wrong in places, it is not a table at all, and the
# reference is better evidence than every Bengali entry in it.
_FALLBACK_MIN_RUN = 12          # consecutive codes before a walk is a pattern
_FALLBACK_MIN_UNASSIGNED = 4    # ...and impossible targets inside it
_OVERRIDE_MIN_PAIRS = 12        # codes outside the walk that must be testable
_OVERRIDE_MIN_AGREE = 0.60      # ...and how far the reference must agree


def _is_unassigned(cp):
    try:
        return unicodedata.category(chr(cp)) == "Cn"
    except Exception:
        return True


def _generated_fallback_codes(tu):
    """The codes of any generated-fallback walk in a parsed /ToUnicode.

    Returned so they can be EXCLUDED when judging a reference, not just
    replaced: scoring a reference against a table's junk measures the junk.
    BVSSCA's biggest subset agrees with Baloo Da 2 on 17% of its Bengali codes
    and on 82% of the seventeen its producer actually meant.
    """
    walk = sorted((c, v[0]) for c, v in tu.items() if v and len(v) == 1)
    found, run = set(), []

    def keep(run):
        if (len(run) >= _FALLBACK_MIN_RUN
                and sum(_is_unassigned(cp) for _, cp in run) >= _FALLBACK_MIN_UNASSIGNED):
            found.update(code for code, _ in run)

    for code, cp in walk:
        if run and code == run[-1][0] + 1 and cp == run[-1][1] + 1:
            run.append((code, cp))
        else:
            keep(run)
            run = [(code, cp)]
    keep(run)
    return found


def _decompose_alignment(tu, skip):
    """(family, offset, agreement) for the reference that explains what this
    font DID mean, or None.

    Unlike `_glyph_order_offset`, which compares against a reference's cmap,
    this compares against `decompose()` -- so a conjunct glyph, which no cmap
    has a code point for, still counts. That matters here because conjuncts are
    exactly what a broken table gets wrong.
    """
    items = [(code, list(cps)) for code, cps in tu.items()
             if cps and code not in skip
             and all(_BENGALI_LO <= c <= _BENGALI_HI for c in cps)]
    if len(items) < _OVERRIDE_MIN_PAIRS:
        return None
    best = None
    for family in REFERENCES:
        try:
            dec = Type0Decoder(family)
        except Exception:
            continue
        order, _ = reference_codepoint_by_gid(family)
        if not order:
            continue
        seen = {}

        def at(gid):
            if gid not in seen:
                seen[gid] = (dec.decompose(order[gid], top=True)
                             if 0 <= gid < len(order) else None)
            return seen[gid]

        for offset in range(-_OFFSET_MAX, _OFFSET_MAX + 1):
            agree = tested = 0
            for code, cps in items:
                got = at(code + offset)
                if got:
                    tested += 1
                    agree += (got == cps)
            if tested >= _OVERRIDE_MIN_PAIRS and (best is None or agree / tested > best[2]):
                best = (family, offset, agree / tested)
    return best if best and best[2] >= _OVERRIDE_MIN_AGREE else None


def _override_generated_fallback(pdf):
    """Replace a generated-fallback table's Bengali entries with the reference's.

    Returns the SUBSET-exact font names overridden, so the caller can reorder
    them: the reference names each glyph's own cluster while the glyph STREAM
    stays visual, exactly as after a rebuild. Subset-exact and not by family,
    because a rebuild covers every subset of its family while this covers only
    the subsets that actually qualified -- BVSSCA sets text in six BalooDa2
    subsets and four of them meet the gate. Reordering the other two as
    collateral (they share a base name) re-broke `মানবিক`.

    The most aggressive repair here -- it overrules mappings a producer wrote --
    so all three conditions must hold: the font is one we could NOT rebuild, its
    table contains a generated fallback, and a reference explains the codes
    outside that fallback. Measured over the corpus the three together select
    four subsets in one file and nothing else; dropping any one of them lets in
    fonts that decode correctly today.
    """
    touched = set()
    for font, base, _sub in _iter_fonts(pdf):
        if "/DescendantFonts" not in font or "/ToUnicode" not in font:
            continue
        try:
            stream = bytes(font.ToUnicode.read_bytes())
            tu = parse_simple_tounicode(stream)
        except Exception:
            continue
        fallback = _generated_fallback_codes(tu)
        if not fallback:
            continue
        found = _decompose_alignment(tu, fallback)
        if found is None:
            continue
        family, offset, agree = found
        order, _ = reference_codepoint_by_gid(family)
        dec = Type0Decoder(family)
        entries = []
        for code in sorted(tu):
            gid = code + offset
            if not 0 <= gid < len(order):
                continue
            cps = dec.decompose(order[gid], top=True)
            # Bengali answers only. The producer got the Latin right, and its
            # glyph order lines up there at a DIFFERENT shift -- overriding it
            # from this one turned `SSC/`, `A to Z` and `Daily Live MCQ Exam`
            # into `GG7#`, `5 hc N` and mojibake.
            if cps and all(_BENGALI_LO <= c <= _BENGALI_HI for c in cps):
                entries.append((code, utf16be_hex(cps)))
        if not entries:
            continue
        patched = _append_bfchar(stream, entries)
        if patched:
            font.ToUnicode = pdf.make_stream(patched)
            touched.add(base.lstrip("/"))
            log.info("  %s: generated-fallback table overridden from %s at "
                     "offset %+d (%d codes, %.0f%% agreement outside the "
                     "fallback)", base, family, offset, len(entries), 100 * agree)
    return touched


def _fill_unmapped_by_glyph_order(pdf):
    """Give a code the producer marked undecodable the character its glyph is.

    Only ever ADDS: codes the font already maps are left exactly as they are,
    so a wrong guess about the reference cannot damage text that was working.
    """
    filled = 0
    for font, base, _sub in _iter_fonts(pdf):
        if "/DescendantFonts" not in font or "/ToUnicode" not in font:
            continue
        try:
            stream = bytes(font.ToUnicode.read_bytes())
            orig = parse_simple_tounicode(stream)
        except Exception:
            continue
        gaps = [code for code, cps in orig.items() if cps == [0xFFFD]]
        # Bengali only, here and in _glyph_order_offset: a shared ASCII region
        # agrees between any two fonts and so vouches for nothing.
        pairs = [(code, cps[0]) for code, cps in orig.items()
                 if len(cps) == 1 and _BENGALI_LO <= cps[0] <= _BENGALI_HI]
        if not gaps or len(pairs) < _OFFSET_MIN_PAIRS:
            continue
        found = _glyph_order_offset(pairs)
        if found is None:
            continue
        family, offset, agree = found
        order, cp_by_name = reference_codepoint_by_gid(family)
        try:
            dec = Type0Decoder(family)
        except Exception:
            continue
        # A whole-font offset is not enough: two releases can agree on most of
        # the order and still disagree locally, and where they do the fill is
        # confident nonsense. So each gap is vetted against the known codes
        # NEAREST it -- which is exactly what separates the four conjuncts this
        # recovers (প্র ক্ষ গ্র ্য, every neighbour agreeing) from the two it
        # declines (their nearest neighbour disagrees, and the reference's
        # glyphs there really are the wrong ones).
        entries = []
        for code in sorted(gaps):
            gid = code + offset
            if not 0 <= gid < len(order):
                continue
            near = sorted(pairs, key=lambda p: abs(p[0] - code))[:_OFFSET_NEIGHBOURS]
            if not all(0 <= c + offset < len(order)
                       and cp_by_name.get(order[c + offset]) == cp
                       for c, cp in near):
                continue
            cps = dec.decompose(order[gid], top=True)
            # A decomposition carrying the reph sentinel (or any private-use
            # code) describes a POSITION, not a character, and has no business
            # in a repair that is only meant to name a glyph.
            if cps and not any(_PUA_LO <= cp < _PUA_HI for cp in cps):
                entries.append((code, utf16be_hex(cps)))
        if not entries:
            continue
        patched = _append_bfchar(stream, entries)
        if patched:
            font.ToUnicode = pdf.make_stream(patched)
            filled += len(entries)
            log.info("  %s: %d undecodable codes filled from %s at offset %+d "
                     "(%.0f%% agreement)", base, len(entries), family, offset,
                     100 * agree)
    return filled


def _repair_bijoy_tounicode(pdf):
    """Fix individual broken /ToUnicode entries on a legacy ANSI font.

    The Bijoy table is keyed by the character a legacy byte decodes to, and
    extraction reaches that through /ToUnicode -- which is sometimes wrong for a
    few glyphs. BD_Govt_form2's SutonnyMJ names TRIANGULAR BULLET and the two
    dot leaders where the font really has U+2030, U+0160 and U+2039 (‰ Š ‹ ->
    ৈ ৗ ্ক), turning যৌথ into যে․থ and নিষ্কাশন into নিস্‥াশন.

    Corrected by outline: a reference of the same design maps each shape to its
    ANSI codepoint. Deliberately NARROW -- a code is rewritten only where the
    current character is absent from the Bijoy table (so it can only ever emerge
    as junk) and the reference's is present. On this file the reference disagrees
    with /ToUnicode on 8 codes; five of those disagreements are ones where the
    EXISTING value is the usable one, and this rule leaves all five alone.
    """
    touched = 0
    for font, base, _sub in _iter_fonts(pdf):
        if font_kind(base)[0] != "bijoy":
            continue
        tt = _font_program(font)
        if tt is None:
            continue
        try:
            glyf = tt["glyf"]
            order = tt.getGlyphOrder()
        except Exception:
            continue
        sigs = {}
        for gid, gn in enumerate(order):
            sig = glyph_outline_sig(glyf, gn)
            if sig is not None:
                sigs[gid] = sig
        if not sigs:
            continue
        best, best_cov, best_map = None, 0.0, None
        for family in REFERENCES:
            shape_cp = reference_shape_codepoints(family)
            if not shape_cp:
                continue
            cov = sum(1 for sig in sigs.values() if sig in shape_cp) / len(sigs)
            if cov > best_cov:
                best, best_cov, best_map = family, cov, shape_cp
        if not best_map or best_cov < _BIJOY_REPAIR_MIN:
            continue
        gid2cids = _cid_to_gids(font)
        cid2gid = {}
        if gid2cids:
            for gid, cids in gid2cids.items():
                for cid in cids:
                    cid2gid[cid] = gid
        try:
            orig = parse_simple_tounicode(bytes(font.ToUnicode.read_bytes()))
        except Exception:
            continue
        fixes = []
        for code, cps in sorted(orig.items()):
            text = "".join(chr(c) for c in cps)
            gid = cid2gid.get(code, code)
            cp = best_map.get(sigs.get(gid))
            # A SINGLE non-Bengali character the table does not know is the only
            # repairable case: a multi-character or Bengali value means the
            # producer already converted that code.
            repairable = (len(text) == 1 and not _is_bengali(text)
                          and text not in conversionMap)
            if cp is not None and repairable and chr(cp) in conversionMap:
                fixes.append((code, utf16be_hex([cp])))
        fixed = len(fixes)
        if fixed:
            # APPEND a bfchar block to the original stream rather than rebuild
            # it. A later mapping wins, so appending overrides exactly these
            # codes while every other byte of the producer's CMap survives
            # verbatim -- rebuilding from parse_simple_tounicode() silently
            # dropped whatever the parser does not model, and that is what
            # turned স্থানীয় into স্ানীয়.
            patched = _append_bfchar(bytes(font.ToUnicode.read_bytes()), fixes)
            if patched is None:
                continue
            font.ToUnicode = pdf.make_stream(patched)
            touched += fixed
            log.info("  bijoy: %s matches %r on %.0f%% of outlines -> corrected "
                     "%d unusable /ToUnicode entries", base, best, 100 * best_cov,
                     fixed)
    return touched


def _visual_order_fonts(src, rebuilt):
    """Of the fonts we did NOT rebuild, those whose own text is in VISUAL order.

    Producers disagree, even for one font: BVSSCA-ZFRArtsPart-2 and
    Open_Model_Test_07_July_2023 both set Bangla in BalooDa2 subsets we cannot
    rebuild, and the first writes its /ToUnicode in logical order (reordering it
    turns `তারিখ` into `তারখি`) while the second writes visual (not reordering it
    leaves `হাজােরা` for `হাজারো`). So ask each font's own text, with the same
    conservative test the unicode route uses on a whole document.
    """
    per = {}
    with pdfplumber.open(src) as doc:
        for i in sample_pages(len(doc.pages)):
            for ch in doc.pages[i].chars:
                name = base_font(ch.get("fontname") or "")
                if name not in rebuilt:
                    per.setdefault(name, []).append(ch.get("text") or "")
    return {n for n, chars in per.items() if looks_visual_order("".join(chars))}


def _corrected_source(path, fixed_pdf=None):
    """Return (source, tf, route, family): a pdfplumber-openable source whose
    /ToUnicode has been repaired (BytesIO for type0/bijoy; the original path for
    unicode/none), plus a per-span transform tf(text, fontname). For type0, when
    `fixed_pdf` is given the corrected PDF is also written there (editor viewer)."""
    with pdfplumber.open(str(path)) as pdfp:
        route, family = classify_detailed_permissive(pdfp)
        visual = False
        if route == "unicode":
            sample = [pdfp.pages[i] for i in sample_pages(len(pdfp.pages))]
            visual = looks_visual_order("\n".join(_page_text(p) for p in sample))

    if route == "type0":
        buf = io.BytesIO()
        with pikepdf.open(str(path)) as pdf:
            fams = _present_unicode_families(pdf)
            if family and family not in fams:
                fams.insert(0, family)
            rebuilt = _inject_tounicode(pdf, set(fams))
            _fill_unmapped_by_glyph_order(pdf)
            # Kept apart from `rebuilt`, which is keyed by FAMILY: these are
            # single subsets. Both need reordering for the same reason -- a
            # mapping we generated from a reference is visual-order.
            overridden = _override_generated_fallback(pdf)
            pdf.save(buf)
            if fixed_pdf:                   # corrected PDF for the editor's viewer
                pdf.save(str(fixed_pdf))
        buf.seek(0)

        # A REBUILT font always needs reordering: the rebuild emits glyphs in
        # visual order by construction. The route, though, is a document-level
        # verdict while the repair is per font, and a document can take this
        # route on the strength of one font while its text sits in others —
        # BVSSCA-ZFRArtsPart-2 is routed type0 by a 3-glyph SolaimanLipiNormal
        # and sets every word in BalooDa2 subsets we cannot rebuild. Reordering
        # those unconditionally turned `তারিখ` into `তারখি`: 393 defects in one
        # file. So each untouched font is asked about its own text instead.
        buf.seek(0)
        visual = _visual_order_fonts(buf, rebuilt)
        buf.seek(0)

        def tf(text, font, _rebuilt=rebuilt, _visual=visual,
               _overridden=overridden):
            if (base_font(font) in _rebuilt or base_font(font) in _visual
                    or font.lstrip("/") in _overridden):
                text = reorder(text)
            return _strip_pua(unicodedata.normalize("NFC", text))
        return buf, tf, route, family

    if route == "bijoy":
        buf = io.BytesIO()
        with pikepdf.open(str(path)) as pdf:
            fams = _present_unicode_families(pdf)
            repaired = bool(fams and _inject_tounicode(pdf, set(fams)))
            _repair_bijoy_tounicode(pdf)
            pdf.save(buf)
        buf.seek(0)

        def tf(text, font):
            kind, _ = font_kind(font)
            if kind == "bijoy":
                out = bijoy_to_unicode(text, font)
            elif kind == "unicode-bangla" and repaired:
                out = _strip_pua(reorder(text))
            else:
                out = text
            return unicodedata.normalize("NFC", out)
        return buf, tf, route, family

    if route == "unicode":
        def tf(text, _font, _v=visual):
            return unicodedata.normalize("NFC", _strip_pua(reorder(text)) if _v else text)
        return str(path), tf, route, family

    return str(path), None, route, family


def _span_of(run, tf):
    lf = run["font"].lower()
    # Apply the route transform to the WHOLE span's raw (visual-order) text, so a
    # cluster `extract_words` split across two words (e.g. a split o-kar joined
    # with no space) is reunited by reorder(). Drop unmappable (cid:N) tokens.
    return Span(
        text=tf(_NOISE.sub("", run["raw"]), run["font"]),
        x=run["x0"], y=run["top"], w=run["x1"] - run["x0"], h=run["bot"] - run["top"],
        size=run["size"], bold="bold" in lf,
        italic=("italic" in lf or "oblique" in lf), font=run["font"],
        color=_rgb_hex(run.get("color")),
    )


def _page_spans(page, tf):
    """Reconstruct spans from pdfplumber WORDS (not raw chars).

    Raw `char['text']` joining drops gap-inferred spaces AND duplicates
    overlapping glyphs; `extract_words` gives gap-separated, de-duplicated words
    (tagged with fontname/size/text color). We coalesce consecutive
    same-font/size/color words on a line into a span, breaking on a large x-gap
    (so table cells/columns don't merge). A space is inserted between words
    only when the gap is a real space (~⅓ em); tiny/negative gaps — a split
    vowel that `extract_words` cut, e.g. কর্পো -> কর্পে|ারেশন at −0.1pt — are
    joined with no space so reorder() can recombine them. `tf` runs once on the
    assembled raw span text.
    """
    try:
        words = page.extract_words(use_text_flow=True,
                                    extra_attrs=["fontname", "size", "non_stroking_color"])
    except Exception:
        return []
    spans, cur = [], None
    for w in words:
        fn = w.get("fontname", "")
        sz = round(w.get("size", 12.0), 1)
        color = w.get("non_stroking_color")
        x0, x1, top, bot = w["x0"], w["x1"], w["top"], w["bottom"]
        em = max(sz, 1)
        # A ZERO-ADVANCE word is a combining mark the shaper placed by origin
        # rather than by advance. Nirmala paints reph that way, at an x just
        # PAST its base's advance: for ফর্ম the base run ফম ends at 162.88 and
        # the reph origin sits at 166.09. Measured normally that 3.21pt looks
        # like a word space, which splits the cluster into ফম + র্ and leaves
        # reorder() to attach the reph to the FOLLOWING word (ফম র্তৈরিকরণ).
        # So: glue such a mark to the current span with no separator, and do
        # NOT let its origin become the span's right edge -- the next word's
        # gap has to be measured from the base's advance, or the real word
        # space after the cluster is lost too.
        if (cur is not None and (x1 - x0) <= _MARK_MAX_ADVANCE
                and w.get("text", "") and base_font(fn) == base_font(cur["font"])
                and abs(sz - cur["size"]) < 0.1 and color == cur["color"]
                and abs(top - cur["top"]) <= em * 0.6
                and (x0 - cur["x1"]) <= em * 1.2):
            cur["raw"] += w.get("text", "")
            cur["bot"] = max(cur["bot"], bot)
            continue
        # Compare BASE font names: a producer may split one font across several
        # subsets (CIIBFK+SutonnyMJ and CIIBFL+SutonnyMJ), and comparing the
        # prefixed names breaks the span between them mid-cluster -- which is
        # how ক্রেতা came apart into েক্রতা, the pre-base vowel stranded in its
        # own span. The route transform keys off the base name anyway.
        cont = (cur is not None and base_font(fn) == base_font(cur["font"])
                and abs(sz - cur["size"]) < 0.1
                and color == cur["color"]
                and abs(top - cur["top"]) <= em * 0.6 and (x0 - cur["x1"]) <= em * 1.2)
        if cont:
            sep = " " if (x0 - cur["x1"]) > em * 0.18 else ""   # real space vs split cluster
            cur["raw"] += sep + w.get("text", "")
            cur["x1"] = x1
            cur["bot"] = max(cur["bot"], bot)
        else:
            if cur is not None:
                spans.append(_span_of(cur, tf))
            cur = {"font": fn, "size": sz, "color": color, "x0": x0, "x1": x1, "top": top, "bot": bot,
                   "raw": w.get("text", "")}
    if cur is not None:
        spans.append(_span_of(cur, tf))
    return [s for s in spans if s.text.strip()]


def _perm_tables(page):
    """(bbox, rows-of-cell-bboxes) per detected table; cell bbox or None."""
    try:
        tbls = page.find_tables()
    except Exception:
        return []
    out = []
    for t in tbls:
        rows = [[(tuple(c) if c else None) for c in row.cells] for row in t.rows]
        out.append((tuple(t.bbox), rows))
    return out


def _table_block(bbox, rows, spans, consumed):
    grid = [[_cell_text(cb, spans) if cb else "" for cb in row] for row in rows]
    if not any(any(c for c in r) for r in grid):
        return None
    bx0, by0, bx1, by1 = bbox
    for i, s in enumerate(spans):
        if _center_in(s, bbox):
            consumed.add(i)
    return Block("table", bx0, by0, bx1 - bx0, by1 - by0, rows=grid)


def _flow_blocks(free, body_size):
    """Cluster non-table spans into paragraph/heading blocks by vertical gaps."""
    if not free:
        return []
    # Same reading order the flat text uses — otherwise the structured export
    # and the flat text disagree about what order the page reads in.
    free = [s for line in _page_reading_order(free) for s in line]
    groups, cur = [], [free[0]]
    for s in free[1:]:
        if s.y - cur[-1].y > max(cur[-1].h, body_size) * 1.6:
            groups.append(cur); cur = [s]
        else:
            cur.append(s)
    groups.append(cur)
    out = []
    for g in groups:
        x0 = min(s.x for s in g); y0 = min(s.y for s in g)
        x1 = max(s.x + s.w for s in g); y1 = max(s.y + s.h for s in g)
        max_size = max(s.size for s in g)
        words = sum(len(s.text.split()) for s in g)
        is_heading = max_size >= body_size * _HEADING_SIZE_RATIO and words <= _HEADING_MAX_WORDS
        level = 1 if max_size >= body_size * 1.6 else (2 if max_size >= body_size * 1.3 else 3)
        out.append(Block("heading" if is_heading else "paragraph",
                         x0, y0, x1 - x0, y1 - y0, level=level, spans=g))
    return out


def _extract_page(page, tf):
    spans = _page_spans(page, tf)
    body = median([s.size for s in spans]) if spans else 12.0
    consumed, blocks = set(), []
    for bbox, rows in _perm_tables(page):
        blk = _table_block(bbox, rows, spans, consumed)
        if blk:
            blocks.append(blk)
    free = [s for i, s in enumerate(spans) if i not in consumed]
    blocks.extend(_flow_blocks(free, body))
    blocks = [b for line in _reading_order(blocks) for b in line]
    return Page(width=float(page.width), height=float(page.height), blocks=blocks)


def build_document_permissive(path):
    """Permissive-stack counterpart of `structure.build_document` — returns the
    same Document model so the `export` renderers work unchanged."""
    path = Path(path)
    source, tf, route, family = _corrected_source(path)
    if tf is None:
        return Document(title=path.name, route=route, family=family, pages=[])
    with pdfplumber.open(source) as pp:
        pages = [_extract_page(pp.pages[i], tf) for i in range(len(pp.pages))]
    return Document(title=path.name, route=route, family=family, pages=pages)


# --------------------------------------------------------------------------- #
# Phase 3: backend ports — editor spans + AcroForm widgets (PyMuPDF-free).
# --------------------------------------------------------------------------- #
_BOLD_FLAG, _ITALIC_FLAG = 1 << 4, 1 << 1   # PyMuPDF span flag bits (client contract)


def _rgb_hex(color):
    """pdfplumber `non_stroking_color` (grayscale float, RGB, or CMYK tuple, each
    0-1) -> '#rrggbb', or None if it's not a solid color we can convert."""
    if color is None:
        return None
    if isinstance(color, (int, float)):
        vals = [color]
    elif isinstance(color, (list, tuple)):
        vals = list(color)
    else:
        return None
    try:
        vals = [max(0.0, min(1.0, float(v))) for v in vals]
    except (TypeError, ValueError):
        return None
    if len(vals) == 1:
        r = g = b = vals[0]
    elif len(vals) == 3:
        r, g, b = vals
    elif len(vals) == 4:
        c, m, y, k = vals
        r, g, b = 1 - min(1.0, c + k), 1 - min(1.0, m + k), 1 - min(1.0, y + k)
    else:
        return None
    return "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))


def _page_rects(page):
    """Filled vector rectangles on the page (e.g. a colored highlight/banner box
    drawn behind text), in draw order — used to sample a text span's background
    color so an edit can preserve it instead of hard-coding white. Text glyphs
    themselves are pdfplumber `chars`, not `rects`, so this never picks up a
    letter's own fill color."""
    out = []
    for r in page.rects:
        if not r.get("fill"):
            continue
        hexc = _rgb_hex(r.get("non_stroking_color"))
        if hexc is None:
            continue
        out.append((r["x0"], r["top"], r["x1"], r["bottom"], hexc))
    return out


def _bg_for_span(span, rects):
    """Fill color of the topmost (last-drawn) rect under this span's center, or
    None when the span doesn't sit over any vector-filled rect."""
    cx, cy = span.x + span.w / 2, span.y + span.h / 2
    color = None
    for x0, top, x1, bottom, hexc in rects:
        if x0 <= cx <= x1 and top <= cy <= bottom:
            color = hexc
    return color


def _span_dict(s, bg=None, ink_by_font=None):
    return {
        "x": s.x, "y": s.y, "w": s.w, "h": s.h, "size": s.size,
        "font": s.font,
        "flags": (_BOLD_FLAG if s.bold else 0) | (_ITALIC_FLAG if s.italic else 0),
        "text": s.text,
        "bg": bg,
        "color": s.color,
        # {top, bottom, left} in em, or None when the font is not embedded or
        # carries no usable head table -- see _font_ink_em. Looked up by the
        # span's FULL font name (subset prefix included), because two subsets of
        # one family can carry different glyph sets and therefore different
        # extremes; base_font() collapsing them is right for span COALESCING but
        # wrong here.
        "ink": (ink_by_font or {}).get(s.font),
    }


def extract_document_stream(path, fixed_pdf=None):
    """Combined decode + editor-spans extraction, one pass per page.

    Replaces the old separate `decode_permissive` (flat text) and
    `extract_spans` (positioned spans) calls — each independently re-walked
    every page via `_page_spans`. Here `_page_spans(page, tf)` runs exactly
    ONCE per page and both the flat text and the positioned spans are derived
    from that single call.

    Returns `(meta, pages)`:
      meta  — {"route", "family", "decodable", "needs_ocr", "fixed_pdf_written"}.
      pages — a generator yielding {"page", "width", "height", "text", "spans",
              "images"} per page (spans shaped
              `{x,y,w,h,size,font,flags,text,bg,color,ink}` — `bg` is the '#rrggbb'
              fill color of the vector rect (if any) the span sits over, else
              None, so the editor can mask the span with its own background
              instead of hard-coded white; `color` is the '#rrggbb' fill color
              of the glyphs themselves (else None), so edited text can be
              redrawn in the original ink color instead of hard-coded black;
              `ink` is {top,bottom,left} in em (or None) saying how far this
              span's ORIGINAL glyphs can reach outside the reported bbox, so a
              mask over them can be sized from the source font's real outlines
              instead of a guessed constant — see _font_ink_em;
              images shaped via `_page_images` — the
              embedded-image identification feature rides along on this same
              per-page pass instead of needing its own endpoint). Empty for
              undecodable routes (never raises — same contract as before).
    """
    path = Path(path)
    try:
        source, tf, route, family = _corrected_source(path, fixed_pdf=fixed_pdf)
    except Exception as exc:  # a repair failure shouldn't 500 the upload
        log.warning("extract_document_stream: _corrected_source failed for %s: %s", path, exc)
        return {"route": "unknown-encoding", "family": None, "decodable": False,
                "needs_ocr": False, "fixed_pdf_written": False}, iter(())

    meta = {
        "route": route, "family": family, "decodable": tf is not None,
        "needs_ocr": route == "scanned",
        "fixed_pdf_written": bool(fixed_pdf) and route == "type0" and Path(fixed_pdf).exists(),
    }
    if tf is None:
        return meta, iter(())

    # One pass over the file's fonts, reused by every page: the map is keyed by
    # font name, and the same handful of fonts recurs on every page.
    ink_by_font = _ink_by_font(source)

    def _pages():
        with pdfplumber.open(source) as pp:
            for i, page in enumerate(pp.pages):
                try:
                    spans = _page_spans(page, tf)
                    rects = _page_rects(page)
                    yield {
                        "page": i + 1, "width": float(page.width), "height": float(page.height),
                        "text": _page_text_from_spans(spans),
                        "spans": [_span_dict(s, _bg_for_span(s, rects), ink_by_font) for s in spans],
                        "images": _page_images(page),
                    }
                except Exception as exc:  # one bad page shouldn't drop the rest
                    log.warning("extract_document_stream: page %d failed for %s: %s", i + 1, path, exc)
                    yield {"page": i + 1, "width": float(page.width), "height": float(page.height),
                           "text": "", "spans": [], "images": []}

    return meta, _pages()


def _inherit(annot, key):
    """A widget field attribute, walking the /Parent chain (AcroForm inheritance)."""
    obj, seen = annot, 0
    while obj is not None and seen < 8:
        try:
            if key in obj:
                return obj[key]
        except Exception:
            return None
        obj = obj.get("/Parent")
        seen += 1
    return None


def _qualified_name(annot):
    """Fully-qualified field name (parent.child...), matching PyMuPDF's
    `field_name` — the partial /T values from the field-tree root down."""
    parts, obj, seen = [], annot, 0
    while obj is not None and seen < 8:
        try:
            t = obj.get("/T")
        except Exception:
            break
        if t is not None:
            parts.insert(0, str(t))
        obj = obj.get("/Parent")
        seen += 1
    return ".".join(parts)


def _field_type(ft, ff):
    ft = str(ft or "")
    ff = int(ff or 0)
    if ft == "/Tx":
        return "text"
    if ft == "/Btn":
        if ff & (1 << 15):          # Radio (spec bit 16, 1-based)
            return "radio"
        if ff & (1 << 16):          # Pushbutton (spec bit 17)
            return "text"
        return "checkbox"
    if ft == "/Ch":
        return "combo" if ff & (1 << 17) else "listbox"   # Combo = spec bit 18
    if ft == "/Sig":
        return "signature"
    return "text"


def _opt_list(opt):
    if opt is None:
        return []
    out = []
    try:
        for o in opt:
            # each entry is a string, or [export_value, display_text]
            out.append(str(o[1]) if hasattr(o, "__len__") and not isinstance(o, str) and len(o) > 1 else str(o))
    except Exception:
        return []
    return out


def _rotate_point(pt, turns, w, h):
    """One 90-clockwise turn per `turns` (0-3), matching pdfplumber's
    Page.annots `rotate_point` — ported here so a rotated page's fields end up
    in the same rotation-normalized coordinate space pdfplumber produces for
    text spans (which the frontend's span-based coordinate space already
    assumes). `w`/`h` are the page's POST-rotation (already swapped for
    90/270) width/height."""
    x, y = pt
    for i in range(turns):
        comp = w if i == turns % 2 else h
        x, y = y, comp - x
    return (x, y)


def extract_forms(path):
    """AcroForm widgets per page (top-left PDF-point rects) — the permissive
    counterpart of `decoder_service.extract_forms`, via pikepdf. Pages with no
    widgets are omitted.

    Field rects and page width/height are normalized for the page's /Rotate
    (0/90/180/270), matching pdfplumber's rotation handling for text spans
    (see Page._normalize_box/_invert_box/annots in pdfplumber/page.py) — a
    page whose intrinsic /Rotate is 90 or 270 (common for landscape content
    stored as a rotated portrait MediaBox) previously came back with raw,
    un-rotated width/height and rects, silently misaligning form-field
    overlays against the (correctly rotated) rendered page."""
    pages = []
    with pikepdf.open(str(path)) as pdf:
        for i, page in enumerate(pdf.pages):
            try:
                mb = [float(v) for v in page.MediaBox]
            except Exception:
                mb = [0.0, 0.0, 612.0, 792.0]
            mx0, my0, mx1, my1 = mb
            raw_w, raw_h = mx1 - mx0, my1 - my0
            try:
                rotation = int(page.get("/Rotate", 0)) % 360
            except Exception:
                rotation = 0
            swapped = rotation in (90, 270)
            page_w, page_h = (raw_h, raw_w) if swapped else (raw_w, raw_h)
            turns = rotation // 90

            annots = page.get("/Annots")
            if annots is None:
                continue
            fields = []
            for a in annots:
                try:
                    if str(a.get("/Subtype", "")) != "/Widget":
                        continue
                    rect = [float(v) for v in a.Rect]
                except Exception:
                    continue
                ft = _inherit(a, "/FT"); ff = _inherit(a, "/Ff")
                ftype = _field_type(ft, int(ff) if ff is not None else 0)
                name = _qualified_name(a)
                val = _inherit(a, "/V")
                if ftype == "checkbox":
                    value = val is not None and str(val).lstrip("/").lower() not in (
                        "off", "no", "false", "0", "")
                else:
                    value = str(val).lstrip("/") if val is not None else ""
                # Origin-relative (mediabox-zeroed), pre-rotation corners.
                zx0, zy0 = rect[0] - mx0, rect[1] - my0
                zx1, zy1 = rect[2] - mx0, rect[3] - my0
                pt0 = _rotate_point((zx0, zy0), turns, page_w, page_h)
                pt1 = _rotate_point((zx1, zy1), turns, page_w, page_h)
                x0, x1 = sorted((pt0[0], pt1[0]))
                y0, y1 = sorted((pt0[1], pt1[1]))
                fields.append({
                    "name": name,
                    "type": ftype,
                    "x": x0, "y": page_h - y1, "w": x1 - x0, "h": y1 - y0,
                    "value": value,
                    "options": _opt_list(_inherit(a, "/Opt")),
                })
            if fields:
                pages.append({"page": i + 1, "width": page_w,
                              "height": page_h, "fields": fields})
    return {"pages": pages}
