"""Service layer over the vendored `bangla_decoder` package.

The decoder itself is an unmodified copy (see README.md). Everything here only
COMPOSES its public entry points — nothing reaches into its internals and no
decode behaviour is re-implemented, so the three decode paths (Type0 rebuild /
Bijoy ASCII conversion / passthrough) behave exactly as they do upstream:

    classify                   -> the route, without decoding
    extract_document_stream    -> meta + per-page text and positioned spans
    build_document_permissive  -> the structured Document (tables, headings)

Each function writes the upload to a per-job dir and delegates. Undecodable
routes (scanned / empty / unknown-encoding) are RETURNED, not raised, so the
caller can offer OCR or tell the user plainly — same contract as upstream.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pdfplumber

from bangla_decoder.permissive import (
    build_document_permissive,
    classify,
    extract_document_stream,
)

log = logging.getLogger(__name__)


def write_job(pdf_bytes: bytes, job_dir: Path) -> Path:
    """Persist the upload into its job dir and return the path."""
    job_dir.mkdir(parents=True, exist_ok=True)
    src = job_dir / "input.pdf"
    src.write_bytes(pdf_bytes)
    return src


def purge_job(job_dir: Path) -> None:
    """Remove a job dir. Best-effort: a failure here must not fail a response."""
    try:
        shutil.rmtree(job_dir, ignore_errors=True)
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("failed to purge job dir %s: %s", job_dir, exc)


def classify_only(pdf_bytes: bytes, job_dir: Path) -> dict:
    """Route triage without decoding: cheap enough to run on upload.

    Returns {"route", "family", "page_count"} where route is one of
    type0 / bijoy / unicode / scanned / empty / unknown-encoding.
    """
    src = write_job(pdf_bytes, job_dir)
    route, family = classify(src)
    with pdfplumber.open(src) as pp:
        page_count = len(pp.pages)
    return {"route": route, "family": family, "page_count": page_count}


def decode_and_spans_stream(pdf_bytes: bytes, job_dir: Path):
    """Classify + (if possible) decode an in-memory PDF, one page at a time.

    Returns `(meta, pages)`: `meta` is available immediately (route / family /
    decodable / needs_ocr / fixed_pdf_written); `pages` is a generator yielding
    `{"page","width","height","text","spans","images"}` per page. On the Type0
    route the corrected `input.fixed.pdf` (/ToUnicode-injected) is written into
    `job_dir` — a searchable, copyable version of the original document.
    """
    src = write_job(pdf_bytes, job_dir)
    fixed = job_dir / "input.fixed.pdf"
    return extract_document_stream(src, fixed_pdf=fixed)


def _block_dict(block) -> dict:
    """One structured block as JSON. A table carries `rows`; anything else
    carries `text` plus the per-span geometry the reviewer needs to highlight
    the source of a parsed figure on the rendered page."""
    out = {
        "kind": block.kind,
        "x": block.x, "y": block.y, "w": block.w, "h": block.h,
    }
    if block.kind == "table":
        out["rows"] = block.rows
    else:
        out["level"] = block.level
        out["text"] = block.text
        out["spans"] = [
            {"text": s.text, "x": s.x, "y": s.y, "w": s.w, "h": s.h,
             "size": s.size, "bold": s.bold, "font": s.font}
            for s in block.spans
        ]
    return out


def structured_document(pdf_bytes: bytes, job_dir: Path) -> dict:
    """Decode + structure the PDF into pages of blocks (tables / headings /
    paragraphs), in reading order.

    This is the shape a statement parser wants: a bank statement is a table, and
    `build_document_permissive` already finds it, fills its cells in reading
    order and leaves the surrounding prose as separate blocks.
    """
    src = write_job(pdf_bytes, job_dir)
    doc = build_document_permissive(src)
    return {
        "title": doc.title,
        "route": doc.route,
        "family": doc.family,
        "decodable": doc.decodable,
        "page_count": len(doc.pages),
        "pages": [
            {
                "page": i + 1,
                "width": page.width,
                "height": page.height,
                "blocks": [_block_dict(b) for b in page.blocks],
            }
            for i, page in enumerate(doc.pages)
        ],
    }


def ocr_document(pdf_bytes: bytes, langs: str, dpi: int) -> dict:
    """Rasterize each page and run Tesseract — the fallback for a `scanned`
    route, where there is no text layer for the decoder to repair.

    Raises RuntimeError when the OCR stack is unavailable, so the caller can
    turn it into a 503 rather than a crash. Per-page failures are isolated.
    """
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise RuntimeError("pypdfium2 not installed; OCR unavailable") from exc
    try:
        import pytesseract
    except ImportError as exc:
        raise RuntimeError("pytesseract not installed; OCR unavailable") from exc

    try:
        version = pytesseract.get_tesseract_version()
    except Exception as exc:
        raise RuntimeError("Tesseract binary not found; OCR unavailable") from exc

    scale = dpi / 72
    doc = pdfium.PdfDocument(pdf_bytes)
    pages: list[dict] = []
    try:
        for i in range(len(doc)):
            try:
                img = doc[i].render(scale=scale).to_pil().convert("RGB")
                text = pytesseract.image_to_string(img, lang=langs)
            except Exception as exc:  # isolate per-page faults; keep going
                log.warning("OCR failed on page %d: %s", i + 1, exc)
                text = ""
            pages.append({"page": i + 1, "text": text.strip()})
    finally:
        doc.close()

    return {
        "page_count": len(pages),
        "pages": pages,
        "full_text": "\n\n".join(p["text"] for p in pages),
        "engine": "tesseract " + str(version),
    }