-- 0001: Bangla PDF document imports (Bangladesh tax filing helper)
--
-- Apply to an EXISTING database:
--     psql -U postgres -d wallet_db -f backend/migrations/0001_tax_document_imports.sql
-- Fresh databases get these tables from backend/setup.sql, which carries the
-- same definitions. Keep the two in sync.
--
-- Two tables, and the split between them is the whole point:
--   document_imports — one uploaded PDF, plus what the decoder made of it
--   parsed_entries   — STAGING rows. Nothing reaches `transactions` until a
--                      human accepts it. The decoder is deterministic font
--                      forensics with a ~0.25% malformed-cluster rate and no
--                      character-error benchmark, which is good enough to
--                      pre-fill a review screen and not good enough to post
--                      money movements unattended.

BEGIN;

-- One uploaded document.
CREATE TABLE IF NOT EXISTS document_imports (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'bank_statement',
        -- 'bank_statement', 'salary_certificate', 'tds_certificate',
        -- 'investment_statement', 'utility_bill', 'other'
    original_filename TEXT,
    file_sha256 TEXT NOT NULL,
    file_size_bytes BIGINT NOT NULL DEFAULT 0,

    -- Straight from the tax_parser sidecar's triage. `decode_route` is one of
    -- type0 / bijoy / unicode / scanned / empty / unknown-encoding and drives
    -- the whole import UX: the last three mean "do not import", and `scanned`
    -- means "offer OCR" rather than "failed".
    decode_route TEXT,
    font_family TEXT,
    page_count INTEGER DEFAULT 0,
    needs_ocr BOOLEAN DEFAULT false,
    parser_job_id TEXT,

    status TEXT NOT NULL DEFAULT 'uploaded',
        -- 'uploaded' -> 'parsing' -> 'parsed' -> 'committed', or 'failed'
    error_message TEXT,

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    parsed_at TIMESTAMP,
    committed_at TIMESTAMP,
    deleted_at TIMESTAMP
);

-- Re-uploading the same statement is THE classic double-entry bug in an
-- expense app: the user forwards the same bank email twice and every
-- transaction lands again. Partial, so a soft-deleted import doesn't block a
-- deliberate re-import of the same file.
CREATE UNIQUE INDEX IF NOT EXISTS idx_document_imports_user_sha
    ON document_imports (user_id, file_sha256)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_document_imports_user_id ON document_imports (user_id);
CREATE INDEX IF NOT EXISTS idx_document_imports_status ON document_imports (status);

-- One candidate row read out of a document, pending review.
CREATE TABLE IF NOT EXISTS parsed_entries (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    document_id UUID NOT NULL REFERENCES document_imports(id) ON DELETE CASCADE,
    -- Denormalized so every row-level query filters by owner without a join.
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,

    page INTEGER NOT NULL DEFAULT 1,
    line_no INTEGER NOT NULL DEFAULT 0,
    -- {x, y, w, h} in PDF points, top-left origin, as the decoder reports it.
    -- Lets the review screen highlight exactly which line on the rendered page
    -- a figure came from, instead of asking the user to take it on faith.
    bbox JSONB,

    -- The decoded Bangla, verbatim. Never overwritten: when a parse turns out
    -- to be wrong this is the only evidence of what the document actually said.
    raw_text TEXT NOT NULL,

    -- NUMERIC, not DOUBLE PRECISION: these figures get filed with NBR, and
    -- SQL-side SUM() over them must not drift. (`transactions.amount` is still
    -- DOUBLE PRECISION; the conversion happens at commit time.)
    parsed_amount NUMERIC(18, 2),
    parsed_date DATE,
    direction TEXT,                  -- 'credit' | 'debit'
    counterparty TEXT,               -- extracted from the narration, e.g. 'DESCO', 'bKash'

    suggested_category_id UUID REFERENCES expense_categories(id),
    confidence REAL DEFAULT 0,

    review_status TEXT NOT NULL DEFAULT 'pending',   -- 'pending' | 'accepted' | 'rejected'
    -- Set when the entry is committed. Also the idempotency guard: a commit
    -- skips any entry that already points at a transaction, so replaying it
    -- cannot double-post.
    transaction_id UUID REFERENCES transactions(id),

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_parsed_entries_document_id ON parsed_entries (document_id);
CREATE INDEX IF NOT EXISTS idx_parsed_entries_user_id ON parsed_entries (user_id);
CREATE INDEX IF NOT EXISTS idx_parsed_entries_review_status ON parsed_entries (review_status);

COMMIT;