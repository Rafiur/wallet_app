package schema

import (
	"time"

	"github.com/uptrace/bun"
)

// Document kinds. The kind decides which parser reads the decoded tables, and
// which tax schedule its figures belong to.
const (
	DocumentKindBankStatement     = "bank_statement"
	DocumentKindSalaryCertificate = "salary_certificate"
	DocumentKindTDSCertificate    = "tds_certificate"
	DocumentKindInvestmentStmt    = "investment_statement"
	DocumentKindUtilityBill       = "utility_bill"
	DocumentKindOther             = "other"
)

// Import lifecycle.
const (
	DocumentStatusUploaded  = "uploaded"
	DocumentStatusParsing   = "parsing"
	DocumentStatusParsed    = "parsed"
	DocumentStatusCommitted = "committed"
	DocumentStatusFailed    = "failed"
)

// DocumentImport is one uploaded Bangla PDF plus what the tax_parser sidecar
// made of it. DecodeRoute is the sidecar's triage verdict and is kept verbatim:
// `scanned` means "offer OCR" and `unknown-encoding` means "we hold no
// reference font for this" — collapsing either into `failed` discards the only
// actionable thing triage produced.
type DocumentImport struct {
	bun.BaseModel `bun:"table:document_imports"`

	ID               string `bun:"id,pk,default:uuid_generate_v4(),type:uuid" json:"id"`
	UserID           string `bun:"user_id,notnull" json:"user_id"`
	Kind             string `bun:"kind,notnull,default:'bank_statement'" json:"kind"`
	OriginalFilename string `bun:"original_filename" json:"original_filename"`
	// Dedupe key. Re-uploading the same statement would otherwise post every
	// transaction in it a second time.
	FileSHA256    string `bun:"file_sha256,notnull" json:"file_sha256"`
	FileSizeBytes int64  `bun:"file_size_bytes,notnull" json:"file_size_bytes"`

	DecodeRoute string `bun:"decode_route" json:"decode_route"`
	FontFamily  string `bun:"font_family" json:"font_family"`
	PageCount   int    `bun:"page_count" json:"page_count"`
	NeedsOCR    bool   `bun:"needs_ocr" json:"needs_ocr"`
	// The sidecar's job id, needed to fetch the corrected /ToUnicode PDF.
	ParserJobID string `bun:"parser_job_id" json:"parser_job_id"`

	Status       string `bun:"status,notnull,default:'uploaded'" json:"status"`
	ErrorMessage string `bun:"error_message" json:"error_message"`

	CreatedAt   time.Time  `bun:"created_at,nullzero,default:current_timestamp" json:"created_at"`
	ParsedAt    *time.Time `bun:"parsed_at" json:"parsed_at"`
	CommittedAt *time.Time `bun:"committed_at" json:"committed_at"`
	DeletedAt   *time.Time `bun:"deleted_at,soft_delete,nullzero" json:"deleted_at,omitempty"`
}
