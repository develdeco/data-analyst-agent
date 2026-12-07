"""Tracing facade. `NoopTracer` is the default; `LangfuseTracer` implements the same
protocol and is selected only when both Langfuse keys are set (`create_tracer`)."""

from __future__ import annotations

import logging
import os

from analyst.config import Settings
from analyst.tracing.base import NoopTracer, SpanHandle, TraceHandle, Tracer

log = logging.getLogger(__name__)


def tracing_enabled(settings: Settings) -> bool:
    off = os.environ.get("LANGFUSE_TRACING_ENABLED", "").strip().lower() in {"0", "false", "no"}
    return settings.langfuse_enabled and not off


def create_tracer(settings: Settings) -> Tracer:
    """Langfuse tracer when configured, else the no-op; never raises."""
    if not tracing_enabled(settings) or settings.langfuse_secret_key is None:
        return NoopTracer()
    try:
        from analyst.tracing.langfuse_tracer import LangfuseTracer

        base_url = (
            settings.langfuse_base_url
            or os.environ.get("LANGFUSE_BASE_URL")
            or os.environ.get("LANGFUSE_HOST")
        )
        return LangfuseTracer.create(
            public_key=settings.langfuse_public_key or "",
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=base_url,
            public_url=os.environ.get("LANGFUSE_PUBLIC_URL") or None,
            project_id=os.environ.get("LANGFUSE_PROJECT_ID") or None,
        )
    except Exception as exc:
        log.warning("tracing disabled, Langfuse could not start: %s", exc)
        return NoopTracer()


__all__ = ["NoopTracer", "SpanHandle", "TraceHandle", "Tracer", "create_tracer", "tracing_enabled"]
