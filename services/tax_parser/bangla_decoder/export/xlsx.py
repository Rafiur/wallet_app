"""XLSX renderer — grid fidelity for tabular PDFs.

Each detected table becomes its own worksheet (the natural high-fidelity target
for spreadsheet-like sources such as BBS geocode tables); headings and
paragraphs are collected into a leading "Text" sheet as (page, kind, text) rows
so nothing is lost. Needs openpyxl.
"""
from __future__ import annotations

import io
import re

from . import clean_control


def _require_openpyxl():
    try:
        import openpyxl  # noqa: F401
    except ImportError as exc:                  # pragma: no cover - env-dependent
        raise RuntimeError(
            "XLSX export needs openpyxl: pip install openpyxl"
        ) from exc
    return openpyxl


_BAD_SHEET = re.compile(r"[:\\/?*\[\]]")


def _sheet_name(base: str, used: set[str]) -> str:
    name = _BAD_SHEET.sub(" ", base)[:31].strip() or "Sheet"
    candidate, n = name, 1
    while candidate.lower() in used:
        suffix = f" ({n})"
        candidate = name[:31 - len(suffix)] + suffix
        n += 1
    used.add(candidate.lower())
    return candidate


def to_xlsx(document) -> bytes:
    openpyxl = _require_openpyxl()
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    wb.remove(wb.active)                        # drop the default empty sheet
    used: set[str] = set()
    bold = Font(bold=True)

    # Leading text sheet (only if there is any non-table content).
    text_rows = []
    for pi, page in enumerate(document.pages, 1):
        for blk in page.blocks:
            if blk.kind in ("heading", "paragraph") and blk.text:
                text_rows.append((pi, blk.kind, clean_control(blk.text)))
    if text_rows:
        ws = wb.create_sheet(_sheet_name("Text", used))
        ws.append(["page", "type", "text"])
        for cell in ws[1]:
            cell.font = bold
        for row in text_rows:
            ws.append(list(row))

    # One sheet per table.
    tno = 0
    for pi, page in enumerate(document.pages, 1):
        for blk in page.blocks:
            if blk.kind != "table" or not blk.rows:
                continue
            tno += 1
            ws = wb.create_sheet(_sheet_name(f"Table {tno} (p{pi})", used))
            for row in blk.rows:
                ws.append([clean_control(c).replace("\n", " ").strip() for c in row])
            if ws.max_row:                      # bold the header row
                for cell in ws[1]:
                    cell.font = bold

    if not wb.sheetnames:                       # nothing extracted -> valid empty book
        wb.create_sheet(_sheet_name("Empty", used))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
