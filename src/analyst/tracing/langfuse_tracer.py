"""Langfuse tracer (SDK 5.x, OpenTelemetry based). See docs/tracing.md and ADR 0070.

Rules this module keeps:
- Tracing never raises into the app: every Langfuse call is guarded and a failure only logs.
- Nothing here waits on the network. Export runs in the SDK's background batch processor,
  `flush()` runs in a daemon thread, and the trace URL is built from settings (no API call).
- A span opened outside a run is a no-op, so no stray one-span traces appear.
"""

from __future__ import annotations

import atexit
import contextvars
import logging
import os
import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any, Literal

from analyst.domain import LLMUsage
from analyst.tracing.base import SpanHandle, SpanKind, TraceHandle

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://cloud.langfuse.com"
EXPORT_TIMEOUT_S = 5
SHUTDOWN_TIMEOUT_S = 2.0
SERVICE_NAME = "data-analyst-agent"
_MAX_TEXT = 20_000

_in_run: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "analyst_trace_in_run", default=False
)

Level = Literal["DEBUG", "DEFAULT", "WARNING", "ERROR"]


def _clip(value: Any) -> Any:
    """Keep a single oversized string from bloating the trace."""
    if isinstance(value, str) and len(value) > _MAX_TEXT:
        return value[:_MAX_TEXT] + f"... [{len(value) - _MAX_TEXT} more characters]"
    return value


def _ascii(value: str, limit: int = 200) -> str:
    """Trace attributes must be US-ASCII and at most 200 characters or Langfuse drops them."""
    return value.encode("ascii", "replace").decode("ascii")[:limit]


def usage_details(usage: LLMUsage) -> dict[str, int]:
    return {
        "input": usage.input_tokens,
        "output": usage.output_tokens,
        "cache_read_input_tokens": usage.cache_read_tokens,
        "cache_creation_input_tokens": usage.cache_write_tokens,
    }


class _Span:
    """SpanHandle over a Langfuse observation."""

    def __init__(self, obs: Any, *, generation: bool) -> None:
        self._obs = obs
        self._generation = generation

    def update(
        self,
        *,
        output: Any = None,
        usage: LLMUsage | None = None,
        model: str | None = None,
        level: Level | None = None,
        status_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        kw: dict[str, Any] = {}
        if output is not None:
            kw["output"] = output
        if level is not None:
            kw["level"] = level
        if status_message is not None:
            kw["status_message"] = _clip(status_message)
        meta = dict(metadata or {})
        if self._generation:
            if model is not None:
                kw["model"] = model
            if usage is not None:
                kw["usage_details"] = usage_details(usage)
                kw["cost_details"] = {"total": usage.cost_usd}
                if usage.purpose:
                    meta["purpose"] = usage.purpose
        elif usage is not None:
            meta["usage"] = usage.model_dump()
        if meta:
            kw["metadata"] = meta
        if not kw:
            return
        try:
            self._obs.update(**kw)
        except Exception:
            log.debug("tracing: span update failed", exc_info=True)


class _Run:
    """TraceHandle for the root span. `update` is an extension beyond the protocol."""

    def __init__(self, obs: Any, trace_id: str | None, trace_url: str | None) -> None:
        self._obs = obs
        self.trace_id = trace_id
        self.trace_url = trace_url

    def update(
        self,
        *,
        output: Any = None,
        level: Level | None = None,
        status_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        kw: dict[str, Any] = {}
        if output is not None:
            kw["output"] = output
        if level is not None:
            kw["level"] = level
        if status_message is not None:
            kw["status_message"] = _clip(status_message)
        if metadata:
            kw["metadata"] = metadata
        if not kw:
            return
        try:
            self._obs.update(**kw)
        except Exception:
            log.debug("tracing: run update failed", exc_info=True)


class _NoopSpan:
    def update(self, **_: Any) -> None:
        return None


class _NoopRun:
    trace_id: str | None = None
    trace_url: str | None = None

    def update(self, **_: Any) -> None:
        return None


def _close(stack: ExitStack, exc: BaseException | None) -> None:
    try:
        if exc is None:
            stack.close()
        else:
            stack.__exit__(type(exc), exc, exc.__traceback__)
    except Exception:
        log.debug("tracing: closing span failed", exc_info=True)


class LangfuseTracer:
    def __init__(
        self,
        client: Any,
        *,
        base_url: str | None = None,
        public_url: str | None = None,
        project_id: str | None = None,
    ) -> None:
        self._lf = client
        # links are opened in a browser, which may reach Langfuse at another address
        self._base_url = (public_url or base_url or DEFAULT_BASE_URL).rstrip("/")
        self._project_id = project_id
        self._flush_busy = threading.Lock()
        self._closed = False

    @classmethod
    def create(
        cls,
        *,
        public_key: str,
        secret_key: str,
        base_url: str | None = None,
        public_url: str | None = None,
        project_id: str | None = None,
        **client_kwargs: Any,
    ) -> LangfuseTracer:
        from langfuse import Langfuse

        # the SDK builds its OTel resource from this; without it traces say "unknown_service"
        os.environ.setdefault("OTEL_SERVICE_NAME", SERVICE_NAME)
        client = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            base_url=base_url,
            timeout=EXPORT_TIMEOUT_S,
            **client_kwargs,
        )
        tracer = cls(client, base_url=base_url, public_url=public_url, project_id=project_id)
        # The SDK's own exit hook flushes with no time bound (up to ~12 s when Langfuse is
        # down). Replace it with a bounded one.
        sdk_hook = getattr(getattr(client, "_resources", None), "shutdown", None)
        if sdk_hook is not None:
            atexit.unregister(sdk_hook)
        atexit.register(tracer.shutdown)
        return tracer

    def trace_url(self, trace_id: str) -> str:
        """No network: with a project id the direct link, else Langfuse's redirect route."""
        if self._project_id:
            return f"{self._base_url}/project/{self._project_id}/traces/{trace_id}"
        return f"{self._base_url}/trace/{trace_id}"

    @contextmanager
    def run(
        self,
        *,
        run_id: str,
        thread_id: str,
        role: str,
        kind: str,
        question: str,
        user_name: str | None = None,
    ) -> Iterator[TraceHandle]:
        stack = ExitStack()
        handle: Any = _NoopRun()
        token: contextvars.Token[bool] | None = None
        try:
            from langfuse import propagate_attributes

            root = stack.enter_context(
                self._lf.start_as_current_observation(
                    name=kind, as_type="agent", input=_clip(question)
                )
            )
            stack.enter_context(
                propagate_attributes(
                    session_id=_ascii(thread_id),
                    user_id=_ascii(user_name or role),
                    tags=[_ascii(role), _ascii(kind)],
                    trace_name=_ascii(kind),
                    metadata={"run_id": _ascii(run_id)},
                )
            )
            trace_id = getattr(root, "trace_id", None)
            handle = _Run(root, trace_id, self.trace_url(trace_id) if trace_id else None)
            token = _in_run.set(True)
        except Exception:
            log.warning("tracing: could not start a trace, continuing without it", exc_info=True)
            _close(stack, None)
        try:
            yield handle
        except BaseException as exc:
            handle.update(level="ERROR", status_message=f"{exc.__class__.__name__}: {exc}")
            if token is not None:
                _in_run.reset(token)
            _close(stack, exc)
            raise
        else:
            if token is not None:
                _in_run.reset(token)
            _close(stack, None)

    @contextmanager
    def span(
        self,
        name: str,
        *,
        kind: SpanKind = "span",
        input: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[SpanHandle]:
        if not _in_run.get():
            yield _NoopSpan()
            return
        stack = ExitStack()
        handle: Any = _NoopSpan()
        try:
            generation = kind == "generation"
            kw: dict[str, Any] = {"name": name, "as_type": kind}
            meta = dict(metadata or {})
            if generation and isinstance(input, dict) and "messages" in input:
                # generation input is the prompt; model and step counters live beside it
                kw["model"] = input.get("model")
                meta.update({k: v for k, v in input.items() if k not in ("model", "messages")})
                kw["input"] = input["messages"]
            elif input is not None:
                kw["input"] = input
            if meta:
                kw["metadata"] = meta
            obs = stack.enter_context(self._lf.start_as_current_observation(**kw))
            handle = _Span(obs, generation=generation)
        except Exception:
            log.debug("tracing: could not open span %s", name, exc_info=True)
            _close(stack, None)
        try:
            yield handle
        except BaseException as exc:
            handle.update(level="ERROR", status_message=f"{exc.__class__.__name__}: {exc}")
            _close(stack, exc)
            raise
        else:
            _close(stack, None)

    def flush(self) -> None:
        """Ask for a flush without waiting: per-run calls must not block on the network."""
        if not self._flush_busy.acquire(blocking=False):
            return

        def work() -> None:
            try:
                self._lf.flush()
            except Exception:
                log.debug("tracing: flush failed", exc_info=True)
            finally:
                self._flush_busy.release()

        threading.Thread(target=work, name="langfuse-flush", daemon=True).start()

    def flush_blocking(self) -> None:
        """For tests and scripts that read the exported data right away."""
        try:
            self._lf.flush()
        except Exception:
            log.debug("tracing: flush failed", exc_info=True)

    def shutdown(self, timeout: float = SHUTDOWN_TIMEOUT_S) -> None:
        """Flush and stop the exporter, waiting at most `timeout` seconds (also runs at exit).

        The SDK flush has no bound of its own; an unreachable Langfuse would hold the process
        for 10 s or more, so the work runs in a daemon thread that is abandoned on timeout.
        """
        if self._closed:
            return
        self._closed = True
        atexit.unregister(self.shutdown)

        def work() -> None:
            try:
                self._lf.shutdown()
            except Exception:
                log.debug("tracing: shutdown failed", exc_info=True)

        worker = threading.Thread(target=work, name="langfuse-shutdown", daemon=True)
        worker.start()
        worker.join(timeout)
        if worker.is_alive():
            log.warning("tracing: Langfuse did not flush within %.0f s, dropping the rest", timeout)


__all__ = ["LangfuseTracer", "usage_details"]
