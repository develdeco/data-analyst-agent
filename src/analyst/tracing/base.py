from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, Literal, Protocol

from analyst.domain import LLMUsage

SpanKind = Literal["span", "generation", "tool", "agent", "chain", "retriever"]


class SpanHandle(Protocol):
    def update(
        self,
        *,
        output: Any = None,
        usage: LLMUsage | None = None,
        model: str | None = None,
        level: Literal["DEBUG", "DEFAULT", "WARNING", "ERROR"] | None = None,
        status_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...


class TraceHandle(Protocol):
    @property
    def trace_id(self) -> str | None: ...

    @property
    def trace_url(self) -> str | None: ...

    def update(
        self,
        *,
        output: Any = None,
        level: Literal["DEBUG", "DEFAULT", "WARNING", "ERROR"] | None = None,
        status_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Set the run's output (answer status and summary) before the run ends."""
        ...


class Tracer(Protocol):
    def run(
        self,
        *,
        run_id: str,
        thread_id: str,
        role: str,
        kind: str,
        question: str,
        user_name: str | None = None,
    ) -> AbstractContextManager[TraceHandle]:
        """Root span for one question or report run (one trace per run). The trace user is
        `user_name` when given, else the role."""
        ...

    def span(
        self,
        name: str,
        *,
        kind: SpanKind = "span",
        input: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> AbstractContextManager[SpanHandle]:
        """Child span of the current run (agent step, LLM call, SQL execution)."""
        ...

    def flush(self) -> None: ...


class _NoopSpan:
    def update(self, **_: Any) -> None:
        return None


class _NoopTrace:
    trace_id: str | None = None
    trace_url: str | None = None

    def update(self, **_: Any) -> None:
        return None


class NoopTracer:
    @contextmanager
    def run(self, **_: Any) -> Iterator[TraceHandle]:
        yield _NoopTrace()

    @contextmanager
    def span(self, name: str, **_: Any) -> Iterator[SpanHandle]:
        yield _NoopSpan()

    def flush(self) -> None:
        return None
