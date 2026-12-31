"""Opt-in OpenTelemetry with allowlisted local sinks.

The local JSONL writer preserves completed children even if a worker is killed.
An optional, bounded OTLP queue must never hold a live task open for the collector.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys

_active = ContextVar("fieldtrace.otel", default=None)
_parent = re.compile("00-[a-f0-9]{32}-[a-f0-9]{16}-01")
_fields = {"task_id", "worker_id", "fence", "mode", "success", "error.type",
           "tool", "call_id", "tokens", "input_tokens", "output_tokens", "reused"}


@lru_cache(maxsize=8)
def _tracer(folder, worker):
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", worker):
        raise ValueError("invalid worker identifier")
    path = Path(folder) / f"python-{worker}-{os.getpid()}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)

    class Local(SpanExporter):
        def export(self, spans):
            try:
                with path.open("a", encoding="utf8", newline="\n") as stream:
                    for span in spans:
                        row = dict(trace_id=f"{span.context.trace_id:032x}",
                                   span_id=f"{span.context.span_id:016x}",
                                   parent_span_id=f"{span.parent.span_id:016x}",
                                   name=span.name, start_ns=span.start_time, end_ns=span.end_time,
                                   attributes={k: v for k, v in span.attributes.items() if k in _fields},
                                   status=span.status.status_code.name)
                        stream.write(json.dumps(row, separators=(",", ":"))+"\n")
                return SpanExportResult.SUCCESS
            except (OSError, TypeError, ValueError):
                print("graph.span_export_failed", file=sys.stderr)
                return SpanExportResult.FAILURE

    provider = TracerProvider(resource=Resource({"service.name": "fieldtrace.graph"}),
                              shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(Local()))
    endpoint = os.getenv("FT_OTLP_TRACES_ENDPOINT")
    if endpoint:
        from .otlp import add_processor
        add_processor(provider, endpoint)
    return provider.get_tracer("fieldtrace.graph")


@contextmanager
def span(name, *, parent=None, **metadata):
    """Yield a small outcome dictionary; native SDK events are never exported."""
    active = _active.get()
    result = {}
    if active is None:
        yield result
        return
    from opentelemetry.trace import StatusCode
    tracer, labels = active
    with tracer.start_as_current_span(name, context=parent, attributes=labels,
            record_exception=False, set_status_on_exception=False) as current:
        try:
            yield result
        except BaseException as exc:
            result["success"] = False
            result["error.type"] = type(exc).__name__
            raise
        finally:
            result.setdefault("success", True)
            attrs = {**metadata, **result}
            current.set_attributes({k: v for k, v in attrs.items() if k in _fields and k not in labels})
            current.set_status(StatusCode.OK if result["success"] else StatusCode.ERROR)


@contextmanager
def attempt(job):
    folder = os.environ.get("FT_TRACE_DIR")
    if not folder:
        yield
        return
    from opentelemetry.context import Context
    from opentelemetry.trace import get_current_span
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
    raw = job.get("traceparent", "")
    ctx = TraceContextTextMapPropagator().extract({"traceparent": raw}, context=Context())
    if not _parent.fullmatch(raw) or not get_current_span(ctx).get_span_context().is_valid:
        # A direct invocation without an attempt is deliberately untraced.
        print("graph.invalid_traceparent", file=sys.stderr)
        yield
        return
    labels = {k: job[k] for k in ("task_id", "worker_id", "fence", "mode")}
    token = _active.set((_tracer(folder, job["worker_id"]), labels))
    try:
        with span("graph.execute", parent=ctx):
            yield
    finally:
        _active.reset(token)
