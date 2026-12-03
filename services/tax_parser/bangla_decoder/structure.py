"""Structured, route-corrected document model (headings / paragraphs / tables).

This module owns the model classes (`Span`/`Block`/`Page`/`Document`) and the
backend-agnostic geometry helpers (`_center_in`, `_cell_text`) consumed by the
`export` renderers. The actual extraction — span reconstruction, table finding,
flow-block clustering — lives in `bangla_decoder.permissive` (pikepdf +
pdfplumber); `build_document` delegates to it. (Historically this held a
PyMuPDF extractor; that path was removed in the AGPL migration — see MIGRATION.md.)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

_HEADING_SIZE_RATIO = 1.18            # span this much above body median => heading
_HEADING_MAX_WORDS = 14               # ...and short enough to be a title, not prose


@dataclass
class Span:
    """One styled text run, geometry in PDF points (top-left origin)."""
    text: str
    x: float
    y: float
    w: float
    h: float
    size: float
    bold: bool
    italic: bool
    font: str
    color: str | None = None      # '#rrggbb' fill color of the glyphs, or None


@dataclass
class Block:
    """A heading/paragraph (use `spans`) or a table (use `rows`)."""
    kind: str                                   # "heading" | "paragraph" | "table"
    x: float
    y: float
    w: float
    h: float
    level: int = 1                              # heading level (1..3)
    spans: list[Span] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)   # table cell text

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.spans).strip()


@dataclass
class Page:
    width: float
    height: float
    blocks: list[Block] = field(default_factory=list)


@dataclass
class Document:
    title: str
    route: str
    family: str | None
    pages: list[Page] = field(default_factory=list)

    @property
    def decodable(self) -> bool:
        return self.route in ("type0", "bijoy", "unicode")


def _center_in(span: Span, bbox) -> bool:
    cx, cy = span.x + span.w / 2, span.y + span.h / 2
    return bbox[0] <= cx <= bbox[2] and bbox[1] <= cy <= bbox[3]


def reading_order(items):
    """Group spans (or blocks) into visual lines, each ordered left-to-right.

    Shared by every consumer that turns positioned items back into text, so
    flat text, table cells and the structured export cannot disagree about what
    order a page reads in. It replaces a global `sorted(key=(round(y, 1), x))`,
    which was wrong in two ways:

    MIXED SCRIPT. A Bangla and a Latin face on the SAME baseline report `y` a
    fraction of a point apart, because their ascents differ. round(y, 1) keeps
    them apart, so the whole Bangla run sorts before the whole Latin run and the
    line reads backwards — `এর প্রধান ব্যবহারক্ষেত্র NextPDF AI-` for
    `NextPDF AI-এর প্রধান ব্যবহারক্ষেত্র`.

    STAIRCASE CHAINING. Testing "same line" against the RUNNING previous item
    lets many small steps accumulate without limit: a seal whose glyphs spiral
    from y=931 to y=958 collapsed into one 27pt "line" and swallowed a real body
    span at y=939. Each item is compared to the y of the line it would join, so
    a line can never grow taller than the tolerance.
    """
    lines = []
    for it in sorted(items, key=lambda s: (s.y, s.x)):
        if lines and it.y - lines[-1][0] <= max(it.h, 1) * 0.6:
            lines[-1][1].append(it)
        else:
            lines.append((it.y, [it]))
    return [sorted(line, key=lambda s: s.x) for _, line in lines]


# A page counts as two-column when a vertical band no span crosses is wide
# enough, sits CENTRED, carries real text either side, and is crossed by most
# lines. Centring is what separates a magazine/exam split from a form: measured
# across 174 corpus pages, exam papers put their gutter 0.1-1.6% from the page
# midline while forms and tables put theirs at 3%+ or far off. The rule fires on
# 32 of those pages, in 11 files -- every one a two-column exam paper, no form
# and no table -- and drops the question numbers that come out of order across
# the nine two-column papers from 61 to 3 (the 3 are cover pages it declines).
_GUTTER_MIN_WIDTH = 15.0     # pt
_GUTTER_MAX_OFFSET = 0.08    # of text width, from the midline
_GUTTER_MIN_SIDE = 0.35      # of the two sides' text, on the smaller side
_GUTTER_MIN_CROSS = 0.50     # of lines must currently cross it


def _column_gutter(items):
    """(x, width) of a centred column gutter in `items`, or None.

    Deliberately conservative: every condition must hold. Reading a FORM down
    its columns would scramble paired fields (`(ক) ক্রেতা-১:` beside
    `(খ) ক্রেতা-২:`), which is far worse than leaving an article interleaved.
    """
    if len(items) < 8:
        return None
    lo = min(s.x for s in items)
    hi = max(s.x + s.w for s in items)
    span = hi - lo
    if span <= 0:
        return None
    occupied = bytearray(int(span) + 2)
    for s in items:
        a = max(0, int(s.x - lo))
        b = min(len(occupied) - 1, int(s.x + s.w - lo))
        for i in range(a, b + 1):
            occupied[i] = 1
    best = best_at = run = start = 0
    for i, taken in enumerate(occupied):
        if not taken:
            if run == 0:
                start = i
            run += 1
        elif run > best:
            best, best_at = run, start
            run = 0
        else:
            run = 0
    if best < _GUTTER_MIN_WIDTH:
        return None
    gx = lo + best_at
    if abs((gx + best / 2) - (lo + span / 2)) / span > _GUTTER_MAX_OFFSET:
        return None
    left = sum(len(s.text) for s in items if s.x + s.w <= gx)
    right = sum(len(s.text) for s in items if s.x >= gx + best)
    total = left + right
    if not total or min(left, right) / total < _GUTTER_MIN_SIDE:
        return None
    lines = reading_order(items)
    crossing = sum(1 for line in lines
                   if any(s.x + s.w <= gx for s in line)
                   and any(s.x >= gx + best for s in line))
    if crossing / max(len(lines), 1) < _GUTTER_MIN_CROSS:
        return None
    return gx, float(best)


def page_reading_order(items):
    """Visual lines for a whole PAGE, reading down each column when there are
    two. Plain `reading_order` groups across the full width, which interleaves
    the columns of a two-column article line by line."""
    gutter = _column_gutter(items)
    if gutter is None:
        return reading_order(items)
    gx, gw = gutter
    middle = gx + gw / 2
    left = [s for s in items if s.x + s.w <= middle]
    right = [s for s in items if s.x + s.w > middle]
    return reading_order(left) + reading_order(right)


def join_line(line) -> str:
    """Join one line's spans, inserting a space only at a real gap.

    Abutting spans are a font switch mid-word (`PDF-` + `এর`, `platform` + `,`)
    and must not gain a space; the threshold mirrors the ~⅓-em rule
    `_page_spans` already uses between words.
    """
    if not line:
        return ""
    parts = [line[0].text]
    for prev, cur in zip(line, line[1:]):
        gap = cur.x - (prev.x + prev.w)
        parts.append((" " if gap > max(cur.size, 1) * 0.18 else "") + cur.text)
    return "".join(parts)


def _cell_text(bbox, spans) -> str:
    """Transformed text of every span centred in `bbox`, in reading order."""
    inside = [s for s in spans if _center_in(s, bbox)]
    return " ".join(join_line(line) for line in reading_order(inside)).strip()


def build_document(src) -> Document:
    """Decode `src` and return its structured, route-corrected Document.

    Delegates to the permissive extractor (in-memory; no `.txt`/`.fixed.pdf` side
    files). Undecodable routes return a Document with `decodable == False` and no
    pages.
    """
    from .permissive import build_document_permissive   # lazy: avoids import cycle
    return build_document_permissive(Path(src))
