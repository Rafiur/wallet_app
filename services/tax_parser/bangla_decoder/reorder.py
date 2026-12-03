"""Bengali visual->logical reordering, cluster based.

PDF text extraction yields glyphs in visual order: pre-base vowels render to the
left of their consonant and reph renders above it, but Unicode wants them in
logical order. This rebuilds clusters into logical order. The REPH sentinel
branch only fires for fonts that emit it (see config.REPH).
"""
from .config import REPH

HASANT, NUKTA = 0x09CD, 0x09BC
PREV = {0x09BF, 0x09C7, 0x09C8}                       # pre-base vowels (render left)
POSTV = {0x09BE, 0x09C0, 0x09C1, 0x09C2, 0x09C3, 0x09C4, 0x09D7, 0x09CB, 0x09CC}
SIGNS = {0x0981, 0x0982, 0x0983}                      # candrabindu / anusvara / visarga
CONS = set(range(0x0995, 0x09B9 + 1)) | {0x09DC, 0x09DD, 0x09DF, 0x09CE}


_BENGALI = range(0x0980, 0x0A00)


def looks_visual_order(text, *, min_prebase=12, ratio=0.15):
    """Heuristic: is this Unicode Bengali text in VISUAL order (pre-base vowels
    stored before their consonant), so it needs reorder()?

    A pre-base vowel (ি/ে/ৈ) can NEVER begin a word in correct logical Unicode —
    it always follows the consonant it attaches to. So a pre-base vowel that
    starts the text or follows a non-Bengali character (space, punctuation,
    Latin, digit) is a definitive visual-order signal. We gate on both an
    absolute count and a fraction of all pre-base vowels, so a few stray marks in
    a corrupted-but-logical document don't trip a reorder — applying reorder() to
    already-logical text CORRUPTS it (e.g. কেন -> কনে), so this must err toward
    "no". Returns False for the empty/no-Bengali case.
    """
    cp = [ord(c) for c in text]
    prebase = boundary = 0
    for i, c in enumerate(cp):
        if c in PREV:
            prebase += 1
            prev = cp[i - 1] if i else None
            if prev is None or prev not in _BENGALI:
                boundary += 1
    return prebase >= min_prebase and boundary / prebase >= ratio


def reorder(text):
    """Reorder Bengali text from visual to logical order, cluster by cluster."""
    cp = [ord(c) for c in text]
    n = len(cp)
    out = []
    i = 0
    while i < n:
        reph = False
        prev = []
        # leading (visual): pre-base vowels and reph, in any order, before the base
        while i < n and (cp[i] in PREV or cp[i] == REPH):
            if cp[i] == REPH:
                reph = True
            else:
                prev.append(cp[i])
            i += 1
        if i >= n or cp[i] not in CONS:               # no base consonant -> passthrough
            if reph:
                out += [0x09B0, HASANT]
            out += prev
            if i < n:
                out.append(cp[i])
                i += 1
            continue
        base = [cp[i]]
        i += 1
        while i + 1 < n and cp[i] == HASANT and cp[i + 1] in CONS:   # conjunct tail
            base += [cp[i], cp[i + 1]]
            i += 2
        if i < n and cp[i] == HASANT and not (i + 1 < n and cp[i + 1] in CONS):
            base.append(cp[i])                        # explicit trailing হসন্ত
            i += 1
        if i < n and cp[i] == NUKTA:
            base.append(cp[i])
            i += 1
        post = []
        while i < n and (cp[i] in POSTV or cp[i] in SIGNS or cp[i] == REPH):
            if cp[i] == REPH:
                reph = True
            else:
                post.append(cp[i])
            i += 1
        if reph:
            out += [0x09B0, HASANT]
        out += base + prev + post
    return "".join(chr(c) for c in out)
