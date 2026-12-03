package taxparser

import (
	"context"
	"errors"
	"fmt"
	"io"
	"mime"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// The real Bijoy decode: ASCII bytes in SutonnyMJ that only look Bangla, and
// what the sidecar returns for them. Verified against services/tax_parser.
const bijoyDecoded = "আমি বাংলা\nব্যাংক বিবরণী\nমোট টাকা ১,২৩,৪৫৬.৭৮\nAccount Statement 2025"

func newTestClient(t *testing.T, h http.HandlerFunc) *Client {
	t.Helper()
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	return NewClient(srv.URL, "test-key", 10*time.Second)
}

func TestImportable(t *testing.T) {
	// The three undecodable routes each need their own message to the user;
	// treating them as importable would post garbage.
	cases := map[string]bool{
		RouteType0: true, RouteBijoy: true, RouteUnicode: true,
		RouteScanned: false, RouteEmpty: false, RouteUnknownEncoding: false,
		"": false,
	}
	for route, want := range cases {
		if got := Importable(route); got != want {
			t.Errorf("Importable(%q) = %v, want %v", route, got, want)
		}
	}
}

func TestParseStreamsPagesAndMeta(t *testing.T) {
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-API-Key") != "test-key" {
			t.Errorf("missing shared secret, got %q", r.Header.Get("X-API-Key"))
		}
		w.Header().Set("Content-Type", "application/x-ndjson")
		fmt.Fprintln(w, `{"type":"meta","job_id":"abc123","route":"bijoy","family":null,"decodable":true,"needs_ocr":false,"fixed_pdf_url":null}`)
		fmt.Fprintf(w, "{\"type\":\"page\",\"page\":1,\"width\":595.3,\"height\":841.9,\"text\":%q,\"spans\":[{\"text\":\"আমি বাংলা\",\"x\":60,\"y\":70.9,\"w\":85.2,\"h\":16,\"size\":16,\"font\":\"SutonnyMJ\"}]}\n", bijoyDecoded)
		fmt.Fprintln(w, `{"type":"page","page":2,"width":595.3,"height":841.9,"text":"second","spans":[]}`)
		fmt.Fprintln(w, `{"type":"done"}`)
	})

	var pages []Page
	meta, err := c.Parse(context.Background(), "stmt.pdf", []byte("%PDF-1.4"), func(p Page) error {
		pages = append(pages, p)
		return nil
	})
	if err != nil {
		t.Fatalf("Parse: %v", err)
	}
	if meta.Route != RouteBijoy || meta.JobID != "abc123" || !meta.Decodable {
		t.Errorf("meta = %+v", meta)
	}
	if meta.NeedsOCR {
		t.Error("bijoy route must not ask for OCR")
	}
	if len(pages) != 2 {
		t.Fatalf("got %d pages, want 2", len(pages))
	}
	if pages[0].Text != bijoyDecoded {
		t.Errorf("page 1 text = %q", pages[0].Text)
	}
	// The bbox is the whole point of keeping spans — a review screen highlights
	// the line a figure came from.
	if len(pages[0].Spans) != 1 || pages[0].Spans[0].W == 0 {
		t.Errorf("page 1 spans = %+v", pages[0].Spans)
	}
}

func TestParseRejectsTruncatedStream(t *testing.T) {
	// A stream that stops after page 1 with no `done` line. Accepting it would
	// commit a partial statement as though it were the whole document.
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintln(w, `{"type":"meta","job_id":"j","route":"bijoy","decodable":true}`)
		fmt.Fprintln(w, `{"type":"page","page":1,"text":"partial","spans":[]}`)
	})

	meta, err := c.Parse(context.Background(), "stmt.pdf", []byte("%PDF"), nil)
	if err == nil {
		t.Fatal("expected an error for a stream with no done line")
	}
	if !errors.Is(err, ErrUnavailable) {
		t.Errorf("want ErrUnavailable, got %v", err)
	}
	// Meta is still returned so a caller can report what was known.
	if meta == nil || meta.Route != RouteBijoy {
		t.Errorf("meta = %+v", meta)
	}
}

func TestParseUndecodableRouteYieldsMetaAndNoPages(t *testing.T) {
	// A scan is not a failure — it is a route that needs OCR, and the caller
	// must be able to tell the difference.
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintln(w, `{"type":"meta","job_id":"j","route":"scanned","decodable":false,"needs_ocr":true}`)
		fmt.Fprintln(w, `{"type":"done"}`)
	})

	called := 0
	meta, err := c.Parse(context.Background(), "scan.pdf", []byte("%PDF"), func(Page) error {
		called++
		return nil
	})
	if err != nil {
		t.Fatalf("Parse: %v", err)
	}
	if called != 0 {
		t.Errorf("page callback fired %d times for an undecodable route", called)
	}
	if Importable(meta.Route) || !meta.NeedsOCR {
		t.Errorf("meta = %+v", meta)
	}
}

func TestParsePropagatesCallbackError(t *testing.T) {
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintln(w, `{"type":"meta","job_id":"j","route":"bijoy","decodable":true}`)
		fmt.Fprintln(w, `{"type":"page","page":1,"text":"x","spans":[]}`)
		fmt.Fprintln(w, `{"type":"page","page":2,"text":"y","spans":[]}`)
		fmt.Fprintln(w, `{"type":"done"}`)
	})

	sentinel := errors.New("db write failed")
	seen := 0
	if _, err := c.Parse(context.Background(), "s.pdf", []byte("%PDF"), func(Page) error {
		seen++
		return sentinel
	}); !errors.Is(err, sentinel) {
		t.Fatalf("want the callback error back, got %v", err)
	}
	if seen != 1 {
		t.Errorf("stream kept going after the callback failed (%d pages)", seen)
	}
}

func TestParseHandlesLongLines(t *testing.T) {
	// One page of spans on a dense statement table blows past bufio.Scanner's
	// 64KB default, which would fail mid-document with "token too long".
	big := strings.Repeat("আমি বাংলা ", 20000) // ~600 KB of UTF-8
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintln(w, `{"type":"meta","job_id":"j","route":"bijoy","decodable":true}`)
		fmt.Fprintf(w, "{\"type\":\"page\",\"page\":1,\"text\":%q,\"spans\":[]}\n", big)
		fmt.Fprintln(w, `{"type":"done"}`)
	})

	var got string
	if _, err := c.Parse(context.Background(), "s.pdf", []byte("%PDF"), func(p Page) error {
		got = p.Text
		return nil
	}); err != nil {
		t.Fatalf("Parse: %v", err)
	}
	if got != big {
		t.Errorf("long page text truncated: got %d bytes, want %d", len(got), len(big))
	}
}

func TestClassifySendsMultipartAndDecodes(t *testing.T) {
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		_, params, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
		if err != nil {
			t.Fatalf("content type: %v", err)
		}
		mr := multipart.NewReader(r.Body, params["boundary"])
		part, err := mr.NextPart()
		if err != nil {
			t.Fatalf("next part: %v", err)
		}
		if part.FormName() != "file" {
			t.Errorf("form field = %q, want \"file\"", part.FormName())
		}
		body, _ := io.ReadAll(part)
		if string(body) != "%PDF-1.4 fake" {
			t.Errorf("uploaded bytes = %q", body)
		}
		fmt.Fprint(w, `{"job_id":"j1","route":"type0","family":"kalpurush","page_count":3}`)
	})

	got, err := c.Classify(context.Background(), "stmt.pdf", []byte("%PDF-1.4 fake"))
	if err != nil {
		t.Fatalf("Classify: %v", err)
	}
	if got.Route != RouteType0 || got.Family != "kalpurush" || got.PageCount != 3 {
		t.Errorf("got %+v", got)
	}
}

func TestStructureDecodesTableRows(t *testing.T) {
	// A bank statement IS a table; the sidecar fills the cells in reading order
	// so the caller parses rows instead of guessing column boundaries.
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"job_id":"j","title":"stmt.pdf","route":"bijoy","decodable":true,"page_count":1,
			"pages":[{"page":1,"width":595,"height":842,"blocks":[
				{"kind":"table","x":40,"y":100,"w":500,"h":200,
				 "rows":[["তারিখ","বিবরণ","জমা"],["০১/০৭/২০২৫","বেতন","৫০,০০০.০০"]]},
				{"kind":"heading","x":40,"y":60,"w":200,"h":20,"level":1,"text":"ব্যাংক বিবরণী","spans":[]}
			]}]}`)
	})

	doc, err := c.Structure(context.Background(), "stmt.pdf", []byte("%PDF"))
	if err != nil {
		t.Fatalf("Structure: %v", err)
	}
	if len(doc.Pages) != 1 || len(doc.Pages[0].Blocks) != 2 {
		t.Fatalf("doc = %+v", doc)
	}
	table := doc.Pages[0].Blocks[0]
	if table.Kind != "table" || len(table.Rows) != 2 {
		t.Fatalf("table block = %+v", table)
	}
	if table.Rows[1][2] != "৫০,০০০.০০" {
		t.Errorf("amount cell = %q", table.Rows[1][2])
	}
	if doc.Pages[0].Blocks[1].Text != "ব্যাংক বিবরণী" {
		t.Errorf("heading = %q", doc.Pages[0].Blocks[1].Text)
	}
}

func TestErrorsCarryTheSidecarDetail(t *testing.T) {
	// "23 pages exceeds the 200-page limit" is worth showing the user; a bare
	// status code is not.
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusRequestEntityTooLarge)
		fmt.Fprint(w, `{"detail":"412 pages exceeds the 200-page limit"}`)
	})

	_, err := c.Classify(context.Background(), "big.pdf", []byte("%PDF"))
	if err == nil {
		t.Fatal("expected an error")
	}
	if !strings.Contains(err.Error(), "exceeds the 200-page limit") {
		t.Errorf("detail lost: %v", err)
	}
	if errors.Is(err, ErrUnavailable) {
		t.Error("a 413 is the caller's fault, not an outage")
	}
}

func TestServerErrorsAreUnavailable(t *testing.T) {
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusBadGateway)
		fmt.Fprint(w, `{"detail":"upstream boom"}`)
	})

	if _, err := c.Classify(context.Background(), "s.pdf", []byte("%PDF")); !errors.Is(err, ErrUnavailable) {
		t.Errorf("want ErrUnavailable so the handler can answer 503, got %v", err)
	}
}

func TestUnconfiguredClientIsUnavailableNotPanic(t *testing.T) {
	// An empty TAX_PARSER_URL leaves document import switched off; the rest of
	// the wallet must keep working.
	c := NewClient("", "", 0)
	if c.Configured() {
		t.Fatal("empty base URL must not count as configured")
	}
	if _, err := c.Classify(context.Background(), "s.pdf", []byte("%PDF")); !errors.Is(err, ErrUnavailable) {
		t.Errorf("want ErrUnavailable, got %v", err)
	}
	if _, err := c.Parse(context.Background(), "s.pdf", []byte("%PDF"), nil); !errors.Is(err, ErrUnavailable) {
		t.Errorf("want ErrUnavailable, got %v", err)
	}
}

func TestFixedPDFFetchesBytes(t *testing.T) {
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/jobs/abc123/fixed.pdf" {
			t.Errorf("path = %q", r.URL.Path)
		}
		w.Header().Set("Content-Type", "application/pdf")
		fmt.Fprint(w, "%PDF-1.7 corrected")
	})

	got, err := c.FixedPDF(context.Background(), "abc123")
	if err != nil {
		t.Fatalf("FixedPDF: %v", err)
	}
	if string(got) != "%PDF-1.7 corrected" {
		t.Errorf("got %q", got)
	}
}

func TestOCRSendsLangsAndDecodes(t *testing.T) {
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		if err := r.ParseMultipartForm(1 << 20); err != nil {
			t.Fatalf("parse form: %v", err)
		}
		if got := r.FormValue("langs"); got != "ben+eng" {
			t.Errorf("langs = %q, want ben+eng", got)
		}
		fmt.Fprint(w, `{"page_count":1,"pages":[{"page":1,"text":"আমি"}],"full_text":"আমি","engine":"tesseract 5.3.0"}`)
	})

	got, err := c.OCR(context.Background(), "scan.pdf", []byte("%PDF"), "ben+eng")
	if err != nil {
		t.Fatalf("OCR: %v", err)
	}
	if got.FullText != "আমি" || got.PageCount != 1 {
		t.Errorf("got %+v", got)
	}
}

func TestHealthReportsMissingReferenceFonts(t *testing.T) {
	// Losing the bundled TTFs does not stop the sidecar; it silently degrades
	// every Type0 rebuild, so the count is worth surfacing.
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"status":"ok","service":"tax-parser","reference_fonts_available":10,"reference_fonts_missing":["nikosh2","bensen"]}`)
	})

	got, err := c.Health(context.Background())
	if err != nil {
		t.Fatalf("Health: %v", err)
	}
	if got.ReferenceFontsAvailable != 10 || len(got.ReferenceFontsMissing) != 2 {
		t.Errorf("got %+v", got)
	}
}

func TestRequestsCarryTheContext(t *testing.T) {
	// An already-cancelled context must fail before the request goes out. This
	// is what catches a client built with http.NewRequest instead of
	// http.NewRequestWithContext — without the context threaded through, a
	// cancelled import would keep decoding server-side.
	reached := false
	c := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		reached = true
		fmt.Fprintln(w, `{"type":"meta","job_id":"j","route":"bijoy","decodable":true}`)
		fmt.Fprintln(w, `{"type":"done"}`)
	})

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	if _, err := c.Parse(ctx, "s.pdf", []byte("%PDF"), nil); !errors.Is(err, context.Canceled) {
		t.Errorf("want context.Canceled, got %v", err)
	}
	if _, err := c.Classify(ctx, "s.pdf", []byte("%PDF")); !errors.Is(err, context.Canceled) {
		t.Errorf("Classify: want context.Canceled, got %v", err)
	}
	if reached {
		t.Error("request was sent despite a cancelled context")
	}
}
