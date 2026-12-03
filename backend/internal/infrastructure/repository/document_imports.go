package repository

import (
	"context"

	"github.com/Rafiur/wallet_app/internal/domain/entity"
	"github.com/Rafiur/wallet_app/internal/infrastructure/repository/schema"
	"github.com/uptrace/bun"
)

type DocumentImportRepoInterface interface {
	GetTx(ctx context.Context) (*bun.Tx, error)
	WithTx(tx bun.IDB) DocumentImportRepoInterface

	Create(ctx context.Context, req *schema.DocumentImport) (*schema.DocumentImport, error)
	GetByID(ctx context.Context, id string) (*schema.DocumentImport, error)
	// GetByHash finds a live import of the same file by the same user — the
	// dedupe check that stops a re-forwarded bank statement double-posting.
	// Returns (nil, nil) when there is no match.
	GetByHash(ctx context.Context, userID, sha256 string) (*schema.DocumentImport, error)
	List(ctx context.Context, filter *entity.FilterDocumentImportListRequest) ([]*schema.DocumentImport, error)
	Update(ctx context.Context, req *schema.DocumentImport) (*schema.DocumentImport, error)
	// MarkParsed and MarkFailed are the two outcomes of a parse run, as single
	// statements — the service layer should not have to read-modify-write a row
	// just to record that decoding finished.
	MarkParsed(ctx context.Context, id, route, family, jobID string, pageCount int, needsOCR bool) error
	MarkFailed(ctx context.Context, id, message string) error
	Delete(ctx context.Context, req *entity.CommonDeleteReq) error
}
