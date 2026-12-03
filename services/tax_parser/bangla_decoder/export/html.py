"""HTML renderer — full visual replica.

Each page becomes a fixed-size canvas (PDF points == CSS pt) holding
absolutely-positioned runs at their original bbox, with font size and
bold/italic preserved; tables are drawn as positioned, bordered `<table>`s.
This is the export format where "full visual layout" is genuinely achievable.
Bangla renders via a Unicode Bangla font stack (no embedding needed).
"""
from __future__ import annotations

from html import escape

from . import clean_control

_FONT_STACK = "'Nirmala UI','Noto Sans Bengali','Kalpurush','SolaimanLipi',sans-serif"

_CSS = f"""
*{{margin:0;padding:0;box-sizing:border-box}}
body{{background:#525659;font-family:{_FONT_STACK}}}
.page{{position:relative;background:#fff;margin:16px auto;box-shadow:0 1px 6px rgba(0,0,0,.4);overflow:hidden}}
.run{{position:absolute;white-space:pre;line-height:1;transform-origin:left top}}
table.t{{position:absolute;border-collapse:collapse;font-size:9pt}}
table.t td{{border:.5pt solid #444;padding:1pt 3pt;vertical-align:top}}
"""


def _run(span) -> str:
    style = (
        f"left:{span.x:.1f}pt;top:{span.y:.1f}pt;"
        f"font-size:{span.size:.1f}pt;"
        f"font-weight:{'700' if span.bold else '400'};"
        f"font-style:{'italic' if span.italic else 'normal'}"
    )
    return f'<div class="run" style="{style}">{escape(clean_control(span.text))}</div>'


def _table(blk) -> str:
    style = f"left:{blk.x:.1f}pt;top:{blk.y:.1f}pt;width:{blk.w:.1f}pt"
    rows = []
    for row in blk.rows:
        cells = "".join(f"<td>{escape(clean_control(c))}</td>" for c in row)
        rows.append(f"<tr>{cells}</tr>")
    return f'<table class="t" style="{style}">{"".join(rows)}</table>'


def to_html(document) -> bytes:
    parts = [
        "<!doctype html><html><head><meta charset=\"utf-8\">",
        f"<title>{escape(document.title)}</title><style>{_CSS}</style></head><body>",
    ]
    for page in document.pages:
        parts.append(
            f'<div class="page" style="width:{page.width:.1f}pt;height:{page.height:.1f}pt">'
        )
        for blk in page.blocks:
            if blk.kind == "table":
                parts.append(_table(blk))
            else:
                parts.extend(_run(s) for s in blk.spans)
        parts.append("</div>")
    parts.append("</body></html>")
    return "".join(parts).encode("utf-8")
