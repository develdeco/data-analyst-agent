"""End to end through HTTP: login -> ask (SSE) -> SQL on real Postgres -> answer -> review."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from analyst.agent.graph import Classification
from analyst.agent.llm import FakeChatModel, fake_message, tool_use
from analyst.agent.tools import parse_tool_result
from analyst.api.app import create_app
from analyst.config import Settings
from analyst.container import build_container
from tests.conftest import PgUrls

pytestmark = pytest.mark.integration


def parse_sse(body: str) -> list[dict[str, Any]]:
    events = []
    for chunk in body.split("\n\n"):
        data = [line[5:].strip() for line in chunk.splitlines() if line.startswith("data:")]
        if data:
            events.append(json.loads("\n".join(data)))
    return events


def answer_from_result(messages: list[dict[str, Any]]) -> Any:
    """Scripted step: read q1's result from the last tool_result and report it."""
    result = parse_tool_result(messages[-1]["content"][0]["content"])
    n = result["rows"][0][0]
    return fake_message(
        [
            tool_use(
                "submit_answer",
                {
                    "status": "answered",
                    "answer_markdown": f"There are **{n:,}** active accounts on 2026-11-30.",
                    "assumptions": ["Active means a paid subscription active on 2026-11-30."],
                    "primary_query_id": "q1",
                    "query_ids": ["q1"],
                    "chart_ids": [],
                },
            )
        ],
        stop_reason="tool_use",
    )


def test_ask_streams_answer_from_real_sql(pg_urls: PgUrls) -> None:
    llm = FakeChatModel(
        parse_results=[Classification(intent="data_question", is_follow_up=False, reason="")],
        script=[
            fake_message(
                [
                    tool_use(
                        "run_sql",
                        {
                            "sql": "SELECT COUNT(DISTINCT s.account_id) AS active_accounts "
                            "FROM analytics.subscriptions s WHERE s.start_date <= DATE '2026-11-30' "
                            "AND (s.end_date IS NULL OR s.end_date > DATE '2026-11-30')",
                            "purpose": "active accounts",
                        },
                    )
                ],
                stop_reason="tool_use",
            ),
            answer_from_result,
        ],
    )
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        warehouse_admin_dsn=pg_urls.admin,
        warehouse_finance_dsn=pg_urls.finance,
        warehouse_regional_dsn=pg_urls.regional,
        appstate_dsn=pg_urls.appstate,
    )
    app = create_app(lambda: build_container(settings, llm=llm))
    with TestClient(app) as client:
        assert client.post("/api/ask", json={"question": "x"}).status_code == 401
        client.post("/api/session", json={"user_name": "dana", "role": "finance"})
        resp = client.post("/api/ask", json={"question": "How many active accounts do we have?"})
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        types = [e["type"] for e in events]
        assert types[0] == "run_started"
        assert types[-1] == "run_finished"
        sql_events = [e for e in events if e["type"] == "sql"]
        assert sql_events[0]["query"]["status"] == "ok"
        answer = next(e for e in events if e["type"] == "answer")["answer"]
        assert answer["status"] == "answered"
        assert answer["verification"]["unverified"] == []
        run_id = events[0]["run_id"]

        runs = client.get("/api/runs").json()
        assert runs[0]["run_id"] == run_id
        assert runs[0]["sql_attempts"] == 1
        fb = client.post(f"/api/runs/{run_id}/feedback", json={"verdict": "wrong", "note": "check"})
        assert fb.json()["candidate"]["turns"] == ["How many active accounts do we have?"]

        client.post("/api/session", json={"user_name": "ema", "role": "regional_emea"})
        assert client.get(f"/api/runs/{run_id}").status_code == 404
