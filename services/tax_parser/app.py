"""FastAPI entrypoint for the wallet app's Bangla PDF decoding sidecar.

Dev:  uvicorn app:app --reload --port 8100      (run from services/tax_parser)

Deliberately thin and stateless. It owns no users, no database and no business
logic: the Go backend authenticates the caller, decides what a decoded row
means, and stores it. This service turns a broken Bangla PDF into clean Unicode
text, positioned spans and table grids, and nothing else.

Endpoints
  GET  /health                      liveness + which decode references are loadable
  POST /classify                    route triage only (cheap; no decode)
  POST /parse                       NDJSON stream: meta -> page* -> done
  POST /structure                   decoded document as pages of blocks (tables!)
  POST /ocr                         Tesseract fallback for a `scanned` route
  GET  /jobs/{job_id}/fixed.pdf     the corrected /ToUnicode PDF (Type0 route)
"""
from __future__ import annotations

import json
import logging
import uuid

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse

from config import settings
from decoder_service import (
    classify_only,
    decode_and_spans_stream,
    ocr_document,
    purge_job,
    structured_document,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

# pdfminer (reached through pdfplumber) logs a WARNING per font per page for any
# PDF whose /FontDescriptor omits /FontBBox — which is the norm among the broken
# legacy-encoded files this service exists to fix. It falls back to
# Ascent/Descent and extracts text correctly, so the warning is pure noise.
logging.getLogger("pdfminer").setLevel(logging.ERROR)

log = logging.getLogger(__name__)

app = FastAPI(title="Wallet Tax Parser", version="0.1.0")


async def auth_dep(x_api_key: str | None = Header(default=None)) -> None:
    """Shared-secret gate between the Go backend and this sidecar.

    Disabled when TAX_PARSER_API_KEY is empty (dev). This service should never
    be publicly routable: it accepts arbitrary PDFs from whoever can reach it.
    """
    if not settings.API_KEY:
        return
    if x_api_key != settings.API_KEY:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or missing X-API-Key"
        )


async def _read_upload(file: UploadFile) -> bytes:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty file")
    if len(data) > settings.MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"file exceeds {settings.MAX_UPLOAD_BYTES} bytes",
        )
    return data


def _job_dir(job_id: str):
    return settings.WORK_DIR / job_id


def _safe_job_dir(job_id: str):
    """Job dir for a caller-supplied id, rejecting anything non-hex so a path
    cannot traverse out of WORK_DIR."""
    try:
        int(job_id, 16)
    except ValueError:
        raise HTTPException(status_code=404, detail="not found")
    return _job_dir(job_id)


@app.get("/health")
async def health() -> dict:
    """Liveness, plus a count of reference fonts that actually load.

    A deployment that lost the bundled TTFs still starts and still decodes the
    Bijoy and passthrough routes, but silently loses every Type0 rebuild — so
    surface the number rather than discovering it through bad output.
    """
    from bangla_decoder.config import REFERENCES, reference_path

    available = []
    missing = []
    for family in REFERENCES:
        try:
            reference_path(family)
            available.append(family)
        except FileNotFoundError:
            missing.append(family)
    return {
        "status": "ok",
        "service": "tax-parser",
        "reference_fonts_available": len(available),
        "reference_fonts_missing": sorted(missing),
    }


@app.post("/classify", dependencies=[Depends(auth_dep)])
async def classify_endpoint(file: UploadFile = File(...)) -> dict:
    """Route triage without decoding.

    `route` drives the whole import UX:
      type0 / bijoy / unicode  -> decodable, go ahead
      scanned                  -> no text layer; offer /ocr
      empty                    -> nothing to read
      unknown-encoding         -> a legacy font we hold no reference for; say so
                                  rather than importing garbage
    """
    data = await _read_upload(file)
    job_id = uuid.uuid4().hex
    job = _job_dir(job_id)
    try:
        result = classify_only(data, job)
    finally:
        purge_job(job)
    if result["page_count"] > settings.MAX_PAGES:
        raise HTTPException(
            status_code=413,
            detail=f"{result['page_count']} pages exceeds the {settings.MAX_PAGES}-page limit",
        )
    return {"job_id": job_id, **result}


@app.post("/parse", dependencies=[Depends(auth_dep)])
async def parse(file: UploadFile = File(...)) -> StreamingResponse:
    """Classify + decode, streaming NDJSON — one JSON object per line.

    A `meta` line first (available before any page is processed), then one
    `page` line per page, then `done`. A 40-page bank statement shows real
    progress instead of a silent minute.
    """
    data = await _read_upload(file)
    job_id = uuid.uuid4().hex
    job = _job_dir(job_id)
    meta, pages = decode_and_spans_stream(data, job)

    fixed_pdf_url = (
        f"/jobs/{job_id}/fixed.pdf" if meta["fixed_pdf_written"] else None
    )

    def body():
        try:
            yield json.dumps({
                "type": "meta",
                "job_id": job_id,
                "route": meta["route"],
                "family": meta["family"],
                "decodable": meta["decodable"],
                "needs_ocr": meta["needs_ocr"],
                "fixed_pdf_url": fixed_pdf_url,
            }, ensure_ascii=False) + "\n"
            for page in pages:
                yield json.dumps({"type": "page", **page}, ensure_ascii=False) + "\n"
            yield json.dumps({"type": "done"}, ensure_ascii=False) + "\n"
        finally:
            # Keep the job only while `fixed.pdf` is still worth fetching.
            if settings.PURGE_JOBS or not meta["fixed_pdf_written"]:
                purge_job(job)

    return StreamingResponse(body(), media_type="application/x-ndjson")


@app.post("/structure", dependencies=[Depends(auth_dep)])
async def structure(file: UploadFile = File(...)) -> dict:
    """The decoded document as pages of blocks — headings, paragraphs, TABLES.

    This is the endpoint a statement importer wants: table cells arrive already
    filled in reading order, so the caller parses rows rather than guessing
    column boundaries out of flat text.
    """
    data = await _read_upload(file)
    job_id = uuid.uuid4().hex
    job = _job_dir(job_id)
    try:
        doc = structured_document(data, job)
    finally:
        purge_job(job)
    return {"job_id": job_id, **doc}


@app.post("/ocr", dependencies=[Depends(auth_dep)])
async def ocr(
    file: UploadFile = File(...),
    langs: str | None = Form(default=None),
) -> dict:
    """Tesseract fallback for image-only PDFs (the `scanned` route).

    Separate from /parse on purpose: OCR is slow, lossy, and a different quality
    of evidence. The caller opts into it after triage says there is no text
    layer to repair.
    """
    data = await _read_upload(file)
    try:
        return ocr_document(data, langs or settings.OCR_LANGS, settings.OCR_DPI)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.get("/jobs/{job_id}/fixed.pdf", dependencies=[Depends(auth_dep)])
async def fixed_pdf(job_id: str) -> FileResponse:
    """The corrected /ToUnicode PDF for a job — Type0 route only.

    Same document, now with a text layer that copies and searches as real
    Bangla. Worth storing as the audit artifact behind an imported figure.
    """
    path = _safe_job_dir(job_id) / "input.fixed.pdf"
    if not path.exists():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(str(path), media_type="application/pdf", filename="corrected.pdf")