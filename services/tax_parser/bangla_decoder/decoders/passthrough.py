"""Path C: text is already Unicode -> plain extract + NFC.

Some "already-Unicode" PDFs nonetheless store their text in VISUAL order
(pre-base vowels before their consonant) instead of logical order — extracting
them verbatim yields garble like `বাংলােদশ` for `বাংলাদেশ`. We detect that case
(`looks_visual_order`) and apply the visual->logical reorder; genuinely-logical
text is left untouched, because reordering correct text would corrupt it.
"""
import logging
import unicodedata

from ..reorder import looks_visual_order, reorder

log = logging.getLogger(__name__)


def decode_passthrough(doc):
    """Extract text and return it NFC-normalized, reordering iff it is visual."""
    pages = [doc[pno].get_text("text") for pno in range(doc.page_count)]
    if looks_visual_order("\n".join(pages)):
        log.info("  Unicode text is in visual order -> reorder + NFC")
        pages = [reorder(p) for p in pages]
    else:
        log.info("  text already Unicode -> plain extract + NFC")
    return "\n".join(unicodedata.normalize("NFC", p) for p in pages)
