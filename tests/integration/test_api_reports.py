"""Report routes over HTTP: SSE framing and order, role isolation, export headers.

The warehouse is a fake and the model a script, so these run without Docker or network.
The last test swaps in the real app-state store (Testcontainers) to check that the role
checks hold against the SQL joins too.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from analyst.api.app import create_app
from analyst.appstate import InMemoryStore
from analyst.appstate.store import PostgresStore
from analyst.config import Settings
from analyst.container import build_container
from analyst.reports import ReportPlan, ReportSummary
from analyst.semantic import KeywordRetriever, load_semantic_layer
from tests.conftest import PgUrls
from tests.fakes import FakeWarehouse
from tests.unit.test_report_service import (
    ReportModel,
    billing_script,
    customers_script,
    failing_script,
    plan,
    warehouse,
)

BRIEF = "Quarterly review of customers, billing and support"
TITLE = "Quarterly <b>business</b> review"


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    """(event name, data) per SSE message."""
    out = []
    for chunk in body.split("\n\n"):
        name = next((ln[6:].strip() for ln in chunk.splitlines() if ln.startswith("event:")), "")
        data = [ln[5:].strip() for ln in chunk.splitlines() if ln.startswith("data:")]
        if data:
            out.append((name, json.loads("\n".join(data))))
    return out


def report_model(*, plans: list[ReportPlan | None] | None = None) -> ReportModel:
    return ReportModel(
        plans=plans if plans is not None else [plan()],  # type: ignore[arg-type]
        summaries=[ReportSummary(summary_markdown="- Accounts: 20 in EMEA, 10 in NA.")],
        sections={1: customers_script(), 2: billing_script(), 3: failing_script()},
    )


def make_client(llm: ReportModel, store: Any = None, wh: FakeWarehouse | None = None) -> TestClient:
    settings = Settings(_env_file=None, anthropic_api_key=None, agent_max_sql_attempts=2)  # type: ignore[call-arg]
    layer = load_semantic_layer(settings.semantic_layer_path)
    app = create_app(
        lambda: build_container(
            settings,
            llm=llm,  # type: ignore[arg-type]
            warehouse=wh or warehouse(),
            store=store or InMemoryStore(),
            retriever=KeywordRetriever(layer),
        )
    )
    return TestClient(app)


def login(client: TestClient, role: str = "finance", name: str = "dana") -> None:
    assert client.post("/api/session", json={"user_name": name, "role": role}).status_code == 200


def create_report(client: TestClient) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    resp = client.post("/api/reports", json={"brief": BRIEF})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)
    report_id = next(d["report_id"] for n, d in events if n == "report")
    return events, report_id


def test_report_routes_require_login() -> None:
    with make_client(report_model()) as client:
        assert client.post("/api/reports", json={"brief": BRIEF}).status_code == 401
        assert client.get("/api/reports").status_code == 401
        for path in ("", "/export.md", "/export.html"):
            assert client.get(f"/api/reports/rep_x{path}").status_code == 401


def test_create_report_validates_the_brief() -> None:
    with make_client(report_model()) as client:
        login(client)
        assert client.post("/api/reports", json={"brief": ""}).status_code == 422
        assert client.post("/api/reports", json={}).status_code == 422


def test_report_stream_framing_and_order() -> None:
    with make_client(report_model()) as client:
        login(client)
        events, report_id = create_report(client)
        # event name is the event type, data is the event as JSON
        assert all(name == data["type"] for name, data in events)
        types = [name for name, _ in events]
        assert types[0] == "run_started"
        assert events[0][1]["kind"] == "report"
        assert events[0][1]["role"] == "finance"
        assert types[-1] == "run_finished"
        assert types[-2] == "report"
        sections = [d for n, d in events if n == "report_section"]
        assert [s["index"] for s in sections] == [0, 1, 2]
        assert [s["title"] for s in sections] == ["Customers", "Billing", "Support"]
        last_section = max(i for i, t in enumerate(types) if t == "report_section")
        assert last_section < types.index("report")
        assert "chart" in types
        assert "sql" in types
        ready = events[-2][1]
        assert ready["report_id"] == report_id
        assert ready["title"] == TITLE
        assert "## Executive summary" in ready["markdown"]
        assert events[-1][1]["status"] == "answered"


def test_unplannable_brief_streams_error_answer_then_finished() -> None:
    with make_client(report_model(plans=[None])) as client:
        login(client)
        events = parse_sse(client.post("/api/reports", json={"brief": BRIEF}).text)
        types = [n for n, _ in events]
        assert "report" not in types
        answer = next(d for n, d in events if n == "answer")["answer"]
        assert answer["status"] == "error"
        assert events[-1][0] == "run_finished"
        assert events[-1][1]["status"] == "error"
        assert client.get("/api/reports").json() == []
        run = client.get("/api/runs").json()[0]
        assert run["kind"] == "report"
        assert run["status"] == "error"


def test_report_list_and_detail() -> None:
    with make_client(report_model()) as client:
        login(client)
        assert client.get("/api/reports").json() == []
        _, report_id = create_report(client)
        listing = client.get("/api/reports").json()
        assert [r["report_id"] for r in listing] == [report_id]
        item = listing[0]
        assert item["title"] == TITLE
        assert item["brief"] == BRIEF
        assert "html" not in item
        assert "markdown" not in item

        detail = client.get(f"/api/reports/{report_id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["report_id"] == report_id
        assert "## Appendix: queries" in body["markdown"]
        assert [c["chart_id"] for c in body["charts"]] == ["s1_c1"]
        assert {q["query_id"] for q in body["queries"]} >= {"s1_q1", "s2_q1"}
        assert "html" not in body
        assert client.get("/api/reports/rep_missing").status_code == 404

        # the run behind the report is a normal run in the history
        runs = client.get("/api/runs").json()
        assert runs[0]["kind"] == "report"
        assert runs[0]["answer"]["answer_markdown"] == body["markdown"]


def test_report_role_isolation() -> None:
    with make_client(report_model()) as client:
        login(client, "finance")
        _, report_id = create_report(client)
        run_id = client.get("/api/runs").json()[0]["run_id"]

        login(client, "regional_emea", "ema")
        assert client.get("/api/reports").json() == []
        assert client.get("/api/runs").json() == []
        for path in ("", "/export.md", "/export.html", "/export.html?inline=true"):
            assert client.get(f"/api/reports/{report_id}{path}").status_code == 404, path
        assert client.get(f"/api/runs/{run_id}").status_code == 404
        fb = client.post(f"/api/runs/{run_id}/feedback", json={"verdict": "wrong"})
        assert fb.status_code == 404

        login(client, "finance")
        assert client.get(f"/api/reports/{report_id}").status_code == 200
        assert client.get(f"/api/runs/{run_id}").status_code == 200


def test_export_markdown_headers_and_body() -> None:
    with make_client(report_model()) as client:
        login(client)
        _, report_id = create_report(client)
        resp = client.get(f"/api/reports/{report_id}/export.md")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/markdown")
        disp = resp.headers["content-disposition"]
        assert disp.startswith("attachment;")
        assert 'filename="quarterly-b-business-b-review.md"' in disp
        assert "filename*=UTF-8''" in disp
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.text == client.get(f"/api/reports/{report_id}").json()["markdown"]


def test_export_html_is_the_stored_document_as_is() -> None:
    store = InMemoryStore()
    with make_client(report_model(), store=store) as client:
        login(client)
        _, report_id = create_report(client)
        stored = store.get_report(report_id)
        assert stored is not None
        resp = client.get(f"/api/reports/{report_id}/export.html")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/html")
        assert resp.headers["content-disposition"].startswith("attachment;")
        assert (
            'filename="quarterly-b-business-b-review.html"' in resp.headers["content-disposition"]
        )
        assert resp.text == stored.html
        # the stored document is already neutralised by the exporter; the route adds a CSP
        assert "<script>" not in resp.text
        assert "&lt;script&gt;" in resp.text
        assert "default-src 'none'" in resp.headers["content-security-policy"]
        inline = client.get(f"/api/reports/{report_id}/export.html?inline=true")
        assert inline.headers["content-disposition"].startswith("inline;")
        assert inline.text == stored.html


def test_export_filename_for_a_non_ascii_or_empty_title() -> None:
    store = InMemoryStore()
    with make_client(report_model(), store=store) as client:
        login(client)
        _, report_id = create_report(client)
        stored = store.get_report(report_id)
        assert stored is not None
        store.save_report(stored.model_copy(update={"title": "Überblick: Umsatz/Q4 – é"}))
        disp = client.get(f"/api/reports/{report_id}/export.md").headers["content-disposition"]
        assert 'filename="uberblick-umsatz-q4-e.md"' in disp
        _, _, encoded = disp.partition("filename*=UTF-8''")
        assert unquote(encoded) == "Überblick Umsatz Q4 – é.md"
        store.save_report(stored.model_copy(update={"title": "***"}))
        disp = client.get(f"/api/reports/{report_id}/export.md").headers["content-disposition"]
        assert 'filename="report.md"' in disp


def test_ask_still_streams_and_a_second_role_cannot_use_the_thread() -> None:
    from analyst.agent.graph import Classification
    from analyst.agent.llm import FakeChatModel, fake_message, tool_use

    llm = FakeChatModel(
        parse_results=[Classification(intent="data_question", is_follow_up=False, reason="")],
        script=[
            fake_message(
                [
                    tool_use(
                        "submit_answer",
                        {
                            "status": "cannot_answer",
                            "answer_markdown": "The data cannot answer that.",
                            "assumptions": [],
                            "primary_query_id": "",
                            "query_ids": [],
                            "chart_ids": [],
                        },
                    )
                ],
                stop_reason="tool_use",
            )
        ],
    )
    settings = Settings(_env_file=None, anthropic_api_key=None)  # type: ignore[call-arg]
    layer = load_semantic_layer(settings.semantic_layer_path)
    app = create_app(
        lambda: build_container(
            settings,
            llm=llm,
            warehouse=warehouse(),
            store=InMemoryStore(),
            retriever=KeywordRetriever(layer),
        )
    )
    with TestClient(app) as client:
        login(client)
        events = parse_sse(client.post("/api/ask", json={"question": "weather?"}).text)
        assert events[0][0] == "run_started"
        assert all(n == d["type"] for n, d in events)
        thread_id = events[0][1]["thread_id"]
        assert client.get(f"/api/threads/{thread_id}").json()["runs"][0]["status"] == (
            "cannot_answer"
        )
        login(client, "regional_emea", "ema")
        assert client.get(f"/api/threads/{thread_id}").status_code == 404
        mismatch = parse_sse(
            client.post("/api/ask", json={"question": "again", "thread_id": thread_id}).text
        )
        assert [n for n, _ in mismatch] == ["error"]


@pytest.fixture
def pg_store(pg_urls: PgUrls) -> Iterator[PostgresStore]:
    store = PostgresStore(pg_urls.appstate)
    store.migrate()
    yield store
    store.close()


@pytest.mark.integration
def test_report_roles_hold_against_the_real_app_state_database(pg_store: PostgresStore) -> None:
    with make_client(report_model(), store=pg_store) as client:
        login(client, "finance")
        _, report_id = create_report(client)
        assert [r["report_id"] for r in client.get("/api/reports").json()] == [report_id]
        assert client.get(f"/api/reports/{report_id}/export.html").status_code == 200

        login(client, "regional_emea", "ema")
        assert client.get("/api/reports").json() == []
        assert client.get(f"/api/reports/{report_id}").status_code == 404
        assert client.get(f"/api/reports/{report_id}/export.md").status_code == 404
