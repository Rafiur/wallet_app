package repository

import (
	"context"

	"github.com/Rafiur/wallet_app/internal/domain/entity"
	"github.com/Rafiur/wallet_app/internal/infrastructure/repository/schema"
	"github.com/uptrace/bun"
)

type ParsedEntryRepoInterface interface {
	GetTx(ctx context.Context) (*bun.Tx, error)
	WithTx(tx bun.IDB) ParsedEntryRepoInterface

	// CreateBulk inserts every entry a document produced in one statement. A
	// parse yields hundreds of rows and inserting them one at a time turns one
	// import into hundreds of round trips.
	CreateBulk(ctx context.Context, entries []*schema.ParsedEntry) error
	GetByID(ctx context.Context, id string) (*schema.ParsedEntry, error)
	List(ctx context.Context, filter *entity.FilterParsedEntryListRequest) ([]*schema.ParsedEntry, error)
	Update(ctx context.Context, req *schema.ParsedEntry) (*schema.ParsedEntry, error)
	// SetReviewStatus accepts or rejects entries in bulk — the review screen's
	// main action, where a user ticks twenty rows at once.
	SetReviewStatus(ctx context.Context, ids []string, status string) error
	// LinkTransaction records that an entry became a transaction. Also the
	// idempotency guard: a commit skips entries that already carry one.
	LinkTransaction(ctx context.Context, entryID, transactionID string) error
	Delete(ctx context.Context, req *entity.CommonDeleteReq) error
}
