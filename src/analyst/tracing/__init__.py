"""Tracing facade. `NoopTracer` is the default; `LangfuseTracer` implements the same
protocol and is selected only when both Langfuse keys are set (`create_tracer`)."""

from __future__ import annotations

import logging
from typing import Any

from analyst.config import Settings
from analyst.tracing.base import NoopTracer, SpanHandle, TraceHandle, Tracer
from analyst.tracing.settings import TracingSettings, load_tracing_settings

log = logging.getLogger(__name__)


def tracing_enabled(settings: Settings, extra: TracingSettings | None = None) -> bool:
    extra = extra or load_tracing_settings()
    return settings.langfuse_enabled and not extra.disabled


def create_tracer(settings: Settings, *, env_file: Any = ...) -> Tracer:
    """Langfuse tracer when configured, else the no-op; never raises.

    `LANGFUSE_TRACING_ENABLED`, `LANGFUSE_PUBLIC_URL` and `LANGFUSE_PROJECT_ID` come from the
    environment or the env files (see `tracing.settings`); `env_file` overrides the files.
    """
    try:
        extra = load_tracing_settings(env_file)
        if not tracing_enabled(settings, extra) or settings.langfuse_secret_key is None:
            return NoopTracer()
        from analyst.tracing.langfuse_tracer import LangfuseTracer

        return LangfuseTracer.create(
            public_key=settings.langfuse_public_key or "",
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_base_url or extra.langfuse_host,
            public_url=extra.langfuse_public_url or None,
            project_id=extra.langfuse_project_id or None,
        )
    except Exception as exc:
        log.warning("tracing disabled, Langfuse could not start: %s", exc)
        return NoopTracer()


__all__ = ["NoopTracer", "SpanHandle", "TraceHandle", "Tracer", "create_tracer", "tracing_enabled"]
