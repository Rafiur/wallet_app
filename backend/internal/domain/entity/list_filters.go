package entity

import "time"

type FilterAccountListRequest struct {
	ID     string `json:"id"`
	Name   string `json:"name"`
	UserID string `json:"user_id"`
}

type FilterExpenseCategoryListRequest struct {
	ID               string `json:"id"`
	Name             string `json:"name"`
	ParentCategoryID string `json:"parent_category_id"`
	UserID           string `json:"user_id"` // returns this user's categories plus global ones (user_id IS NULL)
	Type             string `json:"type"`
}

type FilterUserListRequest struct {
	ID       string `json:"id"`
	FullName string `json:"full_name"`
}

type FilterTransactionListRequest struct {
	IDs               []string
	AccountID         string
	UserID            string
	ExpenseCategoryID string
	TransactionType   string
	Tags              []string

	StartDate time.Time
	EndDate   time.Time

	SearchBy string // Search by TransactionName or Note
	//SortBy    string // e.g., "transaction_date", "amount"
	//SortOrder string // "asc", "desc"
}

type FilterDocumentImportListRequest struct {
	IDs    []string
	UserID string // always set from the JWT, never from a query param
	Kind   string // 'bank_statement', 'salary_certificate', ...
	Status string // 'uploaded', 'parsing', 'parsed', 'committed', 'failed'

	StartDate time.Time // on created_at
	EndDate   time.Time
}

type FilterParsedEntryListRequest struct {
	IDs          []string
	DocumentID   string
	UserID       string // always set from the JWT
	ReviewStatus string // 'pending', 'accepted', 'rejected'
	Direction    string // 'credit', 'debit'
	Page         int    // one page of the source document; 0 = every page
	// OnlyUncommitted restricts to entries that have not become a transaction
	// yet — what a commit iterates over.
	OnlyUncommitted bool
}

type FilterTransferListRequest struct {
	IDs           []string  // filter by transfer ID
	FromAccountID string    // filter by source account
	ToAccountID   string    // filter by destination account
	MinAmount     float64   // filter transfers with amount >= MinAmount
	MaxAmount     float64   // filter transfers with amount <= MaxAmount
	Currency      string    // filter by currency code
	Status        string    // filter by transfer status (e.g., "pending", "completed", "failed")
	StartDate     time.Time // filter transfers on or after this date
	EndDate       time.Time // filter transfers on or before this date
	NoteContains  string    // text search within the note field
	//SortBy        string    // e.g., "transfer_date", "amount"
	//SortOrder     string    // "asc" or "desc"
}
