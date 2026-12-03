"""Path A: Type0 Unicode fonts with a broken /ToUnicode (Kalpurush, Nikosh).

The embedded subset's own `cmap` is correct, but GSUB is stripped during PDF
embedding, so conjuncts/ligatures cannot be decomposed from the subset alone.
`Type0Decoder` rebuilds a corrected /ToUnicode CMap from the subset cmap plus a
same-family reference font's GSUB (lifted by glyph ID, which aligns). The caller
(`bangla_decoder.permissive`) injects it, re-extracts with pdfplumber, then
reorders visual->logical and NFC-normalizes.

Reph and the three phala forms are stored by the font in visual order; their
true logical meaning is recovered from the OpenType feature tag (rphf -> reph
sentinel; blwf/pstf -> [hasant, consonant]). Kalpurush instead uses the
hand-verified GID patch tables in data.kalpurush_patches.
"""
import logging
import re

from fontTools import agl
from fontTools.ttLib import TTFont

from ..config import REPH, reference_path
from ..data.kalpurush_patches import KALPURUSH_OVERRIDE, KALPURUSH_SPECIAL
from ..exceptions import DecodeError
from ..fonts import gid_name
from ..reorder import CONS, HASANT

log = logging.getLogger(__name__)

_UNI_NAME = re.compile(r"^uni([0-9A-Fa-f]{4})$")
_PUA = range(0xE000, 0xF900)        # private-use area (font-private decorations)
_NON_PRINTING = {".notdef", "glyph00001", "glyph00002"}


def utf16be_hex(cps):
    """Encode codepoints as the UTF-16BE hex string a bfchar entry expects."""
    return "".join(chr(c) for c in cps).encode("utf-16-be").hex().upper()


def glyph_outline_sig(glyf, name):
    """A shape signature for matching a subset glyph to a reference-font glyph.

    A glyph's outline coordinates are identical across font versions and survive
    subsetting/GID-renumbering, so an exact (contour-ends, points, on/off-curve
    flags) tuple identifies the same glyph regardless of how it was renumbered.
    Used to decode SIMPLE TrueType subsets whose embedded cmap/ToUnicode is
    missing or wrong but whose glyphs are the genuine reference font's outlines.
    Composite or empty glyphs are not shape-matchable -> None.
    """
    try:
        g = glyf[name]
    except Exception:
        return None
    if getattr(g, "numberOfContours", 0) <= 0:          # empty or composite
        return None
    if getattr(g, "isComposite", lambda: False)():
        return None
    return (tuple(g.endPtsOfContours), tuple(map(tuple, g.coordinates)), tuple(g.flags))


def _hex_to_cps(h):
    b = bytes.fromhex(h)
    return [int.from_bytes(b[i:i + 2], "big") for i in range(0, len(b) - 1, 2)]


# A /ToUnicode code is at most 2 bytes (4 hex digits), and a bfrange can
# therefore span at most a 16-bit code space. Both are spec limits; they are
# repeated here as hard guards because a stream is untrusted input.
_MAX_CODE_HEX = 4
_MAX_RANGE = 0x10000


def parse_simple_tounicode(data):
    """Parse a 1-byte-code /ToUnicode CMap into {code: [codepoints]}.

    Used to PRESERVE a simple font's existing (usually-correct) Latin/punctuation
    mappings while we override only its Bengali codes — extracted Latin text like
    'NID' or '-' must not be clobbered by a shape-match guess.
    """
    if not data:
        return {}
    text = data.decode("latin-1", "replace")
    out = {}
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for m in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            out[int(m.group(1), 16)] = _hex_to_cps(m.group(2))
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for m in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            # The spec requires a bfrange's two bounds to be the same byte
            # width, and this parser only claims 1-byte codes. Enforcing both is
            # not pedantry -- it is what stops the loop below from running
            # forever. 34-BCS's Kalpurush carries the legal line
            #   <09B709CD099F> <09B709CD099F09CD09B0> <09BF>
            # whose bounds this regex happily reads as a range of 4.6e22 codes;
            # expanding it allocated until the process died. Eighteen Type0
            # fonts in the corpus carry such a line, reachable whenever a font
            # is NOT rebuilt first.
            lo_hex, hi_hex = m.group(1), m.group(2)
            if len(lo_hex) != len(hi_hex) or len(lo_hex) > _MAX_CODE_HEX:
                continue
            lo, hi, base = int(lo_hex, 16), int(hi_hex, 16), _hex_to_cps(m.group(3))
            if not 0 <= hi - lo < _MAX_RANGE:
                continue
            for i, c in enumerate(range(lo, hi + 1)):
                out[c] = (base[:-1] + [base[-1] + i]) if base else []
    return out


class Type0Decoder:
    """Rebuilds /ToUnicode for one font family. State is per-instance so two
    families never share maps."""

    def __init__(self, family):
        self.family = family
        # Kalpurush has hand-verified GID patches; other families rely purely on
        # the embedded cmap + reference GSUB + AGL names. Copy so the shared
        # module dicts are never mutated.
        self.special = dict(KALPURUSH_SPECIAL) if family == "kalpurush" else {}
        self.override = dict(KALPURUSH_OVERRIDE) if family == "kalpurush" else {}
        self.name2uni = {}    # glyphNNNNN -> codepoint (from cmaps)
        self.name2cps = {}    # glyphNNNNN -> [codepoints] (AGL fallback)
        self.rev_lig = {}     # ligature glyphNNNNN -> [component glyphNNNNN]
        self.rev_single = {}  # output glyphNNNNN -> input glyphNNNNN
        self.subjoin = {}     # below/post-base form glyph -> its consonant cp
        self.ref_uni = {}     # glyph -> codepoint, from the REFERENCE cmap only
        self.sig2name = {}    # reference glyph outline signature -> reference name
        self.sig2gid = {}     # ...and -> reference GID, for alignment tests
        self.unmapped = {}
        self._collect_ref(TTFont(str(reference_path(family))))

    @staticmethod
    def _reg(table, keys, value):
        """Register `value` under every alias key (first-writer-wins)."""
        for k in keys:
            table.setdefault(k, value)

    def _alias(self, g, ref_name):
        """The keys a reference glyph is addressable by in a subset.

        Subsets name glyphs one of two ways: by GID placeholder
        ('glyphNNNNN', e.g. NikoshBAN) or descriptively (e.g. Nikosh2's
        'FLnnn'/'bindu'). Both are valid only because the subset's glyph
        order matches the reference's, so we index every reference mapping
        under BOTH the GID-placeholder key and the descriptive name and let
        whichever the subset uses resolve."""
        gid_key = gid_name(g(ref_name))
        return (gid_key,) if ref_name == gid_key else (gid_key, ref_name)

    def _collect_ref(self, ref):
        """Lift cmap + GSUB from the full reference font, indexed by both the
        subset's GID-based 'glyphNNNNN' namespace and the reference's
        descriptive glyph names (see _alias)."""
        g = ref.getGlyphID
        cmap = ref.getBestCmap()
        for u, gn in cmap.items():
            self._reg(self.name2uni, self._alias(g, gn), u)
            # ...and again, kept separate from the subset cmaps merged later by
            # add_subset_cmap(), so decompose() can trust it as authoritative.
            self._reg(self.ref_uni, self._alias(g, gn), u)
        if "GSUB" not in ref or not ref["GSUB"].table.LookupList:
            raise DecodeError(f"{self.family} reference font has no usable GSUB.")
        gsub = ref["GSUB"].table
        name2cp = {gn: u for u, gn in cmap.items()}   # reference glyph name -> codepoint
        # lookup index -> OpenType feature tags
        lk_feat = {}
        if gsub.FeatureList:
            for fr in gsub.FeatureList.FeatureRecord:
                for li in fr.Feature.LookupListIndex:
                    lk_feat.setdefault(li, set()).add(fr.FeatureTag)
        for li, lk in enumerate(gsub.LookupList.Lookup):
            feats = lk_feat.get(li, set())
            # rphf maps [ra, hasant] -> a reph glyph. Pin that glyph to the REPH
            # sentinel so it is repositioned before its base by reorder() even
            # when it is a COMPONENT of a larger ligature (e.g. Nikosh2 stores
            # "র্ড" as one glyph that decomposes to [da, reph]); without this the
            # reph stays a trailing ra+hasant and renders as ডর্ instead of র্ড.
            is_rphf = self.family != "kalpurush" and "rphf" in feats
            for st in lk.SubTable:
                kind = lk.LookupType
                # LookupType 7 is Extension Substitution: a wrapper holding the
                # real subtable and its type. Nirmala stores its ENTIRE GSUB
                # this way, so branching on lk.LookupType alone reads none of
                # it -- the family then decodes from its cmap only and every
                # conjunct silently drops out of the text.
                if kind == 7 and hasattr(st, "ExtSubTable"):
                    kind, st = st.ExtensionLookupType, st.ExtSubTable
                if kind == 1:                         # single substitution
                    for src, dst in st.mapping.items():
                        if src != dst:
                            self._reg(self.rev_single, self._alias(g, dst),
                                      gid_name(g(src)))
                            if is_rphf:
                                self._reg(self.override, self._alias(g, dst), [REPH])
                elif kind == 4:                       # ligature substitution
                    for first, ligs in st.ligatures.items():
                        for lig in ligs:
                            comps = [first] + list(lig.Component)
                            keys = self._alias(g, lig.LigGlyph)
                            self._reg(self.rev_lig, keys,
                                      [gid_name(g(c)) for c in comps])
                            if is_rphf:
                                self._reg(self.override, keys, [REPH])
                            # below/post-base consonant == a phala form. The font
                            # stores it visually as [consonant, hasant]; pin it to
                            # logical [hasant, consonant] so composites inherit it.
                            elif (self.family != "kalpurush" and (feats & {"blwf", "pstf"})
                                    and name2cp.get(first) in CONS):
                                self._reg(self.subjoin, keys, name2cp[first])
                # LookupType 6 (chaining contextual) intentionally ignored.
        for gn, cp in self.subjoin.items():           # apply after rev_lig built
            self.override[gn] = [HASANT, cp]          # ্C (phala form)
        # AGL fallback for descriptively-named glyphs with no cmap/lookup entry.
        for gid, gn in enumerate(ref.getGlyphOrder()):
            sub = gid_name(gid)
            if (sub in self.name2uni or sub in self.rev_lig or sub in self.rev_single
                    or sub in self.override or sub in self.special):
                continue
            cps = [ord(c) for c in agl.toUnicode(gn)]
            if cps and not all(c in _PUA for c in cps):   # skip private-use
                self._reg(self.name2cps, (sub, gn) if gn != sub else (sub,), cps)
        # Outline signatures for shape-matching SIMPLE TrueType subsets (whose
        # glyphs are this reference's outlines but with renumbered GIDs and a
        # missing/broken cmap). Keyed to the reference's own glyph names so the
        # match feeds straight into decompose().
        if "glyf" in ref:
            glyf = ref["glyf"]
            for gid, gn in enumerate(ref.getGlyphOrder()):
                sig = glyph_outline_sig(glyf, gn)
                if sig is not None:
                    if sig not in self.sig2name:
                        self.sig2name[sig] = gn
                        # The reference GID too, so alignment can be tested by
                        # POSITION. Testing it by name is wrong for any
                        # reference that kept descriptive glyph names, where
                        # sig2name never returns a 'glyphNNNNN' string.
                        self.sig2gid[sig] = gid

    def add_subset_cmap(self, tt):
        """Merge an embedded subset's own cmap (already in glyphNNNNN namespace).

        A malformed subset may have no cmap table (KeyError) or no usable
        Unicode subtable (getBestCmap() -> None). In that case we contribute
        nothing and fall back to the reference-derived maps rather than crash.
        """
        try:
            cmap = tt.getBestCmap()
        except Exception:
            cmap = None
        if not cmap:
            return
        for u, gn in cmap.items():
            self.name2uni.setdefault(gn, u)

    def name_cps(self, gn):
        if gn in self.override:
            return self.override[gn]
        if gn in self.special:
            return self.special[gn]
        if gn in self.name2uni:
            return [self.name2uni[gn]]
        if gn in self.name2cps:
            return self.name2cps[gn]
        m = _UNI_NAME.match(gn)
        if m:
            return [int(m.group(1), 16)]
        return None

    def decompose(self, gn, top=True, depth=0):
        # khanda-ta vs t+hasant depends on whether the glyph stands alone
        if self.family == "kalpurush" and gn == "glyph00556":
            return [0x09CE] if top else [0x09A4, 0x09CD]
        if gn in self.override:
            return self.override[gn]
        # A glyph the REFERENCE cmap maps a codepoint to simply IS that
        # codepoint, so it must not be taken apart by GSUB. SolaimanLipi ships
        # a ligature rule composing র from ব + NUKTA; decomposing bn_ra through
        # it yielded ব় and turned সরকার into সব়কাব়. Checked after `override`
        # (which holds the hand-verified reph/phala pins) and restricted to
        # real codepoints, so a font that maps conjuncts into the private-use
        # area still decomposes normally.
        cp = self.ref_uni.get(gn)
        if cp is not None and cp not in _PUA:
            return [cp]
        if depth > 12:
            return self.name_cps(gn) or []
        if gn in self.rev_lig:
            out = []
            for comp in self.rev_lig[gn]:
                out += self.decompose(comp, False, depth + 1)
            return out
        if gn in self.rev_single:
            return self.decompose(self.rev_single[gn], top, depth + 1)
        cps = self.name_cps(gn)
        if cps is None:
            self.unmapped[gn] = self.unmapped.get(gn, 0) + 1
            return []
        return cps

    def build_cmap(self, glyph_order, gid2cids=None):
        """Build a corrected ToUnicode CMap stream for one subset's glyph order.

        `gid2cids` re-keys the result from glyph ID to CHARACTER ID, for a
        font whose /CIDToGIDMap is a stream rather than /Identity. A
        /ToUnicode CMap is addressed by the code in the content stream --
        the CID -- so emitting GIDs there decodes every glyph as some other
        glyph. Omit it when CID == GID.
        """
        entries = []
        for gid, gn in enumerate(glyph_order):
            cps = self.decompose(gn, top=True)
            # A bare reph glyph decomposes to র+্; emit the sentinel so reorder()
            # repositions it before its base (Kalpurush pins this via OVERRIDE).
            if self.family != "kalpurush" and cps == [0x09B0, HASANT]:
                cps = [REPH]
            if cps:
                entries.extend(self._keyed(gid, cps, gid2cids))
        return self._cmap_stream(entries)

    @staticmethod
    def _keyed(gid, cps, gid2cids):
        """(code, hex) pairs for one glyph: its CIDs, or the GID itself."""
        h = utf16be_hex(cps)
        if gid2cids is None:
            return [(gid, h)]
        return [(cid, h) for cid in gid2cids.get(gid, ())]

    @staticmethod
    def _cmap_stream(entries):
        """Serialise (gid, utf16be-hex) pairs as a /ToUnicode CMap stream."""
        lines = [
            "/CIDInit /ProcSet findresource begin",
            "12 dict begin", "begincmap",
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
            "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
            "1 begincodespacerange <0000> <FFFF> endcodespacerange",
        ]
        for i in range(0, len(entries), 100):
            chunk = entries[i:i + 100]
            lines.append(f"{len(chunk)} beginbfchar")
            for gid, h in chunk:
                lines.append(f"<{gid:04X}> <{h}>")
            lines.append("endbfchar")
        lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
        return "\n".join(lines).encode("latin-1")

    def outline_alignment(self, tt):
        """(matched, aligned, shapeable) for one subset against the reference.

        `matched`  glyphs whose outline is found in the reference at all.
        `aligned`  ...and that sit at the SAME glyph ID as in the reference.

        The Type0 path addresses reference maps by GID placeholder name, which
        is only valid when the subset preserved the reference's glyph order.
        Some producers renumber it (mPDF's SolaimanLipi subsets match this
        reference on 199 of 200 outlines but agree on fewer than half the GIDs),
        and decoding those by GID silently yields a different glyph for every
        code. Comparing the two counts says which addressing is safe.
        """
        try:
            glyf = tt["glyf"]
            order = tt.getGlyphOrder()
        except Exception:
            return 0, 0, 0
        matched = aligned = shapeable = 0
        for gid, gn in enumerate(order):
            sig = glyph_outline_sig(glyf, gn)
            if sig is None:
                continue
            shapeable += 1
            ref = self.sig2name.get(sig)
            if ref is None:
                continue
            matched += 1
            if self.sig2gid.get(sig) == gid:
                aligned += 1
        return matched, aligned, shapeable

    def build_cmap_by_outline(self, tt, gid2cids=None, orig_tounicode=b""):
        """Build a /ToUnicode for a subset whose GIDs were RENUMBERED.

        Identical to `build_cmap` except each subset glyph is identified by its
        OUTLINE rather than by its glyph ID, so the reference's cmap and GSUB
        can still be reached. Returns None if too little of the subset matches
        to be worth trusting.

        The font's EXISTING /ToUnicode is kept as the base layer and only
        overridden where a glyph shape-matches. Outline matching cannot see a
        glyph with no contours -- the SPACE above all -- so rebuilding from
        shapes alone silently dropped every word break
        (`গণপ্রজাতন্ত্রীবাংলাদেশসরকার`). The codes it cannot speak for are
        exactly the ones the original mapped correctly anyway.
        """
        try:
            glyf = tt["glyf"]
            order = tt.getGlyphOrder()
        except Exception:
            return None
        # base layer: whatever the font already said, keyed by code. Filtered,
        # because a broken /ToUnicode is why we are here: mPDF's contains NULs
        # and lone surrogates, which utf16be_hex cannot encode and which took
        # the whole family down with a UnicodeEncodeError.
        entries = []
        for code, cps in sorted(parse_simple_tounicode(orig_tounicode).items()):
            usable = [c for c in cps if 0 < c < 0x110000 and not 0xD800 <= c <= 0xDFFF]
            if usable:
                entries.append((code, utf16be_hex(usable)))
        for gid, gn in enumerate(order):
            sig = glyph_outline_sig(glyf, gn)
            if sig is None:
                continue
            ref = self.sig2name.get(sig)
            if ref is None:
                continue
            cps = self.decompose(ref, top=True)
            if self.family != "kalpurush" and cps == [0x09B0, HASANT]:
                cps = [REPH]
            if cps:
                entries.extend(self._keyed(gid, cps, gid2cids))
        if not entries:
            return None
        return self._cmap_stream(entries)

    def build_simple_cmap(self, tt, orig_tounicode=b""):
        """Build a CODE-keyed /ToUnicode for a SIMPLE TrueType subset.

        A simple font's content stream addresses glyphs by 1-byte character code
        (not GID), so the CMap must be keyed by code. We map code -> glyph (via
        the subset's own cmap, falling back to code==GID), shape-match the glyph
        to the reference font (`sig2name`), and decode via the reference maps.

        We only OVERRIDE codes that shape-match to a Bengali result; for every
        other code (Latin, digits, punctuation) we keep the subset's existing
        /ToUnicode entry, since shape-matching Latin glyphs is unreliable and the
        original Latin mapping is usually correct. Returns the CMap bytes, or None
        if nothing could be mapped.
        """
        if "glyf" not in tt:
            return None
        glyf = tt["glyf"]
        order = tt.getGlyphOrder()
        hmtx = tt["hmtx"] if "hmtx" in tt else None
        orig = parse_simple_tounicode(orig_tounicode)
        code2name = {}
        try:
            for st in tt["cmap"].tables:
                if st.platformID in (1, 3):
                    for code, gn in st.cmap.items():
                        code2name.setdefault(code, gn)
        except Exception:
            pass

        def is_bengali(cps):
            return any(0x0980 <= c <= 0x09FF or c == REPH for c in cps)

        entries = []
        for code in range(256):
            gn = code2name.get(code) or (order[code] if code < len(order) else None)
            # NB: don't skip _NON_PRINTING names here — in a simple subset
            # 'glyph00001'/'glyph00002' are real glyphs; shape-matching decides.
            mine = []
            if gn and gn != ".notdef":
                sig = glyph_outline_sig(glyf, gn)
                if sig is not None:
                    rn = self.sig2name.get(sig)
                    mine = self.decompose(rn, top=True) if rn else []
                    if self.family != "kalpurush" and mine == [0x09B0, HASANT]:
                        mine = [REPH]
            if is_bengali(mine):
                cps = mine                       # override: trust shape-match for Bengali
            elif code in orig:
                cps = orig[code]                 # keep the original (correct) mapping
            else:
                # Non-Bengali code with no original /ToUnicode: leave it OUT so the
                # viewer keeps using the font's /Encoding (WinAnsi etc.), which
                # decodes Latin/digits/punct correctly. Shape-matching Latin here
                # is unreliable (the subset's cmap is often mislabelled, e.g.
                # code 'D' -> glyph 'd'), so we must not emit a guess.
                continue
            if cps:
                entries.append((code, utf16be_hex(cps)))
        if not entries:
            return None
        lines = [
            "/CIDInit /ProcSet findresource begin",
            "12 dict begin", "begincmap",
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
            "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
            "1 begincodespacerange <00> <FF> endcodespacerange",
        ]
        for i in range(0, len(entries), 100):
            chunk = entries[i:i + 100]
            lines.append(f"{len(chunk)} beginbfchar")
            for code, h in chunk:
                lines.append(f"<{code:02X}> <{h}>")
            lines.append("endbfchar")
        lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
        return "\n".join(lines).encode("latin-1")

    def real_unmapped(self, limit=10):
        """Unmapped glyphs excluding expected non-printing ones, top `limit`."""
        real = {k: v for k, v in self.unmapped.items()
                if not (k.startswith(".") or k in _NON_PRINTING)}
        return dict(sorted(real.items(), key=lambda kv: -kv[1])[:limit])
