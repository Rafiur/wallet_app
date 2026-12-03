"""Unified Bangla PDF -> Unicode decoder (no OCR).

Auto-detects which of three encodings a PDF uses and routes accordingly:
  A. Type0 Unicode with a broken /ToUnicode  (Kalpurush, Nikosh)
  B. Legacy ANSI "Bijoy"                      (SutonnyMJ, ...)
  C. Already-correct Unicode                  -> passthrough

Runs on a permissive (pikepdf + pdfplumber + fontTools) stack — no PyMuPDF.

Public API:
    from bangla_decoder import decode_pdf, classify
    decode_pdf("file.pdf")          # writes file.txt, returns its path
    classify("file.pdf")            # -> (route, family), by path
"""
from .exceptions import DecodeError
from .permissive import classify
from .pipeline import decode_pdf

__version__ = "1.0.0"
__all__ = ["decode_pdf", "classify", "DecodeError", "__version__"]
