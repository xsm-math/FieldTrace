package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"strconv"
	"sync/atomic"
	"time"

	"go.opentelemetry.io/otel/codes"
	sdk "go.opentelemetry.io/otel/sdk/trace"
)

// The offline build ships only the OTel SDK. This exporter implements the
// trace-only JSON subset of https://opentelemetry.io/docs/specs/otlp/ .
type otlpHTTP struct {
	endpoint string
	client   *http.Client
}

var (
	errOTLPEndpoint = errors.New("invalid local trace collector")
	errOTLPNetwork  = errors.New("local trace collector unavailable")
	errOTLPResponse = errors.New("otlp batch not fully accepted")
	exportFailures  atomic.Uint64
)

func newOTLP(raw string) (*otlpHTTP, error) {
	u, err := url.Parse(raw)
	if err != nil || raw != "http://"+u.Host+"/v1/traces" {
		return nil, errOTLPEndpoint
	}
	port, err := strconv.ParseUint(u.Port(), 10, 16)
	if err != nil || port == 0 || strconv.FormatUint(port, 10) != u.Port() || (u.Hostname() != "127.0.0.1" && u.Hostname() != "::1" && u.Host != "otel-collector:4318") {
		return nil, errOTLPEndpoint
	}
	return &otlpHTTP{endpoint: raw, client: &http.Client{
		Transport:     &http.Transport{MaxConnsPerHost: 1, IdleConnTimeout: 30 * time.Second},
		Timeout:       1500 * time.Millisecond,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}, nil
}

type wireObject = map[string]any

func otlpAttribute(k string, v any) wireObject {
	data := wireObject{}
	switch value := v.(type) {
	case bool:
		data["boolValue"] = value
	case string:
		data["stringValue"] = value
	case int64:
		data["intValue"] = strconv.FormatInt(value, 10)
	default:
		return nil
	}
	return wireObject{"key": k, "value": data}
}

func spanJSON(s sdk.ReadOnlySpan) wireObject {
	attrs := []wireObject{}
	for k, v := range traceFields(s) {
		if kv := otlpAttribute(k, v); kv != nil {
			attrs = append(attrs, kv)
		}
	}
	status := 0
	switch s.Status().Code {
	case codes.Ok:
		status = 1
	case codes.Error:
		status = 2
	}
	row := wireObject{
		"traceId": s.SpanContext().TraceID().String(), "spanId": s.SpanContext().SpanID().String(),
		"name": s.Name(), "kind": int(s.SpanKind()),
		"startTimeUnixNano": strconv.FormatInt(s.StartTime().UnixNano(), 10),
		"endTimeUnixNano":   strconv.FormatInt(s.EndTime().UnixNano(), 10),
		"attributes":        attrs, "status": wireObject{"code": status},
	}
	if s.Parent().IsValid() {
		row["parentSpanId"] = s.Parent().SpanID().String()
	}
	return row
}

func (o *otlpHTTP) ExportSpans(ctx context.Context, spans []sdk.ReadOnlySpan) (err error) {
	defer func() {
		if err != nil {
			exportFailures.Add(1)
			slog.Warn("otlp.export_failed", "batch_size", len(spans), "error.type", safeError(err))
		}
	}()
	rows := make([]wireObject, 0, len(spans))
	for _, s := range spans {
		rows = append(rows, spanJSON(s))
	}
	data, err := json.Marshal(wireObject{"resourceSpans": []wireObject{{
		"resource":   wireObject{"attributes": []wireObject{otlpAttribute("service.name", "fieldtrace."+role())}},
		"scopeSpans": []wireObject{{"scope": wireObject{"name": scopeName}, "spans": rows}},
	}}})
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, o.endpoint, bytes.NewReader(data))
	if err != nil {
		return errOTLPEndpoint
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := o.client.Do(req)
	if err != nil {
		return errOTLPNetwork
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return errOTLPResponse
	}
	// Never log collector-provided bodies. A partial failure must not cause
	// retries of already accepted spans. Local JSONL remains the audit source.
	var ack struct {
		PartialSuccess struct {
			Rejected json.Number `json:"rejectedSpans"`
		} `json:"partialSuccess"`
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 32769))
	if err != nil || len(body) > 32768 || bytes.Equal(bytes.TrimSpace(body), []byte("null")) || json.Unmarshal(body, &ack) != nil || (ack.PartialSuccess.Rejected != "" && ack.PartialSuccess.Rejected != "0") {
		return errOTLPResponse
	}
	return nil
}

func (o *otlpHTTP) Shutdown(context.Context) error { o.client.CloseIdleConnections(); return nil }
