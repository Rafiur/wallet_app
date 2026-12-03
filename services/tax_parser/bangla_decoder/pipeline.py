"""Top-level orchestration: detect a PDF's encoding and route it to a decoder.

Runs on the permissive (pikepdf + pdfplumber + fontTools) stack — see
`bangla_decoder.permissive` and MIGRATION.md. `decode_pdf` is a thin alias over
`decode_permissive` that also writes `<stem>.fixed.pdf` (the corrected
/ToUnicode PDF) for the Type0 route, preserving the historical CLI artifact.
"""
import logging
from pathlib import Path

from .permissive import decode_permissive

log = logging.getLogger(__name__)


def decode_pdf(path, out_txt=None):
    """Decode a single PDF to NFC Unicode text.

    Writes `<stem>.txt` next to the input (or `out_txt` if given), plus
    `<stem>.fixed.pdf` for the Type0 route. Returns the output text path.

    Raises DecodeError for inputs this no-OCR pipeline cannot decode: a scanned
    (image-only) PDF, an empty PDF, or text in an unrecognised legacy encoding.
    """
    path = Path(path)
    fixed_pdf = path.parent / f"{path.stem}.fixed.pdf"
    return decode_permissive(path, out_txt=out_txt, fixed_pdf=fixed_pdf)
