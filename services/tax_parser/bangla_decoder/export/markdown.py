"""Markdown + plain-text renderers (pure stdlib).

Markdown is a flow format with no coordinate system, so this is *logical*
fidelity: headings as '#', tables as GitHub pipe tables, everything else as
paragraphs, in reading order. `to_text` is the same walk without the markup —
it is what the CLI writes for `--format txt` when a structured walk is wanted
(the default `txt` path still comes from `decode_pdf`).
"""
from __future__ import annotations

from . import clean_control


def _escape_cell(s: str) -> str:
    return clean_control(s).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").strip()


def _pipe_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm = [[_escape_cell(c) for c in r] + [""] * (width - len(r)) for r in rows]
    head, body = norm[0], norm[1:]
    lines = ["| " + " | ".join(head) + " |",
             "| " + " | ".join(["---"] * width) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def to_markdown(document) -> bytes:
    out: list[str] = []
    for page in document.pages:
        for blk in page.blocks:
            if blk.kind == "table":
                out.append(_pipe_table(blk.rows))
            elif blk.kind == "heading":
                out.append("#" * max(1, min(blk.level, 6)) + " " + clean_control(blk.text))
            else:
                if blk.text:
                    out.append(clean_control(blk.text))
    return ("\n\n".join(out) + "\n").encode("utf-8")


def to_text(document) -> bytes:
    out: list[str] = []
    for page in document.pages:
        for blk in page.blocks:
            if blk.kind == "table":
                for row in blk.rows:
                    out.append("\t".join(clean_control(c).replace("\n", " ").strip() for c in row))
            elif blk.text:
                out.append(clean_control(blk.text))
    return ("\n".join(out) + "\n").encode("utf-8")
