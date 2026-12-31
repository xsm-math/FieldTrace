package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"go.opentelemetry.io/otel/attribute"
)

func TestTraceDestination(t *testing.T) {
	for _, url := range []string{"https://127.0.0.1:4318/v1/traces", "http://localhost:4318/v1/traces",
		"http://127.0.0.1:4318/v1/traces?query", "http://127.0.0.1:4318/v1/traces#extra",
		"http://user@127.0.0.1:4318/v1/traces", "http://127.0.0.1:0/v1/traces", "http://127.0.0.1:001/v1/traces",
		"http://127.0.0.1.example:4318/v1/traces", "http://otel-collector:80/v1/traces"} {
		if _, err := newOTLP(url); !errors.Is(err, errOTLPEndpoint) {
			t.Fatal("unsafe endpoint", url)
		}
	}
	for _, url := range []string{"http://127.0.0.1:4318/v1/traces", "http://[::1]:4318/v1/traces", "http://otel-collector:4318/v1/traces"} {
		o, err := newOTLP(url)
		if err != nil || o.client.Transport.(*http.Transport).Proxy != nil {
			t.Fatal("bad local endpoint", url)
		}
	}
}

func TestTraceRejectionAndNoRedirect(t *testing.T) {
	var redirected atomic.Bool
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/v1/traces":
			http.Redirect(w, r, "/redirect", http.StatusTemporaryRedirect)
		default:
			redirected.Store(true)
		}
	}))
	defer ts.Close()
	o, _ := newOTLP(ts.URL + "/v1/traces")
	if !errors.Is(o.ExportSpans(t.Context(), nil), errOTLPResponse) || redirected.Load() {
		t.Fatal("followed redirect")
	}
	rejected := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"partialSuccess":{"rejectedSpans":"1","errorMessage":"private"}}`)
	}))
	defer rejected.Close()
	o, _ = newOTLP(rejected.URL + "/v1/traces")
	if !errors.Is(o.ExportSpans(t.Context(), nil), errOTLPResponse) {
		t.Fatal("accepted partial failure")
	}
}

// Exercise actual OTel SDK processors and HTTP transport. Validate W3C parent
// propagation across attempts using independent background contexts.
func TestTraceRoundTrip(t *testing.T) {
	type wireRow struct {
		TraceID, SpanID, ParentSpanID, Name, StartTimeUnixNano, EndTimeUnixNano string
		Kind                                                                    int
		Status                                                                  struct{ Code int }
	}
	var rows []wireRow
	var mu sync.Mutex
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.URL.Path != "/v1/traces" || r.Header.Get("Content-Type") != "application/json" {
			t.Error("incorrect request")
		}
		data, err := io.ReadAll(r.Body)
		if err != nil || bytes.Contains(data, []byte("private")) {
			t.Error("invalid or unsanitized export")
		}
		var envelope struct {
			ResourceSpans []struct {
				ScopeSpans []struct{ Spans json.RawMessage }
			}
		}
		if json.Unmarshal(data, &envelope) != nil || len(envelope.ResourceSpans) != 1 || len(envelope.ResourceSpans[0].ScopeSpans) != 1 {
			t.Error("bad envelope")
			return
		}
		var chunk []json.RawMessage
		if json.Unmarshal(envelope.ResourceSpans[0].ScopeSpans[0].Spans, &chunk) != nil {
			t.Error("spans")
			return
		}
		mu.Lock()
		defer mu.Unlock()
		for _, item := range chunk {
			rows = append(rows, wireRow{})
			if json.Unmarshal(item, &rows[len(rows)-1]) != nil {
				t.Error("invalid span")
			}
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = io.WriteString(w, `{}`)
	}))
	defer ts.Close()
	dir := t.TempDir()
	var logs bytes.Buffer
	before, prev := slog.Default(), tracer
	defer func() { slog.SetDefault(before); tracer = prev }()
	slog.SetDefault(slog.New(slog.NewJSONHandler(&logs, nil)))
	tp, err := newTraceProvider(dir, ts.URL+"/v1/traces")
	if err != nil {
		t.Fatal(err)
	}
	tracer = tp.Tracer(scopeName)
	ctx, span := begin(t.Context(), "api.admit", "job", "", attribute.String("question", "private"))
	parent := header(ctx)
	finish(span, nil)
	for i := 1; i <= 2; i++ {
		j := &job{input: input{ID: "job", Mode: "mock"}, Fence: int64(i), Parent: parent}
		c, end := startAttempt(context.Background(), j)
		attemptLogger(c, j).Info("worker.claimed")
		if i == 1 {
			end(fmt.Errorf("private: %w", errStale))
		} else {
			end(nil)
		}
	}
	if err := tp.Shutdown(t.Context()); err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	defer mu.Unlock()
	if len(rows) != 3 || rows[0].ParentSpanID != "" || rows[1].Status.Code != 2 || rows[2].Status.Code != 1 {
		t.Fatal("span order or status", rows)
	}
	for i, v := range rows {
		if len(v.TraceID) != 32 || len(v.SpanID) != 16 || v.TraceID != rows[0].TraceID || v.Kind != 1 ||
			(i > 0 && v.ParentSpanID != rows[0].SpanID) || v.EndTimeUnixNano < v.StartTimeUnixNano || v.StartTimeUnixNano == "" {
			t.Fatal("trace continuity", rows)
		}
	}
	b, err := os.ReadFile(filepath.Join(dir, fmt.Sprintf("go-%d.jsonl", os.Getpid())))
	if err != nil {
		t.Fatal(err)
	}
	for _, payload := range []string{string(b), logs.String()} {
		if strings.Contains(payload, "private") || !strings.Contains(payload, rows[0].TraceID) || !strings.Contains(payload, "lease_lost") {
			t.Fatal("missing correlation or redaction")
		}
	}
	if safeError(&pgconn.PgError{Message: "private", Code: "23505"}) != "postgres_23505" {
		t.Fatal("database error not sanitized")
	}
}

func TestHistogramConsistency(t *testing.T) {
	var h histogram
	var wg sync.WaitGroup
	for i := range 16 {
		wg.Go(func() { h.observe(time.Duration(i)*time.Millisecond, i%2 == 0) })
	}
	wg.Wait()
	var b strings.Builder
	fail := h.write(&b, "sample", "")
	if fail != 8 || !strings.Contains(b.String(), "sample_bucket{le=\"0.005\"} 6\n") ||
		!strings.Contains(b.String(), "sample_bucket{le=\"+Inf\"} 16\nsample_count 16\n") {
		t.Fatal("inconsistent histogram", b.String())
	}
}

func TestMetricsSQL(t *testing.T) {
	s := isolated(t)
	scrape := func() string {
		r := httptest.NewRequest("GET", "/metrics", nil)
		r.Host = "127.0.0.1:18535"
		w := httptest.NewRecorder()
		s.routes().ServeHTTP(w, r)
		if w.Code != 200 || !strings.Contains(w.Header().Get("Content-Type"), "version=0.0.4") {
			t.Fatal("scrape", w.Code)
		}
		return w.Body.String()
	}
	if !strings.Contains(scrape(), "fieldtrace_task_p95_seconds 0\n") {
		t.Fatal("bad empty scrape")
	}
	const id = "private_task"
	if ok, err := s.submit(t.Context(), input{ID: id, Repo: "night", Mode: "qwen", Timeout: 120000}); err != nil || !ok {
		t.Fatal(err)
	}
	_, err := s.Exec(t.Context(), `INSERT INTO ft_events(task_id,kind,fence,detail) VALUES
	($1,'model_return',1,'{"mode":"qwen","tokens":75}'),
	($1,'model_return',1,'{"mode":"mock","tokens":80}'),
	($1,'lease_expired',1,'{}'), ($1,'claimed',2,'{}'),($1,'receipt_reused',2,'{}')`, id)
	if err != nil {
		t.Fatal(err)
	}
	out := scrape()
	for _, key := range []string{"tasks{state=\"queued\"} 1", "model_tokens 75", "model_returns 1", "lease_expirations 1", "repeat_claims 1", "receipt_reuses 1", "outbox_pending 1"} {
		if !strings.Contains(out, "fieldtrace_"+key+"\n") {
			t.Error("metric", key)
		}
	}
	if strings.Contains(out, id) {
		t.Fatal("task identifier in metrics")
	}
}
