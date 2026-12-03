"""Service configuration. Environment-driven, no database.

This sidecar is stateless: it holds nothing but the per-job scratch directory,
and the Go backend owns auth, users and persistence.
"""
from __future__ import annotations

import os
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parent


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() in ("1", "true", "yes", "on")


class Settings:
    # Shared secret between the Go backend and this sidecar. Empty => gate
    # disabled, which is the dev default; set it in every deployed environment.
    API_KEY: str = os.getenv("TAX_PARSER_API_KEY", "")

    # Per-job scratch dir: the uploaded PDF plus the corrected `input.fixed.pdf`
    # the Type0 route writes. Point it at a tmpfs mount in production — these
    # are tax documents and they have no business surviving the request.
    WORK_DIR: Path = Path(os.getenv("TAX_PARSER_WORK_DIR", str(SERVICE_ROOT / "_work")))

    # Delete a job's directory as soon as its response is fully written. Turn
    # OFF only to keep `fixed.pdf` retrievable via GET /jobs/{id}/fixed.pdf.
    PURGE_JOBS: bool = _flag("TAX_PARSER_PURGE_JOBS", True)

    # Tesseract languages for the scanned-PDF fallback (`ben+eng` matches the
    # bilingual documents this service exists for).
    OCR_LANGS: str = os.getenv("TAX_PARSER_OCR_LANGS", "ben+eng")

    # 300 dpi render for OCR; PDF user space is 72 dpi.
    OCR_DPI: int = int(os.getenv("TAX_PARSER_OCR_DPI", "300"))

    MAX_UPLOAD_BYTES: int = int(os.getenv("TAX_PARSER_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))
    MAX_PAGES: int = int(os.getenv("TAX_PARSER_MAX_PAGES", "200"))


settings = Settings()
settings.WORK_DIR.mkdir(parents=True, exist_ok=True)