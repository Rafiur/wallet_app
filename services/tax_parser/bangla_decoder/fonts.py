"""Font-name helpers and family classification."""
from functools import lru_cache

from fontTools.ttLib import TTFont

from .config import BIJOY_NAMES, REFERENCES, reference_path


def base_font(name):
    """Strip the 'ABCDEF+' subset prefix from a PDF base-font name."""
    return name.split("+", 1)[-1] if "+" in name else name


# Weight markers in a PDF BaseFont name -> the family-key suffix carrying that
# weight's own reference. Semilight is tested first: it is a distinct face, and
# a name may spell it alongside other tokens.
_WEIGHTS = (("semilight", "-semilight"), ("bold", "-bold"))


def _weighted(family, low):
    """Refine a family key to the weight the font name declares.

    A reference font must match the subset's WEIGHT, not just its family: bold
    outlines are not regular outlines, so a bold subset scored against a regular
    reference matches ~1% by outline signature and rebuilds into plausible-but-
    wrong conjuncts. Families with no weight-specific reference registered are
    returned unchanged, so this is inert for kalpurush / nikosh / nikosh2.
    """
    for marker, suffix in _WEIGHTS:
        if marker in low and family + suffix in REFERENCES:
            return family + suffix
    return family


def font_kind(name):
    """Classify a font by name.

    Returns (kind, family) where kind is one of:
      "unicode-bangla" — a repairable Type0 family (family is its key)
      "bijoy"          — a legacy ANSI font (family is None)
      "latin"          — anything else (family is None)
    """
    low = base_font(name).lower()
    # Longest family name first so "Nikosh2" matches "nikosh2", not "nikosh"
    # (the latter is a substring of the former but a different 967-glyph font).
    for family in sorted(REFERENCES, key=len, reverse=True):
        if family in low:
            return "unicode-bangla", _weighted(family, low)
    if any(fragment in low for fragment in BIJOY_NAMES):
        return "bijoy", None
    return "latin", None


def gid_name(gid):
    """The fontTools placeholder name for an unnamed glyph at this glyph ID."""
    return f"glyph{gid:05d}"


# Minimum glyph-order alignment to accept an embedded font as a reference family
# by FINGERPRINT (rather than by name). 0.90 admits full / near-full embeds whose
# glyph order is preserved (the anonymized-but-complete case, e.g. a Nikosh font
# renamed "CIDFont+F1") while rejecting renumbered subsets — those score low here
# and still resolve via their retained family name through font_kind().
_FINGERPRINT_MIN = 0.90


@lru_cache(maxsize=None)
def _reference_glyph_order(family):
    """Cached glyph-name order of a reference TTF; None if it can't be loaded."""
    try:
        return tuple(TTFont(str(reference_path(family))).getGlyphOrder())
    except Exception:
        return None


# A subset must match a reference on at least this share of its outlines for
# that reference to be believed over the name the producer wrote, and the named
# family must score below _OUTLINE_NAME_MAX for the override to fire at all.
_OUTLINE_STRONG = 0.80
_OUTLINE_NAME_MAX = 0.05


@lru_cache(maxsize=None)
def _reference_signatures(family):
    """Outline signatures of a reference TTF, cached; empty if unloadable."""
    from .decoders.type0 import glyph_outline_sig   # local: import cycle
    try:
        ref = TTFont(str(reference_path(family)))
        glyf = ref["glyf"]
        order = ref.getGlyphOrder()
    except Exception:
        return frozenset()
    return frozenset(s for s in (glyph_outline_sig(glyf, gn) for gn in order)
                     if s is not None)


def _outline_coverage(subset_sigs, family):
    refs = _reference_signatures(family)
    if not subset_sigs or not refs:
        return 0.0
    return len(subset_sigs & refs) / len(subset_sigs)


@lru_cache(maxsize=None)
def reference_shape_codepoints(family):
    """{outline signature: codepoint} for a reference, from its cmap.

    For a legacy ANSI font that codepoint IS the byte the Bijoy table is keyed
    by, so matching a subset glyph by shape yields the character directly --
    no GSUB required, which matters because these fonts have none.
    """
    from .decoders.type0 import glyph_outline_sig   # local: import cycle
    try:
        ref = TTFont(str(reference_path(family)))
        glyf = ref["glyf"]
        cmap = ref.getBestCmap() or {}
    except Exception:
        return {}
    name2cp = {gn: cp for cp, gn in sorted(cmap.items())}
    out = {}
    for gn, cp in name2cp.items():
        sig = glyph_outline_sig(glyf, gn)
        if sig is not None:
            out.setdefault(sig, cp)
    return out


@lru_cache(maxsize=None)
def reference_codepoint_by_gid(family):
    """(glyph order, {glyph name: codepoint}) for a reference, from its cmap.

    Lets a subset's glyph ID be read back as a character without any outline
    comparison -- the way to reach a reference that is a DIFFERENT VERSION of
    the embedded font, where the designs have moved but the order has not.
    """
    try:
        ref = TTFont(str(reference_path(family)))
        order = tuple(ref.getGlyphOrder())
        cmap = ref.getBestCmap() or {}
    except Exception:
        return (), {}
    by_name = {}
    for cp, gn in sorted(cmap.items()):
        by_name.setdefault(gn, cp)
    return order, by_name


@lru_cache(maxsize=None)
def family_has_gsub(family):
    """Does this family's reference carry GSUB lookups?

    A legacy ANSI reference has none -- it needs no conjunct decomposition,
    every form is its own glyph addressed by byte. Type0Decoder raises without
    GSUB, so such a family must never be chosen for the type0 route.
    """
    try:
        ref = TTFont(str(reference_path(family)))
        return "GSUB" in ref and bool(ref["GSUB"].table.LookupList)
    except Exception:
        return False


def family_by_outline(tt):
    """(family, coverage) for the registered family this subset SHAPES like.

    Shape-only references (a legacy ANSI font with no GSUB, registered purely so
    a Bijoy subset's broken /ToUnicode can be repaired by outline) are skipped:
    both this and `family_by_program` answer "which family can we REBUILD as",
    and the type0 rebuild raises without GSUB. `_repair_bijoy_tounicode` reaches
    those references directly, through `reference_shape_codepoints`.

    Outlines are evidence; the BaseFont name is only a label, and producers get
    it wrong -- 133707d2 embeds a subset named "SolaimanLipi" that matches that
    reference on 0 outlines and AdorshoLipi on 93%, decoding correctly as
    AdorshoLipi. Unlike `family_by_program`, which compares glyph ORDER and so
    fails on any renumbered subset, this compares shapes.
    """
    from .decoders.type0 import glyph_outline_sig   # local: import cycle
    try:
        glyf = tt["glyf"]
        order = tt.getGlyphOrder()
    except Exception:
        return None, 0.0
    sigs = frozenset(s for s in (glyph_outline_sig(glyf, gn) for gn in order)
                     if s is not None)
    best, best_cov = None, 0.0
    for family in REFERENCES:
        if not family_has_gsub(family):
            continue
        cov = _outline_coverage(sigs, family)
        if cov > best_cov:
            best, best_cov = family, cov
    return best, best_cov


def family_by_program(tt):
    """Identify a repairable Bangla family from an EMBEDDED font program by
    glyph-order alignment to a bundled reference — the fallback when the BaseFont
    NAME is anonymized (e.g. "CIDFont+F1") so font_kind() returns "latin".

    Alignment is scored over max(len) so only embeds preserving the full
    reference glyph order match; a renumbered subset scores low and is left to
    resolve by name. Returns a family key (REFERENCES key) or None.
    """
    if tt is None:
        return None
    try:
        go = tt.getGlyphOrder()
    except Exception:
        return None
    if len(go) < 2:
        return None
    best_family, best_frac = None, 0.0
    for family in REFERENCES:
        if not family_has_gsub(family):
            continue
        rgo = _reference_glyph_order(family)
        if not rgo:
            continue
        n = min(len(go), len(rgo))
        aligned = sum(1 for i in range(n) if go[i] == rgo[i])
        frac = aligned / max(len(go), len(rgo))
        if frac > best_frac:
            best_family, best_frac = family, frac
    return best_family if best_frac >= _FINGERPRINT_MIN else None
