package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"sync"
	"time"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/sdk/resource"
	sdk "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
)

// One allowlist for the file, structured log and optional OTLP exporter. Never
// copy span events, raw exception text, resources, SQL or model inputs.
func traceFields(s sdk.ReadOnlySpan) map[string]any {
	attrs := map[string]any{}
	for _, a := range s.Attributes() {
		switch a.Key {
		case "task_id", "worker_id", "mode", "fence", "retry", "error.type":
			attrs[string(a.Key)] = a.Value.AsInterface()
		}
	}
	return attrs
}

type localExporter struct {
	mu sync.Mutex
	f  *os.File
}

func (l *localExporter) ExportSpans(_ context.Context, spans []sdk.ReadOnlySpan) error {
	for _, s := range spans {
		attrs := traceFields(s)
		parent := ""
		if s.Parent().IsValid() {
			parent = s.Parent().SpanID().String()
		}
		traceID, spanID := s.SpanContext().TraceID().String(), s.SpanContext().SpanID().String()
		took := s.EndTime().Sub(s.StartTime())
		failed := s.Status().Code == codes.Error
		observeSpan(s.Name(), took, failed)
		status, level := "OK", slog.LevelInfo
		if failed {
			status, level = "ERROR", slog.LevelWarn
		}
		slog.Log(context.Background(), level, s.Name(), "trace_id", traceID, "span_id", spanID,
			"task_id", attrs["task_id"], "duration_ms", float64(took.Microseconds())/1000,
			"status", status, "attributes", attrs)
		if l.f != nil {
			l.mu.Lock()
			err := json.NewEncoder(l.f).Encode(map[string]any{
				"trace_id": traceID, "span_id": spanID, "parent_span_id": parent,
				"name": s.Name(), "start_ns": s.StartTime().UnixNano(),
				"end_ns": s.EndTime().UnixNano(), "attributes": attrs, "status": status,
			})
			l.mu.Unlock()
			if err != nil {
				return fmt.Errorf("span write: %s", safeError(err))
			}
		}
	}
	return nil
}

func (l *localExporter) Shutdown(context.Context) error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.f != nil {
		return l.f.Close()
	}
	return nil
}

const scopeName = "fieldtrace.runtime"

var tracer trace.Tracer = noop.NewTracerProvider().Tracer(scopeName)

func newTraceProvider(dir, endpoint string) (*sdk.TracerProvider, error) {
	local := &localExporter{}
	options := []sdk.TracerProviderOption{sdk.WithResource(resource.Empty()), sdk.WithSyncer(local)}
	if endpoint != "" {
		dest, err := newOTLP(endpoint)
		if err != nil {
			return nil, err
		}
		options = append(options, sdk.WithBatcher(dest,
			sdk.WithMaxQueueSize(256), sdk.WithMaxExportBatchSize(64),
			sdk.WithBatchTimeout(200*time.Millisecond), sdk.WithExportTimeout(1500*time.Millisecond)))
	}
	if dir != "" {
		if err := os.MkdirAll(dir, 0700); err != nil {
			return nil, err
		}
		var err error
		local.f, err = os.OpenFile(filepath.Join(dir, fmt.Sprintf("go-%d.jsonl", os.Getpid())), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
		if err != nil {
			return nil, err
		}
	}
	return sdk.NewTracerProvider(options...), nil
}

func tracing(ctx context.Context) (func(), error) {
	tp, err := newTraceProvider(os.Getenv("FT_TRACE_DIR"), os.Getenv("FT_OTLP_TRACES_ENDPOINT"))
	if err != nil {
		return nil, err
	}
	tracer = tp.Tracer(scopeName)
	return func() {
		tail, cancel := context.WithTimeout(context.WithoutCancel(ctx), 2*time.Second)
		defer cancel()
		if err := tp.Shutdown(tail); err != nil {
			slog.Warn("trace.shutdown", "error.type", safeError(err))
		}
	}, nil
}

func header(ctx context.Context) string {
	c := propagation.MapCarrier{}
	propagation.TraceContext{}.Inject(ctx, c)
	return c.Get("traceparent")
}

func begin(ctx context.Context, name, id, parent string, attrs ...attribute.KeyValue) (context.Context, trace.Span) {
	if parent != "" {
		ctx = propagation.TraceContext{}.Extract(ctx, propagation.MapCarrier{"traceparent": parent})
	}
	return tracer.Start(ctx, name, trace.WithAttributes(append(attrs, attribute.String("task_id", id))...))
}

func finish(span trace.Span, err error) {
	if err != nil {
		span.SetStatus(codes.Error, "")
		span.SetAttributes(attribute.String("error.type", safeError(err)))
	} else {
		span.SetStatus(codes.Ok, "")
	}
	span.End()
}

func attemptLogger(ctx context.Context, j *job) *slog.Logger {
	sc := trace.SpanContextFromContext(ctx)
	return slog.With("task_id", j.ID, "worker_id", j.Worker, "fence", j.Fence, "trace_id", sc.TraceID().String(), "span_id", sc.SpanID().String())
}

func startAttempt(c context.Context, j *job) (context.Context, func(error)) {
	ctx, span := begin(c, "worker.attempt", j.ID, j.Parent, attribute.String("worker_id", j.Worker), attribute.String("mode", j.Mode), attribute.Int64("fence", j.Fence), attribute.Bool("retry", j.Fence > 1))
	j.Parent = header(ctx)
	return ctx, func(err error) { finish(span, err) }
}
