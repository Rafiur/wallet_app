// Package taxparser is the HTTP client for the Bangla PDF decoding sidecar
// (services/tax_parser). It speaks only that service's wire protocol and holds
// no business logic: interpreting a decoded row as income or expense belongs in
// the service layer.
//
// The sidecar is stateless and private to wallet_net. It is authenticated with
// a shared secret in X-API-Key, not with the caller's JWT — the wallet backend
// has already established who the user is by the time it gets here.
package taxparser

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"strings"
	"time"
)

// Decode routes the sidecar can report. The last three are NOT importable and
// each needs its own message to the user — collapsing them into one "failed"
// throws away the only useful thing triage produced.
const (
	RouteType0           = "type0"            // repairable Type0 family (Kalpurush, Nikosh, ...)
	RouteBijoy           = "bijoy"            // legacy ANSI (SutonnyMJ, ...)
	RouteUnicode         = "unicode"          // already-correct Unicode
	RouteScanned         = "scanned"          // image-only; offer OCR
	RouteEmpty           = "empty"            // nothing extractable
	RouteUnknownEncoding = "unknown-encoding" // a legacy font we hold no reference for
)

// Importable reports whether a route yields a text layer worth parsing.
func Importable(route string) bool {
	switch route {
	case RouteType0, RouteBijoy, RouteUnicode:
		return true
	}
	return false
}

// ErrUnavailable is returned when the sidecar cannot be reached or is not
// configured, so a handler can answer 503 rather than 500.
var ErrUnavailable = errors.New("tax parser service unavailable")

// Span is one styled text run, geometry in PDF points with a top-left origin.
// The bbox is what lets a review screen highlight the line a figure came from.
type Span struct {
	Text string  `json:"text"`
	X    float64 `json:"x"`
	Y    float64 `json:"y"`
	W    float64 `json:"w"`
	H    float64 `json:"h"`
	Size float64 `json:"size"`
	Font string  `json:"font"`
}

// Block is a heading, paragraph or table from /structure. A table carries Rows
// (already filled in reading order); anything else carries Text and Spans.
type Block struct {
	Kind  string     `json:"kind"` // "heading" | "paragraph" | "table"
	X     float64    `json:"x"`
	Y     float64    `json:"y"`
	W     float64    `json:"w"`
	H     float64    `json:"h"`
	Level int        `json:"level,omitempty"`
	Text  string     `json:"text,omitempty"`
	Spans []Span     `json:"spans,omitempty"`
	Rows  [][]string `json:"rows,omitempty"`
}

// Meta is the first NDJSON line of a /parse stream, available before any page
// has been processed.
type Meta struct {
	Type        string `json:"type"`
	JobID       string `json:"job_id"`
	Route       string `json:"route"`
	Family      string `json:"family"`
	Decodable   bool   `json:"decodable"`
	NeedsOCR    bool   `json:"needs_ocr"`
	FixedPDFURL string `json:"fixed_pdf_url"`
}

// Page is one `page` line of a /parse stream.
type Page struct {
	Type   string  `json:"type"`
	Page   int     `json:"page"`
	Width  float64 `json:"width"`
	Height float64 `json:"height"`
	Text   string  `json:"text"`
	Spans  []Span  `json:"spans"`
}

// Classification is the response of /classify: route triage without decoding.
type Classification struct {
	JobID     string `json:"job_id"`
	Route     string `json:"route"`
	Family    string `json:"family"`
	PageCount int    `json:"page_count"`
}

// StructuredPage is one page of /structure.
type StructuredPage struct {
	Page   int     `json:"page"`
	Width  float64 `json:"width"`
	Height float64 `json:"height"`
	Blocks []Block `json:"blocks"`
}

// Document is the /structure response — the shape a statement parser wants,
// because a bank statement is a table and the sidecar has already found it.
type Document struct {
	JobID     string           `json:"job_id"`
	Title     string           `json:"title"`
	Route     string           `json:"route"`
	Family    string           `json:"family"`
	Decodable bool             `json:"decodable"`
	PageCount int              `json:"page_count"`
	Pages     []StructuredPage `json:"pages"`
}

// OCRPage is one page of the /ocr response.
type OCRPage struct {
	Page int    `json:"page"`
	Text string `json:"text"`
}

// OCRResult is the /ocr response.
type OCRResult struct {
	PageCount int       `json:"page_count"`
	Pages     []OCRPage `json:"pages"`
	FullText  string    `json:"full_text"`
	Engine    string    `json:"engine"`
}

// Health is the /health response. ReferenceFontsMissing is worth surfacing:
// losing the bundled TTFs does not stop the service, it silently degrades every
// Type0 rebuild.
type Health struct {
	Status                  string   `json:"status"`
	Service                 string   `json:"service"`
	ReferenceFontsAvailable int      `json:"reference_fonts_available"`
	ReferenceFontsMissing   []string `json:"reference_fonts_missing"`
}

// Client talks to the tax_parser sidecar.
type Client struct {
	baseURL string
	apiKey  string
	http    *http.Client
}

// NewClient builds a client for baseURL (e.g. "http://tax_parser:8100").
// A zero timeout falls back to 5 minutes: decoding is CPU-bound font surgery
// and a long scanned statement legitimately takes minutes.
func NewClient(baseURL, apiKey string, timeout time.Duration) *Client {
	if timeout <= 0 {
		timeout = 5 * time.Minute
	}
	return &Client{
		baseURL: strings.TrimRight(baseURL, "/"),
		apiKey:  apiKey,
		http:    &http.Client{Timeout: timeout},
	}
}

// Configured reports whether a base URL was set. Lets the app start, and the
// rest of the wallet keep working, with document import simply switched off.
func (c *Client) Configured() bool {
	return c != nil && c.baseURL != ""
}

func (c *Client) newRequest(ctx context.Context, method, path string, body io.Reader, contentType string) (*http.Request, error) {
	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, body)
	if err != nil {
		return nil, err
	}
	if contentType != "" {
		req.Header.Set("Content-Type", contentType)
	}
	if c.apiKey != "" {
		req.Header.Set("X-API-Key", c.apiKey)
	}
	return req, nil
}

// uploadBody builds a multipart body with the PDF under the field name "file".
// Buffered rather than streamed via io.Pipe on purpose: uploads are capped well
// below memory pressure, and a buffer keeps the error handling honest — a
// streaming writer would surface a marshalling failure as a torn request body.
func uploadBody(filename string, pdf []byte, extra map[string]string) (*bytes.Buffer, string, error) {
	var buf bytes.Buffer
	w := multipart.NewWriter(&buf)
	part, err := w.CreateFormFile("file", filename)
	if err != nil {
		return nil, "", err
	}
	if _, err = part.Write(pdf); err != nil {
		return nil, "", err
	}
	for k, v := range extra {
		if err = w.WriteField(k, v); err != nil {
			return nil, "", err
		}
	}
	if err = w.Close(); err != nil {
		return nil, "", err
	}
	return &buf, w.FormDataContentType(), nil
}

// errorFrom turns a non-2xx response into an error carrying the sidecar's own
// FastAPI `detail` message, which says useful things like "23 pages exceeds the
// 200-page limit" that a bare status code does not.
func errorFrom(resp *http.Response) error {
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 8<<10))
	var payload struct {
		Detail string `json:"detail"`
	}
	detail := strings.TrimSpace(string(body))
	if json.Unmarshal(body, &payload) == nil && payload.Detail != "" {
		detail = payload.Detail
	}
	if resp.StatusCode >= 500 {
		return fmt.Errorf("%w: %s: %s", ErrUnavailable, resp.Status, detail)
	}
	return fmt.Errorf("tax parser: %s: %s", resp.Status, detail)
}

func (c *Client) do(req *http.Request) (*http.Response, error) {
	resp, err := c.http.Do(req)
	if err != nil {
		// Both errors are wrapped: ErrUnavailable so a handler can answer 503,
		// and the transport error itself so a caller can still tell a cancelled
		// import (context.Canceled / DeadlineExceeded) from a sidecar outage.
		return nil, fmt.Errorf("%w: %w", ErrUnavailable, err)
	}
	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		defer resp.Body.Close()
		return nil, errorFrom(resp)
	}
	return resp, nil
}

func (c *Client) postJSON(ctx context.Context, path, filename string, pdf []byte, extra map[string]string, out any) error {
	if !c.Configured() {
		return fmt.Errorf("%w: TAX_PARSER_URL is not set", ErrUnavailable)
	}
	body, contentType, err := uploadBody(filename, pdf, extra)
	if err != nil {
		return err
	}
	req, err := c.newRequest(ctx, http.MethodPost, path, body, contentType)
	if err != nil {
		return err
	}
	resp, err := c.do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	return json.NewDecoder(resp.Body).Decode(out)
}

// Health checks liveness and how many reference fonts actually load.
func (c *Client) Health(ctx context.Context) (*Health, error) {
	if !c.Configured() {
		return nil, fmt.Errorf("%w: TAX_PARSER_URL is not set", ErrUnavailable)
	}
	req, err := c.newRequest(ctx, http.MethodGet, "/health", nil, "")
	if err != nil {
		return nil, err
	}
	resp, err := c.do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	var out Health
	if err = json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return nil, err
	}
	return &out, nil
}

// Classify runs route triage without decoding — cheap enough to run on upload,
// so the user learns immediately that their scan needs OCR.
func (c *Client) Classify(ctx context.Context, filename string, pdf []byte) (*Classification, error) {
	var out Classification
	if err := c.postJSON(ctx, "/classify", filename, pdf, nil, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// Structure returns the decoded document as pages of blocks, tables included.
func (c *Client) Structure(ctx context.Context, filename string, pdf []byte) (*Document, error) {
	var out Document
	if err := c.postJSON(ctx, "/structure", filename, pdf, nil, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// OCR runs the Tesseract fallback. Only worth calling when Classify reported
// RouteScanned: there is no text layer for the decoder to repair.
func (c *Client) OCR(ctx context.Context, filename string, pdf []byte, langs string) (*OCRResult, error) {
	extra := map[string]string{}
	if langs != "" {
		extra["langs"] = langs
	}
	var out OCRResult
	if err := c.postJSON(ctx, "/ocr", filename, pdf, extra, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// FixedPDF fetches the corrected /ToUnicode PDF for a job — the same document
// with a text layer that copies and searches as real Bangla. Type0 route only;
// anything else returns an error, so check Meta.FixedPDFURL first.
func (c *Client) FixedPDF(ctx context.Context, jobID string) ([]byte, error) {
	if !c.Configured() {
		return nil, fmt.Errorf("%w: TAX_PARSER_URL is not set", ErrUnavailable)
	}
	req, err := c.newRequest(ctx, http.MethodGet, "/jobs/"+jobID+"/fixed.pdf", nil, "")
	if err != nil {
		return nil, err
	}
	resp, err := c.do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	return io.ReadAll(resp.Body)
}

// Maximum length of a single NDJSON line. One page of spans on a dense table is
// comfortably past bufio.Scanner's 64KB default, which would otherwise fail the
// stream mid-document with a bare "token too long".
const maxLineBytes = 8 << 20 // 8 MiB

// Parse streams /parse and invokes onPage for each page as it arrives.
//
// The sidecar emits NDJSON — a `meta` line, then one `page` line per page, then
// `done` — specifically so a 40-page statement reports real progress instead of
// going quiet for a minute. Returning an error from onPage aborts the stream.
//
// Meta is returned even when the route is not importable (scanned/empty/
// unknown-encoding); in that case no page callback fires. Check
// Importable(meta.Route) rather than treating it as a failure.
func (c *Client) Parse(ctx context.Context, filename string, pdf []byte, onPage func(Page) error) (*Meta, error) {
	if !c.Configured() {
		return nil, fmt.Errorf("%w: TAX_PARSER_URL is not set", ErrUnavailable)
	}
	body, contentType, err := uploadBody(filename, pdf, nil)
	if err != nil {
		return nil, err
	}
	req, err := c.newRequest(ctx, http.MethodPost, "/parse", body, contentType)
	if err != nil {
		return nil, err
	}
	resp, err := c.do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	scanner := bufio.NewScanner(resp.Body)
	scanner.Buffer(make([]byte, 0, 64<<10), maxLineBytes)

	var meta *Meta
	sawDone := false
	for scanner.Scan() {
		line := bytes.TrimSpace(scanner.Bytes())
		if len(line) == 0 {
			continue
		}
		var probe struct {
			Type string `json:"type"`
		}
		if err = json.Unmarshal(line, &probe); err != nil {
			return meta, fmt.Errorf("tax parser: malformed NDJSON line: %w", err)
		}
		switch probe.Type {
		case "meta":
			var m Meta
			if err = json.Unmarshal(line, &m); err != nil {
				return nil, fmt.Errorf("tax parser: bad meta line: %w", err)
			}
			meta = &m
		case "page":
			if onPage == nil {
				continue
			}
			var p Page
			if err = json.Unmarshal(line, &p); err != nil {
				return meta, fmt.Errorf("tax parser: bad page line: %w", err)
			}
			if err = onPage(p); err != nil {
				return meta, err
			}
		case "done":
			sawDone = true
		}
	}
	if err = scanner.Err(); err != nil {
		// A truncated stream must not look like a complete one, or a partial
		// import gets committed as if it were the whole statement.
		return meta, fmt.Errorf("%w: reading parse stream: %w", ErrUnavailable, err)
	}
	if meta == nil {
		return nil, fmt.Errorf("%w: parse stream carried no meta line", ErrUnavailable)
	}
	if !sawDone {
		return meta, fmt.Errorf("%w: parse stream ended without a done line", ErrUnavailable)
	}
	return meta, nil
}
