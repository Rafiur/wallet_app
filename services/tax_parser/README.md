# tax_parser — Bangla PDF decoding sidecar

Turns a broken/legacy-encoded Bangla PDF (bank statement, salary certificate,
TDS certificate, utility bill) into clean Unicode text, positioned spans and
table grids, so the Go backend can parse it into transactions.

**Self-contained.** `bangla_decoder/` is a vendored copy. This service imports
nothing from any other project and no other project imports from it.

---

## Why this is a separate Python service

The decoder is 4,800 lines of font forensics built on `fontTools`, `pikepdf`
and `pdfplumber`. There is no Go equivalent of fontTools' `glyf`/`GSUB`
manipulation, so this cannot be ported — it is kept as a Python module that the
Go backend calls over HTTP on the private network.

It is deliberately **stateless**: no database, no users, no business logic. Auth,
persistence and interpretation all belong to the Go backend.

---

## How the decoding actually works

A Bangla PDF does not store text. It stores **glyph IDs** plus a `/ToUnicode`
table mapping them back to characters. Two things routinely break that table,
which is why Bangla PDFs copy-paste as junk.

`classify()` picks a route by whichever font carries the most characters
(`bangla_decoder/classify.py`), then `_corrected_source()`
(`bangla_decoder/permissive.py`) repairs the file three ways:

### Path A — Type0 rebuild (Kalpurush, Nikosh, Nirmala, SolaimanLipi, …)

The embedded subset's `cmap` is fine but its **`GSUB` table is stripped during
PDF embedding**. `GSUB` is what records "this one ligature glyph = ক + ্ + ষ",
so without it every conjunct has no decomposition and extracts as `(cid:412)`.

The fix: `bangla_decoder/fonts/` ships **32 full TTFs**, of which **12 families
are registered as rebuild references** (`config.REFERENCES`) whose glyph IDs line
up with the embedded subsets; the rest back the outline- and glyph-order-matching
fallbacks below. The decoder finds the right reference, reads
the conjunct decompositions out of *its* `GSUB`, and **injects a corrected
`/ToUnicode`** back into the PDF (`_inject_tounicode`). The corrected file is
written as `input.fixed.pdf` and served from `GET /jobs/{id}/fixed.pdf` — same
document, but now it copies and searches as real Bangla.

Family resolution does **not** trust the font name, because producers get it
wrong. `fonts.py` resolves in three ways, in order of evidence:

| Function | Evidence | Why it exists |
|---|---|---|
| `font_kind` | the BaseFont name | fast path; longest match first so `Nikosh2` never matches `nikosh` |
| `family_by_outline` | glyph **shapes** | one corpus file embeds a subset *named* SolaimanLipi that matches SolaimanLipi on 0 outlines and AdorshoLipi on 93% |
| `family_by_program` | glyph **order** | reaches a reference that is a different *version* of the font, where designs moved but order didn't |

Weight is part of family identity (`nirmala` / `nirmala-bold` /
`nirmala-semilight`): bold outlines are not regular outlines, and scoring a bold
subset against a regular reference yields ~1% and rebuilds plausible-but-wrong
conjuncts.

### Path B — Bijoy / legacy ANSI (SutonnyMJ, Boishakhi, Modhumati, …)

These have **no `/ToUnicode` at all**. The text extracts as plain ASCII that only
looks Bangla through the font — `Avwg evsjv` *is* `আমি বাংলা`. Verified in this
checkout:

```
raw bytes : 'Avwg evsjv\ne¨vsK weeiYx\n†gvU UvKv 1,23,456.78'
decoded   : 'আমি বাংলা\nব্যাংক বিবরণী\nমোট টাকা ১,২৩,৪৫৬.৭৮'
```

`decoders/bijoy.py` converts **per text span**: Bijoy spans go through the
conversion tables, Latin/English spans are kept verbatim, and layout is
preserved. That per-span split is what keeps bilingual documents intact —
`Account Statement 2025` must not be run through the Bangla tables.

Note the digits: Bijoy `1,23,456.78` decodes to Bangla numerals
`১,২৩,৪৫৬.৭৮`. **Any amount parser downstream must handle Bangla digits and
lakh/crore grouping**, or `১,২৩,৪৫৬.৭৮` parses as 1.23.

Two guards matter here:
- A font whose *name* looks legacy but that emits real Unicode Bangla
  (SutonnyOMJ, an OpenType Sutonny) is sent to passthrough instead — running it
  through the ASCII converter would corrupt correct text (`classify.py`,
  `_BIJOY_UNICODE_GUARD`).
- Some Bijoy subsets ship a *broken* `/ToUnicode`. `_repair_bijoy_tounicode`
  fixes it by matching glyph outlines against a shape-only reference
  (`sutonnymj-1999-shape` → `sutom.ttf`), since these fonts have no GSUB.

The conversion tables are vendored inline from **bijoy2unicode (MPL-2.0)**, so
there is no runtime dependency for this path. That notice stays in
`decoders/bijoy.py`; only the code derived from it is MPL-2.0.

### Path C — passthrough

Already-correct Unicode. `classify_detailed` refines this into `unicode` /
`scanned` / `empty` / `unknown-encoding` so the app can be honest about what it
cannot read instead of importing garbage.

---

## Route → what the app should do

`POST /classify` returns one of these, and it drives the whole import UX:

| route | meaning | app behaviour |
|---|---|---|
| `type0` | repairable Type0 family | decode; offer the corrected PDF |
| `bijoy` | legacy ANSI | decode |
| `unicode` | already correct | decode (no repair needed) |
| `scanned` | image-only, no text layer | offer `POST /ocr` |
| `empty` | nothing extractable | reject with a clear message |
| `unknown-encoding` | legacy font we hold no reference for | reject — **do not import** |

---

## API

All endpoints except `/health` take `X-API-Key` when `TAX_PARSER_API_KEY` is set.

```
GET  /health                    liveness + how many reference fonts load
POST /classify    (file)        route triage, no decode
POST /parse       (file)        NDJSON: meta -> page* -> done
POST /structure   (file)        pages of blocks — headings, paragraphs, TABLES
POST /ocr         (file, langs) Tesseract fallback for `scanned`
GET  /jobs/{id}/fixed.pdf       corrected /ToUnicode PDF (Type0 only)
```

`/parse` streams NDJSON so a 40-page statement shows real progress:

```json
{"type":"meta","job_id":"…","route":"bijoy","family":null,"decodable":true,"needs_ocr":false,"fixed_pdf_url":null}
{"type":"page","page":1,"width":595.3,"height":841.9,"text":"…","spans":[…],"images":[…]}
{"type":"done"}
```

**`/structure` is the one a statement importer wants.** A bank statement is a
table; `build_document_permissive` already finds it and fills each cell in
reading order, so you parse rows instead of guessing column boundaries out of
flat text.

Spans carry `{x, y, w, h, size, font, text}` in PDF points — keep them, and a
review screen can highlight exactly which line on the page a parsed figure came
from.

---

## Running it

```bash
cd services/tax_parser
python -m venv .venv && .venv/Scripts/activate      # Windows
pip install -r requirements-dev.txt
uvicorn app:app --reload --port 8100

python -m unittest discover -s tests -t .           # 17 tests
```

Docker:

```bash
docker build -t wallet-tax-parser services/tax_parser
docker run --rm -p 8100:8100 \
  --tmpfs /app/_work:rw,noexec,nosuid,size=256m \
  -e TAX_PARSER_API_KEY=... wallet-tax-parser
```

### Configuration

| env var | default | notes |
|---|---|---|
| `TAX_PARSER_API_KEY` | *(empty)* | shared secret; empty disables the gate (dev only) |
| `TAX_PARSER_WORK_DIR` | `./_work` | per-job scratch; mount a tmpfs in production |
| `TAX_PARSER_PURGE_JOBS` | `true` | delete the job dir once the response is written |
| `TAX_PARSER_OCR_LANGS` | `ben+eng` | Tesseract language data |
| `TAX_PARSER_OCR_DPI` | `300` | rasterization DPI for OCR |
| `TAX_PARSER_MAX_UPLOAD_BYTES` | 25 MB | |
| `TAX_PARSER_MAX_PAGES` | 200 | |

---

## Things to know before trusting the output

**Never route this service to the public internet.** It accepts arbitrary PDFs
from anyone who can reach it. Keep it on `wallet_net` behind the Go backend.

**Accuracy.** The decode path contains no ML — no OCR, no LLM, no trained
classifier. It is deterministic font forensics. Upstream measurement over 75
files found a **0.25% malformed-cluster rate** across 163,803 Bengali characters
(0.05% excluding one known-bad outlier), with 53 of 75 files at a perfect zero.
That is *structural well-formedness*, not a character error rate — there is no
ground-truth benchmark. Good enough to pre-fill a review screen; **not** good
enough to post transactions without a human confirming them.

**Fonts are part of the deployment.** Lose `bangla_decoder/fonts/` and the
service still starts and still decodes Bijoy, but every Type0 rebuild silently
degrades. `/health` reports the count for exactly this reason.

**Font licensing.** The bundled set includes `Nirmala.ttf`, `NirmalaB.ttf`,
`NirmalaS.ttf` and `Candara.ttf` — Microsoft-licensed faces. Redistributing them
in a commercial container image is worth a look before launch. `reference_path()`
searches several directories, so they can be mounted from a licensed volume
instead of baked into the image; you lose only those families' Type0 route.

**Known observation (unverified against real documents).** On a synthetic
Kalpurush PDF whose text layer is *already* logically ordered with a working
`/ToUnicode`, the Type0 route moves a pre-base vowel: `বিবরণী` comes back as
`ববিরণী`, while raw pdfplumber reads it correctly. The route is selected by font
*name*, so a correctly-encoded Kalpurush file is rebuilt anyway and the
visual→logical reorder has nothing to undo. Whether this affects real documents
is unknown — real producers write GSUB-shaped, visually-ordered runs, which is
what the route was built for. Worth checking against an actual Bangladeshi bank
statement before it matters. See
`tests/test_decode_routes.py::test_type0_route_resolves_family_and_writes_corrected_pdf`.

---

## Layout

```
services/tax_parser/
  app.py               FastAPI surface (HTTP only, no logic)
  decoder_service.py   composes the decoder's public entry points
  config.py            env-driven settings
  bangla_decoder/      VENDORED, UNMODIFIED — do not edit in place
    classify.py          route triage
    permissive.py        orchestration: repair, spans, tables, streaming
    fonts.py             family resolution by name / outline / glyph order
    decoders/bijoy.py    legacy ANSI conversion (MPL-2.0 inline)
    decoders/type0.py    GSUB-driven conjunct decomposition
    export/              txt / md / html / docx / xlsx renderers
    fonts/               32 TTFs (12 registered reference families)
  tests/               17 tests, no external corpus required
```

`bangla_decoder/` is kept byte-identical to its source so decode behaviour is
preserved exactly. Fixes belong in a commit that says what changed and why,
ideally alongside a test in `tests/` — not as a silent local edit.