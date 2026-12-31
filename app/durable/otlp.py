"""Small OTLP/HTTP JSON adapter over the pinned OpenTelemetry SDK.

The air-gapped image has no protobuf exporter. Keep the protocol surface narrow
and mirror the Go allowlist. The request and its error response never enter logs.
"""
from http.client import HTTPConnection, HTTPException
import json
import re
import sys

from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from .otel_graph import _fields


def destination(endpoint):
    if endpoint == "http://otel-collector:4318/v1/traces":
        return "otel-collector", 4318
    route = re.fullmatch(r"http://(127\.0\.0\.1|\[::1\]):([1-9][0-9]{0,4})/v1/traces", endpoint)
    if not route or int(route[2]) > 65535:
        raise ValueError("unsupported OTLP endpoint")
    return route[1].strip("[]"), int(route[2])


def attribute(key, value):
    if isinstance(value, bool):
        item = {"boolValue": value}
    elif isinstance(value, int):
        item = {"intValue": str(value)}
    elif isinstance(value, float):
        item = {"doubleValue": value}
    else:
        item = {"stringValue": str(value)}
    return {"key": key, "value": item}


def encode(span):
    # OTLP/HTTP JSON uses hex IDs, integer enums and decimal strings for uint64.
    item = {
        "traceId": f"{span.context.trace_id:032x}",
        "spanId": f"{span.context.span_id:016x}",
        "name": span.name,
        "kind": 1,  # All local graph spans are INTERNAL.
        "startTimeUnixNano": str(span.start_time),
        "endTimeUnixNano": str(span.end_time),
        "attributes": [attribute(k, v) for k, v in span.attributes.items() if k in _fields],
        "status": {"code": span.status.status_code.value},
    }
    if span.parent is not None:
        item["parentSpanId"] = f"{span.parent.span_id:016x}"
    return item


class Collector(SpanExporter):
    def __init__(self, endpoint):
        self.host, self.port = destination(endpoint)

    def export(self, spans):
        # HTTPConnection ignores proxy variables and never follows redirects.
        conn = HTTPConnection(self.host, self.port, timeout=1)
        try:
            resource = {"attributes": [attribute("service.name", "fieldtrace.graph")]}
            scope = {"scope": {"name": "fieldtrace.graph"}, "spans": [encode(s) for s in spans]}
            body = {"resourceSpans": [{"resource": resource, "scopeSpans": [scope]}]}
            conn.request("POST", "/v1/traces", json.dumps(body, allow_nan=False).encode(),
                         headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status == 200:
                payload = response.read(65537)
                if len(payload) <= 65536:
                    result = json.loads(payload)
                    if isinstance(result, dict) and not result.get("partialSuccess"):
                        return SpanExportResult.SUCCESS
        except (OSError, HTTPException, ValueError, TypeError, RecursionError):
            pass
        finally:
            conn.close()
        print("graph.otlp_export_failed", file=sys.stderr)
        return SpanExportResult.FAILURE

    def shutdown(self):
        pass


def add_processor(provider, endpoint):
    provider.add_span_processor(BatchSpanProcessor(
        Collector(endpoint), max_queue_size=256, max_export_batch_size=32,
        schedule_delay_millis=500, export_timeout_millis=1000,
    ))
