"""Render a structured `Document` (see `bangla_decoder.structure`) to a file.

Formats:
  html  — full visual replica: absolutely-positioned runs + positioned tables.
  xlsx  — one worksheet per table (grid fidelity) + a text sheet. (needs openpyxl)
  docx  — real Word tables + heading levels + paragraphs in reading order.
  md    — GitHub-flavoured Markdown: '#' headings + pipe tables + paragraphs.

`html` and `md` are pure-stdlib; `docx`/`xlsx` import their third-party writer
lazily so the core package and the text/HTML/MD paths work without them.
"""
from __future__ import annotations

import re

# Control chars XML/openpyxl reject (and that are junk in any output) — all
# < 0x20 except tab/newline/CR, plus DEL. Some PDF text layers contain them.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_control(s):
    """Strip control characters so every renderer emits well-formed output."""
    return _CONTROL.sub("", s or "")


# (ext, mime) per format — also the source of truth for the CLI/web file naming.
FORMATS = {
    "txt":  ("txt",  "text/plain; charset=utf-8"),
    "md":   ("md",   "text/markdown; charset=utf-8"),
    "html": ("html", "text/html; charset=utf-8"),
    "docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
}


def render(document, fmt: str) -> bytes:
    """Render `document` to `fmt` and return the file bytes."""
    fmt = fmt.lower()
    if fmt == "html":
        from .html import to_html
        return to_html(document)
    if fmt == "md":
        from .markdown import to_markdown
        return to_markdown(document)
    if fmt == "docx":
        from .docx import to_docx
        return to_docx(document)
    if fmt == "xlsx":
        from .xlsx import to_xlsx
        return to_xlsx(document)
    if fmt == "txt":
        from .markdown import to_text
        return to_text(document)
    raise ValueError(f"unknown export format {fmt!r}; choose from {sorted(FORMATS)}")
