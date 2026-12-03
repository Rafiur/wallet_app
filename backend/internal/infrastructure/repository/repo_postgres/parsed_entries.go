package repo_postgres

import (
	"context"

	"github.com/Rafiur/wallet_app/internal/domain/entity"
	"github.com/Rafiur/wallet_app/internal/infrastructure/repository"
	"github.com/Rafiur/wallet_app/internal/infrastructure/repository/schema"
	"github.com/uptrace/bun"
)

var _ repository.ParsedEntryRepoInterface = (*ParsedEntryRepo)(nil)

type ParsedEntryRepo struct {
	db bun.IDB
}

func NewParsedEntryRepo(db bun.IDB) *ParsedEntryRepo {
	return &ParsedEntryRepo{db: db}
}

func (repo *ParsedEntryRepo) GetTx(ctx context.Context) (*bun.Tx, error) {
	tx, err := repo.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	return &tx, err
}

func (repo *ParsedEntryRepo) WithTx(tx bun.IDB) repository.ParsedEntryRepoInterface {
	return &ParsedEntryRepo{db: tx}
}

// CreateBulk inserts a whole document's entries in one statement. A no-op on an
// empty slice: bun would otherwise build an INSERT with no VALUES and error.
func (repo *ParsedEntryRepo) CreateBulk(ctx context.Context, entries []*schema.ParsedEntry) error {
	if len(entries) == 0 {
		return nil
	}
	_, err := repo.db.NewInsert().
		Model(&entries).
		ExcludeColumn("deleted_at").
		Exec(ctx)
	return err
}

func (repo *ParsedEntryRepo) GetByID(ctx context.Context, id string) (*schema.ParsedEntry, error) {
	var data schema.ParsedEntry
	err := repo.db.NewSelect().
		Model(&data).
		Where("id = ?", id).
		Scan(ctx)
	if err != nil {
		return nil, err
	}
	return &data, nil
}

func (repo *ParsedEntryRepo) List(ctx context.Context, filter *entity.FilterParsedEntryListRequest) ([]*schema.ParsedEntry, error) {
	var data []*schema.ParsedEntry

	query := repo.db.NewSelect().Model(&data).Where("deleted_at IS NULL")

	if len(filter.IDs) > 0 {
		query = query.Where("id IN (?)", bun.In(filter.IDs))
	}
	if filter.UserID != "" {
		query = query.Where("user_id = ?", filter.UserID)
	}
	if filter.DocumentID != "" {
		query = query.Where("document_id = ?", filter.DocumentID)
	}
	if filter.ReviewStatus != "" {
		query = query.Where("review_status = ?", filter.ReviewStatus)
	}
	if filter.Direction != "" {
		query = query.Where("direction = ?", filter.Direction)
	}
	if filter.Page > 0 {
		query = query.Where("page = ?", filter.Page)
	}
	if filter.OnlyUncommitted {
		query = query.Where("transaction_id IS NULL")
	}

	// Document order, so the review screen reads down the page the way the
	// statement does.
	err := query.Order("page ASC", "line_no ASC").Scan(ctx)
	if err != nil {
		return nil, err
	}
	return data, nil
}

// Update applies a reviewer's corrections. Every parsed field is settable to its
// zero value on purpose — a user fixing a misread row may well be clearing a
// wrong amount or a wrong counterparty. RawText, Page, LineNo and BBox are not
// in the column list: they are what the document said, and a correction must not
// erase the evidence it was made against.
func (repo *ParsedEntryRepo) Update(ctx context.Context, req *schema.ParsedEntry) (*schema.ParsedEntry, error) {
	existing, err := repo.GetByID(ctx, req.ID)
	if err != nil {
		return nil, err
	}

	existing.ParsedAmount = req.ParsedAmount
	existing.ParsedDate = req.ParsedDate
	existing.Direction = req.Direction
	existing.Counterparty = req.Counterparty
	existing.SuggestedCategoryID = req.SuggestedCategoryID
	if req.ReviewStatus != "" {
		existing.ReviewStatus = req.ReviewStatus
	}
	if req.Confidence != 0 {
		existing.Confidence = req.Confidence
	}

	_, err = repo.db.NewUpdate().
		Model(existing).
		Column("parsed_amount", "parsed_date", "direction", "counterparty",
			"suggested_category_id", "review_status", "confidence").
		Where("id = ?", req.ID).
		Exec(ctx)
	if err != nil {
		return nil, err
	}
	return existing, nil
}

// SetReviewStatus accepts or rejects many entries at once. Already-committed
// entries are excluded: their transaction exists, so flipping them back to
// pending would invite a second post of the same row.
func (repo *ParsedEntryRepo) SetReviewStatus(ctx context.Context, ids []string, status string) error {
	if len(ids) == 0 {
		return nil
	}
	_, err := repo.db.NewUpdate().
		Model((*schema.ParsedEntry)(nil)).
		Set("review_status = ?", status).
		Where("id IN (?)", bun.In(ids)).
		Where("transaction_id IS NULL").
		Exec(ctx)
	return err
}

// LinkTransaction records that an entry became a transaction.
//
// The `transaction_id IS NULL` guard is what makes a commit idempotent: a
// retried or concurrent commit updates zero rows for an entry that was already
// posted, instead of pointing it at a second transaction.
func (repo *ParsedEntryRepo) LinkTransaction(ctx context.Context, entryID, transactionID string) error {
	_, err := repo.db.NewUpdate().
		Model((*schema.ParsedEntry)(nil)).
		Set("transaction_id = ?", transactionID).
		Set("review_status = ?", schema.ReviewStatusAccepted).
		Where("id = ?", entryID).
		Where("transaction_id IS NULL").
		Exec(ctx)
	return err
}

func (repo *ParsedEntryRepo) Delete(ctx context.Context, req *entity.CommonDeleteReq) error {
	query := repo.db.NewUpdate().
		Model((*schema.ParsedEntry)(nil)).
		Set("deleted_at = NOW()")

	if len(req.IDs) > 0 {
		query = query.Where("id IN (?)", bun.In(req.IDs))
	}
	if req.ID != "" {
		query = query.Where("id = ?", req.ID)
	}

	_, err := query.Exec(ctx)
	return err
}
