package schema

import (
	"time"

	"github.com/uptrace/bun"
)

// Direction of a statement row, as read off the document.
const (
	DirectionCredit = "credit" // money in  — জমা
	DirectionDebit  = "debit"  // money out — উত্তোলন / ডেবিট
)

// Review states. `pending` is the default because nothing the decoder produces
// is posted unattended.
const (
	ReviewStatusPending  = "pending"
	ReviewStatusAccepted = "accepted"
	ReviewStatusRejected = "rejected"
)

// BBox is a span's rectangle in PDF points, top-left origin, exactly as the
// decoder reports it. Stored so the review screen can highlight the line a
// figure was read from rather than asking the user to take it on faith.
type BBox struct {
	X float64 `json:"x"`
	Y float64 `json:"y"`
	W float64 `json:"w"`
	H float64 `json:"h"`
}

// ParsedEntry is one candidate row read out of a document, awaiting review.
//
// This table is staging, not a ledger. An entry becomes a real transaction only
// when a user accepts it, at which point TransactionID is set — which also makes
// the commit idempotent, since an entry that already points at a transaction is
// skipped on a replay.
type ParsedEntry struct {
	bun.BaseModel `bun:"table:parsed_entries"`

	ID         string `bun:"id,pk,default:uuid_generate_v4(),type:uuid" json:"id"`
	DocumentID string `bun:"document_id,notnull" json:"document_id"`
	// Denormalized from the document so every row-level query filters by owner
	// without a join.
	UserID string `bun:"user_id,notnull" json:"user_id"`

	Page   int   `bun:"page,notnull" json:"page"`
	LineNo int   `bun:"line_no,notnull" json:"line_no"`
	BBox   *BBox `bun:"bbox,type:jsonb" json:"bbox"`

	// The decoded Bangla, verbatim. Never overwritten: when a parse turns out to
	// be wrong, this is the only record of what the document actually said.
	RawText string `bun:"raw_text,notnull" json:"raw_text"`

	// The column is NUMERIC(18,2) so SQL-side sums don't drift. float64 here
	// represents 2-decimal taka amounts exactly well past any realistic figure,
	// and `transactions.amount` is DOUBLE PRECISION anyway.
	ParsedAmount *float64   `bun:"parsed_amount" json:"parsed_amount"`
	ParsedDate   *time.Time `bun:"parsed_date,type:date" json:"parsed_date"`
	Direction    string     `bun:"direction" json:"direction"`
	Counterparty string     `bun:"counterparty" json:"counterparty"`

	SuggestedCategoryID *string `bun:"suggested_category_id" json:"suggested_category_id"`
	Confidence          float64 `bun:"confidence" json:"confidence"`

	ReviewStatus  string  `bun:"review_status,notnull,default:'pending'" json:"review_status"`
	TransactionID *string `bun:"transaction_id" json:"transaction_id"`

	CreatedAt time.Time  `bun:"created_at,nullzero,default:current_timestamp" json:"created_at"`
	DeletedAt *time.Time `bun:"deleted_at,soft_delete,nullzero" json:"deleted_at,omitempty"`
}
