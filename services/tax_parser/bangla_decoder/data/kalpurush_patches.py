"""Hand-verified glyph patches for AVRO Kalpurush v0.258.

These are keyed by the subset's GID-derived glyph names and are valid ONLY for
that exact font version (the glyph IDs are version-specific). Other families are
handled generically by the feature-driven decomposition in decoders.type0.
"""
from ..config import REPH

# Glyphs the font references by name only (not in its cmap).
KALPURUSH_SPECIAL = {
    "glyph00073": [0x099E],  # NYA  ঞ
    "glyph00096": [0x09BC],  # NUKTA ়
    "glyph00128": [0x09B0],  # RA variant
    "glyph00129": [0x09AC],  # BA variant
    "glyph00109": [0x09CD],  # HASANT ্  (very common; was being dropped)
    "glyph00068": [0x0999],  # NGA ঙ
    "glyph00072": [0x099D],  # JHA ঝ
    "glyph00077": [0x09A2],  # DDHA ঢ
    "glyph00539": [0x09C1],  # u-kaar ু  (bn_ukaar_side)
    "glyph00540": [0x09C2],  # uu-kaar ূ (bn_uukaar_side)
}

# Pre-built "form" glyphs the font defines in both orders across lookups; pinned
# here to logical (Unicode) order.
KALPURUSH_OVERRIDE = {
    "glyph00435": [REPH],            # reph র্ -> sentinel (reordered in post)
    "glyph00436": [0x09CD, 0x09B0],  # ra-phala ্র (hasant + ra)
    "glyph00467": [0x09CD, 0x09AC],  # ba-phala ্ব
    "glyph00150": [0x09CD, 0x09AF],  # ya-phala ্য
    "glyph00433": [0x09C7],          # e-kar form
    "glyph00434": [0x09C8],          # ai-kar form
}
