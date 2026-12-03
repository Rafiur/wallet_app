package repo_postgres

import (
	"context"
	"database/sql"
	"errors"
	"time"

	"github.com/Rafiur/wallet_app/internal/domain/entity"
	"github.com/Rafiur/wallet_app/internal/infrastructure/repository"
	"github.com/Rafiur/wallet_app/internal/infrastructure/repository/schema"
	"github.com/uptrace/bun"
)

// Nothing consumes this repo yet, so without this the build would not notice a
// drift between the interface and the implementation.
var _ repository.DocumentImportRepoInterface = (*DocumentImportRepo)(nil)

type DocumentImportRepo struct {
	db bun.IDB
}

func NewDocumentImportRepo(db bun.IDB) *DocumentImportRepo {
	return &DocumentImportRepo{db: db}
}

func (repo *DocumentImportRepo) GetTx(ctx context.Context) (*bun.Tx, error) {
	tx, err := repo.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	return &tx, err
}

func (repo *DocumentImportRepo) WithTx(tx bun.IDB) repository.DocumentImportRepoInterface {
	return &DocumentImportRepo{db: tx}
}

func (repo *DocumentImportRepo) Create(ctx context.Context, req *schema.DocumentImport) (*schema.DocumentImport, error) {
	_, err := repo.db.NewInsert().
		Model(req).
		ExcludeColumn("deleted_at").
		Returning("*").
		Exec(ctx)
	if err != nil {
		return nil, err
	}
	return req, nil
}

func (repo *DocumentImportRepo) GetByID(ctx context.Context, id string) (*schema.DocumentImport, error) {
	var data schema.DocumentImport
	err := repo.db.NewSelect().
		Model(&data).
		Where("id = ?", id).
		Scan(ctx)
	if err != nil {
		return nil, err
	}
	return &data, nil
}

// GetByHash returns the caller's live import of this exact file, or (nil, nil)
// when there is none. A missing row is the normal case, not an error, so it is
// reported as a nil result rather than sql.ErrNoRows.
func (repo *DocumentImportRepo) GetByHash(ctx context.Context, userID, sha256 string) (*schema.DocumentImport, error) {
	var data schema.DocumentImport
	err := repo.db.NewSelect().
		Model(&data).
		Where("user_id = ?", userID).
		Where("file_sha256 = ?", sha256).
		Where("deleted_at IS NULL").
		Limit(1).
		Scan(ctx)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &data, nil
}

func (repo *DocumentImportRepo) List(ctx context.Context, filter *entity.FilterDocumentImportListRequest) ([]*schema.DocumentImport, error) {
	var data []*schema.DocumentImport

	query := repo.db.NewSelect().Model(&data).Where("deleted_at IS NULL")

	if len(filter.IDs) > 0 {
		query = query.Where("id IN (?)", bun.In(filter.IDs))
	}
	if filter.UserID != "" {
		query = query.Where("user_id = ?", filter.UserID)
	}
	if filter.Kind != "" {
		query = query.Where("kind = ?", filter.Kind)
	}
	if filter.Status != "" {
		query = query.Where("status = ?", filter.Status)
	}
	if !filter.StartDate.IsZero() {
		query = query.Where("created_at >= ?", filter.StartDate)
	}
	if !filter.EndDate.IsZero() {
		query = query.Where("created_at <= ?", filter.EndDate)
	}

	// Newest first: an import list is a history the user scrolls back through.
	err := query.Order("created_at DESC").Scan(ctx)
	if err != nil {
		return nil, err
	}
	return data, nil
}

// Update applies the fields a parse run fills in. Unlike the older repos here it
// does NOT skip zero values wholesale — clearing ErrorMessage on a successful
// retry, and setting NeedsOCR back to false, both have to be expressible.
// Immutable identity (user, hash, filename, size) is never touched.
func (repo *DocumentImportRepo) Update(ctx context.Context, req *schema.DocumentImport) (*schema.DocumentImport, error) {
	existing, err := repo.GetByID(ctx, req.ID)
	if err != nil {
		return nil, err
	}

	if req.Kind != "" {
		existing.Kind = req.Kind
	}
	if req.Status != "" {
		existing.Status = req.Status
	}
	if req.DecodeRoute != "" {
		existing.DecodeRoute = req.DecodeRoute
	}
	if req.FontFamily != "" {
		existing.FontFamily = req.FontFamily
	}
	if req.ParserJobID != "" {
		existing.ParserJobID = req.ParserJobID
	}
	if req.PageCount != 0 {
		existing.PageCount = req.PageCount
	}
	existing.NeedsOCR = req.NeedsOCR
	existing.ErrorMessage = req.ErrorMessage
	if req.ParsedAt != nil {
		existing.ParsedAt = req.ParsedAt
	}
	if req.CommittedAt != nil {
		existing.CommittedAt = req.CommittedAt
	}

	_, err = repo.db.NewUpdate().
		Model(existing).
		Column("kind", "status", "decode_route", "font_family", "parser_job_id",
			"page_count", "needs_ocr", "error_message", "parsed_at", "committed_at").
		Where("id = ?", req.ID).
		Exec(ctx)
	if err != nil {
		return nil, err
	}
	return existing, nil
}

// MarkParsed is the common case of Update: the parse succeeded, record what the
// decoder found and stamp the time.
func (repo *DocumentImportRepo) MarkParsed(ctx context.Context, id, route, family, jobID string, pageCount int, needsOCR bool) error {
	now := time.Now()
	_, err := repo.db.NewUpdate().
		Model((*schema.DocumentImport)(nil)).
		Set("status = ?", schema.DocumentStatusParsed).
		Set("decode_route = ?", route).
		Set("font_family = ?", family).
		Set("parser_job_id = ?", jobID).
		Set("page_count = ?", pageCount).
		Set("needs_ocr = ?", needsOCR).
		Set("error_message = ''").
		Set("parsed_at = ?", now).
		Where("id = ?", id).
		Exec(ctx)
	return err
}

// MarkFailed records why an import could not be read. The message is shown to
// the user, so it should say "this PDF is a scan, try OCR" rather than a stack
// trace.
func (repo *DocumentImportRepo) MarkFailed(ctx context.Context, id, message string) error {
	_, err := repo.db.NewUpdate().
		Model((*schema.DocumentImport)(nil)).
		Set("status = ?", schema.DocumentStatusFailed).
		Set("error_message = ?", message).
		Where("id = ?", id).
		Exec(ctx)
	return err
}

func (repo *DocumentImportRepo) Delete(ctx context.Context, req *entity.CommonDeleteReq) error {
	query := repo.db.NewUpdate().
		Model((*schema.DocumentImport)(nil)).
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
