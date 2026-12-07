"""One traced run against a real, local Langfuse (opt-in, see docs/tracing.md).

Skipped unless LANGFUSE_E2E_BASE_URL is set, so `pytest` stays offline. Start Langfuse with
the tracing compose file, then:

    LANGFUSE_E2E_BASE_URL=http://localhost:3000 LANGFUSE_E2E_PUBLIC_KEY=pk-lf-demo \
    LANGFUSE_E2E_SECRET_KEY=sk-lf-demo uv run pytest tests/integration/test_tracing_langfuse.py
"""

from __future__ import annotations

import os
import time
from typing import Any

import httpx
import pytest

from analyst.agent.llm import FakeChatModel, fake_message, tool_use
from analyst.agent.service import AnalystService
from analyst.appstate import InMemoryStore
from analyst.config import Settings
from analyst.domain import Role
from analyst.semantic import KeywordRetriever, load_semantic_layer
from analyst.tracing.langfuse_tracer import LangfuseTracer
from tests.fakes import FakeWarehouse
from tests.unit.test_agent_graph import data_q

BASE_URL = os.environ.get("LANGFUSE_E2E_BASE_URL")
PUBLIC_KEY = os.environ.get("LANGFUSE_E2E_PUBLIC_KEY", "pk-lf-demo")
SECRET_KEY = os.environ.get("LANGFUSE_E2E_SECRET_KEY", "sk-lf-demo")

pytestmark = pytest.mark.skipif(not BASE_URL, reason="LANGFUSE_E2E_BASE_URL is not set")


def _get(path: str, **params: Any) -> Any:
    r = httpx.get(f"{BASE_URL}{path}", params=params, auth=(PUBLIC_KEY, SECRET_KEY), timeout=10)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def _wait_for(trace_id: str, expected_observations: int) -> tuple[Any, list[dict[str, Any]]]:
    deadline = time.monotonic() + 120  # ingestion is asynchronous (S3, queue, ClickHouse)
    trace: Any = None
    observations: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        trace = _get(f"/api/public/traces/{trace_id}")
        if trace:
            observations = trace.get("observations") or []
            if len(observations) >= expected_observations:
                return trace, observations
        time.sleep(3)
    raise AssertionError(f"trace {trace_id} incomplete: {len(observations)} observations")


async def test_traced_run_reaches_langfuse() -> None:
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
    settings = Settings(_env_file=None, anthropic_api_key=None)  # type: ignore[call-arg]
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
                model=settings.agent_model,
                cache_read_tokens=30,
                cache_write_tokens=10,
            ),
            fake_message(
                [tool_use("submit_answer", submit)],
                stop_reason="tool_use",
                model=settings.agent_model,
            ),
        ],
    )
    tracer = LangfuseTracer.create(
        public_key=PUBLIC_KEY,
        secret_key=SECRET_KEY,
        base_url=BASE_URL,
        project_id=os.environ.get("LANGFUSE_E2E_PROJECT_ID"),
    )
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
    try:
        summary, _ = await service.run_ask(question="How many accounts?", role=Role.FINANCE)
        assert summary.trace_id is not None
        assert summary.trace_url is not None
        tracer.flush_blocking()
        trace, observations = _wait_for(summary.trace_id, expected_observations=6)
    finally:
        tracer.shutdown()

    assert trace["name"] == "ask"
    assert trace["sessionId"] == summary.thread_id
    assert trace["userId"] == "finance"
    assert set(trace["tags"]) == {"finance", "ask"}
    generations = [o for o in observations if o["type"] == "GENERATION"]
    assert {o["name"] for o in generations} == {"classify", "analyst_step"}
    step = next(o for o in generations if o["name"] == "analyst_step")
    assert step["model"] == settings.agent_model
    assert step["usage"]["input"] == 100 or step["usageDetails"]["input"] == 100
    assert step["costDetails"]["total"] > 0 or step["calculatedTotalCost"] > 0
    assert any(o["name"] == "tool.run_sql" and o["type"] == "TOOL" for o in observations)
