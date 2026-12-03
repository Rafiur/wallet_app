"""DOCX renderer — structured (logical) fidelity.

Word is a flow format with no page-coordinate model, so this reproduces the
document's *structure*, not pixel positions: real Word tables, heading levels,
and paragraphs in reading order, with per-run bold/italic and font size carried
over. Body font defaults to "Nirmala UI" (Windows-shipped, Bangla-capable) so
text renders without embedding.
"""
from __future__ import annotations

import io

from . import clean_control as _clean


def _require_docx():
    try:
        import docx  # noqa: F401
    except ImportError as exc:                  # pragma: no cover - env-dependent
        raise RuntimeError(
            "DOCX export needs python-docx: pip install python-docx"
        ) from exc
    return docx


def _add_runs(paragraph, spans, Pt):
    for s in spans:
        run = paragraph.add_run(_clean(s.text) + " ")
        run.bold = s.bold
        run.italic = s.italic
        if s.size:
            run.font.size = Pt(s.size)
        run.font.name = "Nirmala UI"


def to_docx(document) -> bytes:
    docx = _require_docx()
    from docx import Document as Docx
    from docx.shared import Pt

    d = Docx()
    normal = d.styles["Normal"].font
    normal.name = "Nirmala UI"
    normal.size = Pt(11)

    for pi, page in enumerate(document.pages):
        if pi:
            d.add_page_break()
        for blk in page.blocks:
            if blk.kind == "table":
                if not blk.rows:
                    continue
                cols = max(len(r) for r in blk.rows)
                table = d.add_table(rows=0, cols=cols)
                try:
                    table.style = "Table Grid"
                except KeyError:                # style absent in a bare template
                    pass
                for row in blk.rows:
                    cells = table.add_row().cells
                    for c, val in enumerate(row):
                        cells[c].text = _clean(val)
            elif blk.kind == "heading":
                d.add_heading(_clean(blk.text), level=max(1, min(blk.level, 4)))
            else:
                if blk.text:
                    _add_runs(d.add_paragraph(), blk.spans, Pt)

    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()
