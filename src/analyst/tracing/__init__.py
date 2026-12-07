"""Tracing facade. `NoopTracer` is the default; a Langfuse/OpenTelemetry tracer
implements the same protocol and is selected only when Langfuse env vars are set."""

from analyst.tracing.base import NoopTracer, SpanHandle, TraceHandle, Tracer

__all__ = ["NoopTracer", "SpanHandle", "TraceHandle", "Tracer"]
