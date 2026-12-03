"""Project configuration: font registry, the reph sentinel, and font lookup."""
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent

# Unicode Bangla families repairable via the Type0 path -> reference TTF filename.
# The reference font must be the full font (with GSUB) whose glyph IDs align with
# the embedded subset (same version / glyph count).
REFERENCES = {
    "kalpurush": "Kalpurush.ttf",
    "nikosh": "Nikosh.ttf",
    # Nikosh2 is a distinct 967-glyph design (descriptively-named glyphs,
    # FLnnn ligatures) — NOT the 1278-glyph Nikosh. Its name embeds "nikosh"
    # as a substring, so font_kind() must prefer the longest match to keep the
    # two apart (forcing the Nikosh reference onto Nikosh2 mis-decodes every
    # conjunct/pre-base vowel because the glyph IDs don't align).
    "nikosh2": "nikosh2.ttf",
    # Nirmala UI, PER WEIGHT. An earlier note here excluded Nirmala entirely,
    # reporting the reference as "only ~70% GID-aligned" and the rebuild as
    # producing plausible-but-wrong substitutions (ট->ি). Both observations were
    # real but mis-attributed:
    #   * the ~70% came from comparing the FULL glyph orders, which counts the
    #     empty placeholder glyphs a subset leaves behind. Over glyphs that
    #     actually carry outlines, the embeds (4595- and 4658-glyph) match this
    #     reference on 100% of signatures, at IDENTICAL GIDs.
    #   * the wrong substitutions are what you get matching a BOLD subset
    #     against the REGULAR reference -- that scores ~1% by outline, because
    #     bold outlines simply are not regular outlines. Weight is therefore
    #     part of the family identity, not a cosmetic variant; font_kind()
    #     appends the weight suffix so each one reaches its own reference.
    # Candara is Latin-only here (carries the English text, 0 Bengali glyphs)
    # and is never a Bengali reference.
    "nirmala": "Nirmala.ttf",
    "nirmala-bold": "NirmalaB.ttf",
    "nirmala-semilight": "NirmalaS.ttf",
    "solaimanlipi": "SolaimanLipi_20-04-07.ttf",
    # BenSen. Its subsets ship a /ToUnicode that maps part of the Bengali
    # to ASCII letters, so নম্বর extracted as "নmর" and অপ্রাপ্তবয়স্ক as
    # "apাpবয়s" — Latin hiding inside Bengali, which no counter flags
    # because Latin belongs in these bilingual documents. The bundled
    # reference carries a Bengali cmap and GSUB, so the type0 rebuild
    # recovers it.
    "bensen": "BenSen.ttf",
    # AdorshoLipi. 133707d2 embeds a subset the producer NAMED
    # "SolaimanLipi" that matches SolaimanLipi on 0 outlines and this on
    # 93%, decoding correctly here. font_kind() cannot see that -- the
    # name is a label, so family resolution verifies it by shape.
    "adorsholipi": "AdorshoLipi_20-07-2007.ttf",
    # SutonnyOMJ v0.22, 912 glyphs. The key deliberately does NOT appear
    # in any font NAME, so font_kind() can never select it: this
    # reference is reachable only through family_by_outline(). Another
    # PDF embeds a 1267-glyph font also calling itself "SutonnyOMJ
    # v0.22" that matches this one on 1.6% of outlines and decodes
    # correctly as nikosh — so the name is worthless here and only the
    # shapes may decide.
    "sutonnyomj-v022-shape": "Sutonny OMJ.ttf",
    # SutonnyMJ, Fontographer 8/3/99, 222 glyphs — a legacy ANSI font, so
    # it has no GSUB and can never drive the type0 route. It exists only
    # so a Bijoy subset's broken /ToUnicode can be repaired by outline
    # (see permissive._repair_bijoy_tounicode). Shape-only key, like the
    # SutonnyOMJ one: the bundled 2005 build shares the NAME and matches
    # this on 2.8% of outlines.
    "sutonnymj-1999-shape": "sutom.ttf",
    # Baloo Da 2 v1.640, 1227 glyphs. Open_Model_Test_07_July_2023 embeds an
    # earlier release with 1247, whose designs were revised in between: it
    # matches this on 0% of outlines, so neither outline matching nor the GID
    # rebuild can use it. Its glyph ORDER survived the revision though, shifted
    # by a constant 12, which is what `_fill_unmapped_by_glyph_order` reads the
    # six conjuncts off -- the ones that font's producer gave up on and wrote
    # <FFFD> for. Key deliberately unlike the font NAME (compare the two
    # shape-only keys above): matching "balooda2" inside "BalooDa2-Regular"
    # would send every such subset into a rebuild from the wrong version.
    "balooda2-v164-order": "BalooDa2-Regular.ttf",
}

# Legacy ANSI/"Bijoy" font-name fragments (ASCII bytes map to Bangla glyphs).
BIJOY_NAMES = ("sutonny", "boishakhi", "proshna", "modhumati", "aborodhi",
               "lekhoni", "sulekha")

# Private-use sentinel for reph র্ — emitted during decomposition and expanded
# to (RA, HASANT) at its logical position by the reorderer.
REPH = 0xE000

# Directories searched, in order, for a reference TTF. The packaged fonts come
# first; project-/cwd-level copies let a caller override without reinstalling.
_FONT_DIRS = (
    PACKAGE_DIR / "fonts",
    PROJECT_ROOT / "fonts",
    PROJECT_ROOT,
    Path.cwd() / "fonts",
    Path.cwd(),
)


def reference_path(family):
    """Return the path to the reference TTF for `family`, searching font dirs.

    The filename match is case-insensitive: a font shipped as e.g.
    ``kalpurush.ttf`` still resolves for ``REFERENCES["kalpurush"] ==
    "Kalpurush.ttf"`` on case-sensitive filesystems (Linux/Docker), not only on
    case-insensitive ones (Windows/macOS). An exact-case file is preferred when
    present. Raises FileNotFoundError if no copy is found in any known location.
    """
    filename = REFERENCES[family]
    target = filename.lower()
    for directory in _FONT_DIRS:
        exact = directory / filename
        if exact.is_file():                      # fast path: exact-case match
            return exact
        if directory.is_dir():                   # fall back to case-insensitive
            for candidate in directory.iterdir():
                if candidate.name.lower() == target and candidate.is_file():
                    return candidate
    searched = ", ".join(str(d) for d in _FONT_DIRS)
    raise FileNotFoundError(
        f"reference font {filename!r} for family {family!r} not found "
        f"(searched: {searched}). It is required to rebuild conjuncts.")
