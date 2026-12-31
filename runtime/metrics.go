package main

import (
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Each process exports only local histogram observations. All dynamic task,
// repo, trace and worker identifiers stay out of the metric label space.
var latencyBounds = [...]time.Duration{
	time.Millisecond, 5 * time.Millisecond, 10 * time.Millisecond, 50 * time.Millisecond,
	100 * time.Millisecond, 250 * time.Millisecond, 500 * time.Millisecond,
	time.Second, 2 * time.Second, 5 * time.Second, 10 * time.Second, 30 * time.Second, 120 * time.Second,
}

type histogram struct {
	mu        sync.Mutex
	buckets   [len(latencyBounds)]uint64
	n, failed uint64
	total     time.Duration
}

func (h *histogram) observe(d time.Duration, failed bool) {
	h.mu.Lock()
	defer h.mu.Unlock()
	for i, upper := range latencyBounds {
		if d <= upper {
			h.buckets[i]++
		}
	}
	h.total += d
	h.n++
	if failed {
		h.failed++
	}
}

func (h *histogram) write(b *strings.Builder, name, labels string) uint64 {
	h.mu.Lock()
	defer h.mu.Unlock()
	comma, tail := "", ""
	if labels != "" {
		comma = ","
		tail = "{" + labels + "}"
	}
	for i, upper := range latencyBounds {
		le := strconv.FormatFloat(upper.Seconds(), 'f', -1, 64)
		fmt.Fprintf(b, "%s_bucket{%s%sle=%q} %d\n", name, labels, comma, le, h.buckets[i])
	}
	fmt.Fprintf(b, "%s_bucket{%s%sle=\"+Inf\"} %d\n", name, labels, comma, h.n)
	fmt.Fprintf(b, "%s_count%s %d\n%s_sum%s %g\n", name, tail, h.n, name, tail, h.total.Seconds())
	return h.failed
}

var admissionWait, apiAdmit, outboxPublish histogram

func observeAdmissionWait(d time.Duration) { admissionWait.observe(d, false) }
func observeSpan(name string, d time.Duration, failed bool) {
	switch name {
	case "api.admit":
		apiAdmit.observe(d, failed)
	case "outbox.publish":
		outboxPublish.observe(d, failed)
	}
}

func writeHistograms(b *strings.Builder) {
	b.WriteString("# TYPE fieldtrace_admission_wait_seconds histogram\n")
	admissionWait.write(b, "fieldtrace_admission_wait_seconds", "")
	b.WriteString("# TYPE fieldtrace_span_duration_seconds histogram\n")
	failAdmit := apiAdmit.write(b, "fieldtrace_span_duration_seconds", `operation="api.admit"`)
	failPublish := outboxPublish.write(b, "fieldtrace_span_duration_seconds", `operation="outbox.publish"`)
	b.WriteString("# TYPE fieldtrace_span_errors_total counter\n")
	fmt.Fprintf(b, "fieldtrace_span_errors_total{operation=\"api.admit\"} %d\n", failAdmit)
	fmt.Fprintf(b, "fieldtrace_span_errors_total{operation=\"outbox.publish\"} %d\n", failPublish)
}

// Keep task/event samples bounded even on a long-lived installation.
// Current statuses are distinct from recent history. Count physical model
// returns, including an uncertain return whose receipt was not committed.
const metricsQuery = `
WITH recent AS (
 SELECT status,extract(epoch FROM ended_at-created_at)::float8 AS duration
 FROM ft_tasks WHERE ended_at IS NOT NULL ORDER BY ended_at DESC LIMIT 512
), events AS (
 SELECT kind,fence,detail FROM ft_events ORDER BY id DESC LIMIT 4096
)
SELECT
 (SELECT count(*) FROM ft_tasks WHERE status='queued'),
 (SELECT count(*) FROM ft_tasks WHERE status='running'),
 (SELECT count(*) FROM ft_outbox WHERE published_at IS NULL),
 (SELECT greatest(0,extract(epoch FROM statement_timestamp()-min(ready_at)))::float8
    FROM ft_outbox WHERE published_at IS NULL),
 (SELECT count(*) FROM ft_workers WHERE subscribed AND seen_at>statement_timestamp()-interval '7 seconds'),
 (SELECT count(*) FROM recent),
 (SELECT count(*) FROM recent WHERE status='succeeded'),
 (SELECT coalesce(percentile_cont(0.95) WITHIN GROUP(ORDER BY duration),0) FROM recent),
 count(*),
 count(*) FILTER (WHERE kind='lease_expired'),
 count(*) FILTER (WHERE kind='claimed' AND fence>1),
 count(*) FILTER (WHERE kind='receipt_reused'),
 count(*) FILTER (WHERE kind='duplicate'),
 count(*) FILTER (WHERE kind='model_return' AND detail->>'mode'='qwen'),
 coalesce(sum((detail->>'tokens')::bigint) FILTER (
    WHERE kind='model_return' AND detail->>'mode'='qwen' AND detail->>'tokens' ~ '^[0-9]{1,9}$'),0)::bigint
FROM events`

func (s *store) metrics(ctx context.Context) (string, error) {
	var queued, running, pending, workers, tasks, succeeded, events, expired, retries, reused, duplicates, calls, tokens int64
	var oldest, p95 float64
	stat := s.Stat()
	err := s.QueryRow(ctx, metricsQuery).Scan(&queued, &running, &pending, &oldest, &workers, &tasks, &succeeded, &p95,
		&events, &expired, &retries, &reused, &duplicates, &calls, &tokens)
	if err != nil {
		return "", err
	}
	var b strings.Builder
	writeHistograms(&b)
	point := func(name, kind string, value any) {
		fmt.Fprintf(&b, "# TYPE fieldtrace_%s %s\nfieldtrace_%s %v\n", name, kind, name, value)
	}
	point("pg_acquired", "gauge", stat.AcquiredConns())
	point("pg_max", "gauge", stat.MaxConns())
	point("pg_wait_seconds_total", "counter", stat.EmptyAcquireWaitTime().Seconds())
	point("pg_cancelled_total", "counter", stat.CanceledAcquireCount())
	point("otlp_batch_errors_total", "counter", exportFailures.Load())
	ready := 0
	if pubReady.Load() {
		ready = 1
	}
	point("publisher_ready", "gauge", ready)
	point("workers_ready", "gauge", workers)
	point("outbox_pending", "gauge", pending)
	point("outbox_oldest_seconds", "gauge", oldest)
	b.WriteString("# TYPE fieldtrace_tasks gauge\n")
	fmt.Fprintf(&b, "fieldtrace_tasks{state=\"queued\"} %d\nfieldtrace_tasks{state=\"running\"} %d\n", queued, running)
	point("recent_terminal_tasks", "gauge", tasks)
	point("recent_succeeded", "gauge", succeeded)
	point("task_p95_seconds", "gauge", p95)
	point("recent_events", "gauge", events)
	point("lease_expirations", "gauge", expired)
	point("repeat_claims", "gauge", retries)
	point("receipt_reuses", "gauge", reused)
	point("duplicate_deliveries", "gauge", duplicates)
	point("model_returns", "gauge", calls)
	point("model_tokens", "gauge", tokens)
	return b.String(), nil
}

func (s *store) registerMetrics(mux *http.ServeMux) {
	// One scrape at a time per API process. Do not let concurrent scrapes
	// monopolize pool capacity needed for task admissions or recovery.
	active := make(chan struct{}, 1)
	mux.HandleFunc("GET /metrics", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		select {
		case active <- struct{}{}:
			defer func() { <-active }()
		default:
			http.Error(w, "scrape in progress", http.StatusServiceUnavailable)
			return
		}
		ctx, stop := context.WithTimeout(r.Context(), 900*time.Millisecond)
		defer stop()
		data, err := s.metrics(ctx)
		if err != nil {
			slog.Warn("metrics.scrape", "error.type", safeError(err))
			http.Error(w, "metrics unavailable", http.StatusServiceUnavailable)
			return
		}
		w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
		_, _ = w.Write([]byte(data))
	})
}
