"""Command-line interface for the Bangla PDF decoder."""
import argparse
import glob
import logging
import sys
from pathlib import Path

from .exceptions import DecodeError
from .export import FORMATS, render
from .pipeline import decode_pdf

log = logging.getLogger(__name__)


def _discover_pdfs():
    """All *.pdf in the current directory, excluding our own *.fixed.pdf output."""
    return sorted(p for p in glob.glob("*.pdf") if not p.endswith(".fixed.pdf"))


def _parse_formats(value):
    """Comma-separated --format value -> ordered, de-duplicated, validated list."""
    fmts, seen = [], set()
    for raw in value.split(","):
        f = raw.strip().lower()
        if not f or f in seen:
            continue
        if f not in FORMATS:
            raise argparse.ArgumentTypeError(
                f"unknown format {f!r}; choose from {','.join(FORMATS)}")
        seen.add(f)
        fmts.append(f)
    return fmts or ["txt"]


def _emit(path, formats):
    """Decode `path` and write every requested format next to it. `txt` keeps the
    fast decode_pdf path (also writes <stem>.fixed.pdf); structured formats are
    rendered once from the document model."""
    extra = [f for f in formats if f != "txt"]
    if "txt" in formats:
        decode_pdf(path)
    if not extra:
        return
    from .structure import build_document          # lazy: pulls in table finding

    doc = build_document(path)                      # writes .txt/.fixed.pdf for Type0
    if not doc.decodable:
        raise DecodeError(f"{doc.route}: not decodable, no structured export produced")
    src = Path(path)
    for fmt in extra:
        out = src.with_suffix("." + FORMATS[fmt][0])
        out.write_bytes(render(doc, fmt))
        log.info("  wrote %s", out.name)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="bangla-decode",
        description="Decode broken/legacy-encoded Bangla PDFs to clean Unicode "
                    "text (no OCR). Auto-detects Kalpurush/Nikosh (Type0) and "
                    "SutonnyMJ/Bijoy encodings.")
    parser.add_argument("pdfs", nargs="*",
                        help="PDF files to decode (default: every *.pdf in the "
                             "current folder).")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="only report warnings and errors.")
    parser.add_argument("-f", "--format", type=_parse_formats, default=["txt"],
                        metavar="FMT[,FMT...]",
                        help="output formats, comma-separated: "
                             f"{','.join(FORMATS)} (default: txt). "
                             "Structured formats (md/html/docx/xlsx) preserve "
                             "tables, headings and reading order.")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING if args.quiet else logging.INFO,
                        format="%(message)s")
    try:
        sys.stdout.reconfigure(encoding="utf-8")    # Bengali output on any console
    except (AttributeError, ValueError):
        pass

    targets = args.pdfs or _discover_pdfs()
    if not targets:
        parser.error("no PDF given and none found in the current folder.")

    failures = 0
    for path in targets:
        try:
            _emit(path, args.format)
        except (DecodeError, FileNotFoundError) as exc:
            failures += 1
            log.warning("%s: SKIPPED — %s", path, exc)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
