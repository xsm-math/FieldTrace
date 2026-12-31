package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sync"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	sdk "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
)

// No OTLP endpoint, resource attributes, events or SQL bodies leave the process.
type localExporter struct {
	mu sync.Mutex
	f  *os.File
}

func (l *localExporter) ExportSpans(_ context.Context, spans []sdk.ReadOnlySpan) error {
	l.mu.Lock()
	defer l.mu.Unlock()
	for _, s := range spans {
		attrs := map[string]any{}
		for _, a := range s.Attributes() {
			attrs[string(a.Key)] = a.Value.AsInterface()
		}
		parent := ""
		if s.Parent().IsValid() {
			parent = s.Parent().SpanID().String()
		}
		status := "OK"
		if s.Status().Code == codes.Error {
			status = "ERROR"
		}
		err := json.NewEncoder(l.f).Encode(map[string]any{
			"trace_id": s.SpanContext().TraceID().String(), "span_id": s.SpanContext().SpanID().String(),
			"parent_span_id": parent, "name": s.Name(), "start_ns": s.StartTime().UnixNano(),
			"end_ns": s.EndTime().UnixNano(), "attributes": attrs, "status": status,
		})
		if err != nil {
			return err
		}
	}
	return nil
}
func (l *localExporter) Shutdown(ctx context.Context) error {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.f.Close()
}

var tracer trace.Tracer = noop.NewTracerProvider().Tracer("cloud35")

func tracing(ctx context.Context) (func(), error) {
	dir := os.Getenv("FT_TRACE_DIR")
	if dir == "" {
		return func() {}, nil
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(filepath.Join(dir, fmt.Sprintf("go-%d.jsonl", os.Getpid())), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
	if err != nil {
		return nil, err
	}
	tp := sdk.NewTracerProvider(sdk.WithSyncer(&localExporter{f: f}))
	tracer = tp.Tracer("fieldtrace.cloud35")
	return func() { _ = tp.Shutdown(context.WithoutCancel(ctx)) }, nil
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
		span.SetAttributes(attribute.String("error.type", fmt.Sprintf("%T", err)))
	} else {
		span.SetStatus(codes.Ok, "")
	}
	span.End()
}
func startAttempt(c context.Context, j *job) (context.Context, func(error)) {
	ctx, span := begin(c, "worker.attempt", j.ID, j.Parent, attribute.String("worker_id", j.Worker), attribute.String("mode", j.Mode), attribute.Int64("fence", j.Fence), attribute.Bool("retry", j.Fence > 1))
	j.Parent = header(ctx)
	return ctx, func(err error) { finish(span, err) }
}
