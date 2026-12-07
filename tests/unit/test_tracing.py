"""Langfuse tracer against an in-memory OpenTelemetry exporter (no network)."""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from analyst.agent.llm import FakeChatModel, fake_message, tool_use
from analyst.agent.service import AnalystService
from analyst.appstate import InMemoryStore
from analyst.config import Settings
from analyst.domain import LLMUsage, Role
from analyst.semantic import KeywordRetriever, load_semantic_layer
from analyst.tracing import NoopTracer, create_tracer
from analyst.tracing.langfuse_tracer import LangfuseTracer
from tests.fakes import FakeWarehouse
from tests.unit.test_agent_graph import data_q

MODEL = Settings(_env_file=None).agent_model  # type: ignore[call-arg]


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def tracer(exporter: InMemorySpanExporter) -> Iterator[LangfuseTracer]:
    # a fresh key per test: the SDK keeps one client per public key
    key = f"pk-lf-{uuid.uuid4().hex[:8]}"
    t = LangfuseTracer.create(
        public_key=key,
        secret_key="sk-lf-test",
        base_url="http://localhost:1",
        project_id="proj-1",
        tracer_provider=TracerProvider(),
        span_exporter=exporter,
    )
    yield t
    t.shutdown()


def spans(t: LangfuseTracer, exporter: InMemorySpanExporter) -> dict[str, ReadableSpan]:
    t.flush_blocking()
    return {s.name: s for s in exporter.get_finished_spans()}


def span_id(span: ReadableSpan) -> int:
    assert span.context is not None
    return span.context.span_id


def trace_of(span: ReadableSpan) -> int:
    assert span.context is not None
    return span.context.trace_id


def attrs(span: ReadableSpan) -> dict[str, Any]:
    return dict(span.attributes or {})


def parent_name(span: ReadableSpan, by_name: dict[str, ReadableSpan]) -> str | None:
    if span.parent is None:
        return None
    for s in by_name.values():
        if span_id(s) == span.parent.span_id:
            return s.name
    return None


def test_run_with_nested_spans_sets_trace_attributes(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    usage = LLMUsage(
        model=MODEL,
        purpose="analyst",
        input_tokens=100,
        output_tokens=20,
        cache_read_tokens=7,
        cache_write_tokens=3,
        cost_usd=0.0123,
    )
    with tracer.run(
        run_id="run-1", thread_id="thread-1", role="finance", kind="ask", question="MRR?"
    ) as trace:
        assert trace.trace_id is not None
        assert len(trace.trace_id) == 32
        assert trace.trace_url == f"http://localhost:1/project/proj-1/traces/{trace.trace_id}"
        trace.update(output={"status": "answered", "summary": "MRR is 1"})  # type: ignore[attr-defined]
        with tracer.span(
            "gen",
            kind="generation",
            input={"model": MODEL, "step": 1, "messages": [{"role": "user"}]},
        ) as gen:
            gen.update(output="x", usage=usage, model=MODEL)
        with tracer.span("tool.run_sql", kind="tool", input={"sql": "select 1"}) as tool:
            tool.update(output="ok")

    by_name = spans(tracer, exporter)
    root = by_name["ask"]
    assert root.parent is None
    ra = attrs(root)
    assert ra["session.id"] == "thread-1"
    assert ra["user.id"] == "finance"
    assert ra["langfuse.trace.name"] == "ask"
    assert set(ra["langfuse.trace.tags"]) == {"finance", "ask"}
    assert ra["langfuse.observation.type"] == "agent"
    assert "MRR?" in ra["langfuse.observation.input"]
    assert "answered" in ra["langfuse.observation.output"]
    assert ra["langfuse.trace.metadata.run_id"] == '"run-1"'

    ga = attrs(by_name["gen"])
    assert ga["langfuse.observation.type"] == "generation"
    assert json.loads(ga["langfuse.observation.usage_details"]) == {
        "input": 100,
        "output": 20,
        "cache_read_input_tokens": 7,
        "cache_creation_input_tokens": 3,
    }
    assert json.loads(ga["langfuse.observation.cost_details"]) == {"total": 0.0123}
    assert ga["langfuse.observation.model.name"] == MODEL
    assert ga["session.id"] == "thread-1"  # propagated to children

    tool_span = by_name["tool.run_sql"]
    assert attrs(tool_span)["langfuse.observation.type"] == "tool"
    assert parent_name(tool_span, by_name) == "ask"
    assert trace_of(tool_span) == trace_of(root)


def test_error_paths_are_marked(tracer: LangfuseTracer, exporter: InMemorySpanExporter) -> None:
    def body() -> None:
        with tracer.run(run_id="r", thread_id="t", role="finance", kind="report", question="q"):
            with tracer.span("step", kind="tool") as step:
                step.update(level="ERROR", status_message="bad sql")
            with tracer.span("explodes"):
                raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        body()
    by_name = spans(tracer, exporter)
    assert attrs(by_name["step"])["langfuse.observation.level"] == "ERROR"
    assert attrs(by_name["step"])["langfuse.observation.status_message"] == "bad sql"
    assert attrs(by_name["explodes"])["langfuse.observation.level"] == "ERROR"
    assert "boom" in attrs(by_name["explodes"])["langfuse.observation.status_message"]
    assert attrs(by_name["report"])["langfuse.observation.level"] == "ERROR"
    assert attrs(by_name["report"])["langfuse.trace.name"] == "report"


def test_span_outside_a_run_is_a_noop(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    with tracer.span("orphan") as s:
        s.update(output="x")
    assert spans(tracer, exporter) == {}


def test_langfuse_failures_never_reach_the_app() -> None:
    class Broken:
        def start_as_current_observation(self, **_: Any) -> Any:
            raise ConnectionError("langfuse down")

        def flush(self) -> None:
            raise ConnectionError("langfuse down")

    t = LangfuseTracer(Broken())
    with t.run(run_id="r", thread_id="t", role="finance", kind="ask", question="q") as trace:
        assert trace.trace_id is None
        with t.span("x") as s:
            s.update(output="y")
    t.flush()
    t.flush_blocking()

    def failing() -> None:
        with t.run(run_id="r", thread_id="t", role="finance", kind="ask", question="q"):
            raise ValueError("app error")

    with pytest.raises(ValueError):  # the app's own exceptions still propagate
        failing()


def test_flush_does_not_wait_for_a_slow_exporter() -> None:
    class Slow:
        def flush(self) -> None:
            time.sleep(1.5)

    t = LangfuseTracer(Slow())
    start = time.perf_counter()
    t.flush()
    t.flush()  # second call while one is in flight is dropped
    assert time.perf_counter() - start < 0.5


def test_trace_user_is_the_user_name_when_given(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    with tracer.run(
        run_id="r", thread_id="t", role="finance", kind="ask", question="q", user_name="Dana"
    ):
        pass
    root = spans(tracer, exporter)["ask"]
    assert attrs(root)["user.id"] == "Dana"
    assert "finance" in attrs(root)["langfuse.trace.tags"]


def test_resource_has_a_service_name(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    with tracer.run(run_id="r", thread_id="t", role="finance", kind="ask", question="q"):
        pass
    root = spans(tracer, exporter)["ask"]
    assert root.resource.attributes["service.name"] == "data-analyst-agent"


def test_shutdown_is_bounded_when_the_flush_hangs() -> None:
    class Hanging:
        def shutdown(self) -> None:
            time.sleep(30)

    t = LangfuseTracer(Hanging())
    start = time.perf_counter()
    t.shutdown(timeout=0.2)
    assert time.perf_counter() - start < 2.0


def test_unreachable_langfuse_does_not_slow_or_fail_the_app() -> None:
    # the real OTLP exporter, pointed at a port nothing listens on; its provider is not
    # flushed again at interpreter exit, which would log export failures after the run
    t = LangfuseTracer.create(
        public_key=f"pk-lf-{uuid.uuid4().hex[:8]}",
        secret_key="sk-lf-test",
        base_url="http://127.0.0.1:1",
        tracer_provider=TracerProvider(shutdown_on_exit=False),
    )
    start = time.perf_counter()
    for i in range(20):
        run = t.run(run_id=f"r{i}", thread_id="t", role="finance", kind="ask", question="q")
        with run, t.span("step", kind="tool") as s:
            s.update(output="ok")
        t.flush()
    assert time.perf_counter() - start < 2.0
    t.shutdown(timeout=0.5)


def test_trace_url_without_project_id_uses_redirect_route() -> None:
    t = LangfuseTracer(object(), base_url="http://lf:3000/")
    assert t.trace_url("abc") == "http://lf:3000/trace/abc"


def test_create_tracer_is_noop_without_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    s = Settings(_env_file=None, langfuse_public_key=None, langfuse_secret_key=None)  # type: ignore[call-arg]
    assert isinstance(create_tracer(s), NoopTracer)
    only_public = Settings(_env_file=None, langfuse_public_key="pk-lf-x")  # type: ignore[call-arg]
    assert isinstance(create_tracer(only_public), NoopTracer)
    blank = Settings(_env_file=None, langfuse_public_key="", langfuse_secret_key="")  # type: ignore[call-arg]
    assert isinstance(create_tracer(blank), NoopTracer)


def test_create_tracer_respects_tracing_enabled_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")
    s = Settings(
        _env_file=None,  # type: ignore[call-arg]
        langfuse_public_key="pk-lf-x",
        langfuse_secret_key="sk-lf-x",
    )
    assert isinstance(create_tracer(s), NoopTracer)


def _write_env(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "tracing.env"
    path.write_text(os.linesep.join(lines) + os.linesep, encoding="utf-8")
    return path


def test_tracing_switch_in_env_file_disables_tracing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LANGFUSE_TRACING_ENABLED", raising=False)
    env = _write_env(tmp_path, "LANGFUSE_TRACING_ENABLED=false")
    s = Settings(
        _env_file=None,  # type: ignore[call-arg]
        langfuse_public_key="pk-lf-x",
        langfuse_secret_key="sk-lf-x",
    )
    assert isinstance(create_tracer(s, env_file=env), NoopTracer)


def test_public_url_and_project_id_in_env_file_reach_trace_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("LANGFUSE_TRACING_ENABLED", "LANGFUSE_PUBLIC_URL", "LANGFUSE_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)
    env = _write_env(
        tmp_path,
        "LANGFUSE_PUBLIC_URL=http://browser.example:3000",
        "LANGFUSE_PROJECT_ID=daa-demo",
    )
    s = Settings(
        _env_file=None,  # type: ignore[call-arg]
        langfuse_public_key=f"pk-lf-{uuid.uuid4().hex[:8]}",
        langfuse_secret_key="sk-lf-x",
        langfuse_base_url="http://127.0.0.1:1",
    )
    t = create_tracer(s, env_file=env)
    try:
        assert isinstance(t, LangfuseTracer)
        assert t.trace_url("abc") == "http://browser.example:3000/project/daa-demo/traces/abc"
    finally:
        t.shutdown(timeout=0.5)  # type: ignore[attr-defined]


def test_create_tracer_builds_langfuse_tracer_with_keys() -> None:
    s = Settings(
        _env_file=None,  # type: ignore[call-arg]
        langfuse_public_key=f"pk-lf-{uuid.uuid4().hex[:8]}",
        langfuse_secret_key="sk-lf-x",
        langfuse_base_url="http://localhost:1",
    )
    t = create_tracer(s)
    try:
        assert isinstance(t, LangfuseTracer)
    finally:
        t.shutdown(timeout=0.5)  # type: ignore[attr-defined]


async def test_ask_service_produces_a_complete_trace_tree(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    wh = FakeWarehouse()
    wh.add("count(*)", ["n"], [[42]])
    submit = {
        "status": "answered",
        "answer_markdown": "There are 42 accounts.",
        "assumptions": [],
        "primary_query_id": "q1",
        "query_ids": ["q1"],
        "chart_ids": [],
    }
    llm = FakeChatModel(
        parse_results=[data_q()],
        script=[
            fake_message(
                [
                    tool_use(
                        "run_sql",
                        {"sql": "SELECT COUNT(*) AS n FROM analytics.accounts", "purpose": "count"},
                    )
                ],
                stop_reason="tool_use",
                model=MODEL,
            ),
            fake_message(
                [tool_use("submit_answer", submit)],
                stop_reason="tool_use",
                model=MODEL,
            ),
        ],
    )
    settings = Settings(_env_file=None, anthropic_api_key=None)  # type: ignore[call-arg]
    layer = load_semantic_layer(settings.semantic_layer_path)
    service = AnalystService(
        settings=settings,
        llm=llm,
        warehouse=wh,
        layer=layer,
        retriever=KeywordRetriever(layer),
        store=InMemoryStore(),
        tracer=tracer,
    )
    summary, _ = await service.run_ask(question="How many accounts?", role=Role.FINANCE)

    assert summary.status == "answered"
    assert summary.trace_id is not None
    assert summary.trace_url is not None
    assert summary.trace_url.endswith(f"/project/proj-1/traces/{summary.trace_id}")

    by_name = spans(tracer, exporter)
    assert set(by_name) >= {"ask", "classify", "analyst_step", "tool.run_sql", "tool.submit_answer"}
    root = by_name["ask"]
    assert format(trace_of(root), "032x") == summary.trace_id
    for name, s in by_name.items():
        assert trace_of(s) == trace_of(root), name
        if name != "ask":
            assert parent_name(s, by_name) == "ask", name
    cls = attrs(by_name["classify"])
    assert cls["langfuse.observation.type"] == "generation"
    assert "langfuse.observation.usage_details" in cls
    assert attrs(by_name["analyst_step"])["langfuse.observation.model.name"] == MODEL


async def test_report_service_produces_one_connected_trace(
    tracer: LangfuseTracer, exporter: InMemorySpanExporter
) -> None:
    from tests.unit.test_report_service import make_service as make_report_service
    from tests.unit.test_report_service import standard_model

    summary, *_ = await make_report_service(standard_model(), tracer=tracer).run_report(
        brief="review", role=Role.FINANCE
    )
    assert summary.trace_id is not None
    assert summary.trace_url is not None
    tracer.flush_blocking()
    finished = exporter.get_finished_spans()
    by_id = {span_id(s): s for s in finished}
    roots = [s for s in finished if s.parent is None]
    assert [r.name for r in roots] == ["report"]
    names = {s.name for s in finished}
    assert {"report.plan", "report.summary", "report.section.1", "tool.run_sql"} <= names
    for s in finished:
        assert trace_of(s) == trace_of(roots[0])
        node = s
        while node.parent is not None:  # every span hangs under the report root
            node = by_id[node.parent.span_id]
        assert node.name == "report"
    tool = next(s for s in finished if s.name == "tool.run_sql")
    assert attrs(tool)["session.id"] == summary.thread_id
