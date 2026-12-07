"""Reports on real Postgres: row scope per role, persistence in the app-state database."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from analyst.agent.llm import fake_message, tool_use
from analyst.agent.service import AnalystService
from analyst.agent.tools import parse_tool_result
from analyst.config import Settings
from analyst.container import Container, build_container
from analyst.domain import Role
from analyst.events import ReportReady, ReportSection
from analyst.reports import ReportSummary
from tests.conftest import PgUrls
from tests.unit.test_report_service import ReportModel, plan, run_sql

pytestmark = pytest.mark.integration

REGIONS_SQL = "SELECT region, COUNT(*) AS n FROM analytics.accounts GROUP BY region ORDER BY region"
BAR = {
    "mark": "bar",
    "encoding": {
        "x": {"field": "region", "type": "nominal"},
        "y": {"field": "n", "type": "quantitative"},
    },
}


@pytest.fixture
def make_container(pg_urls: PgUrls) -> Iterator[Any]:
    made: list[Container] = []

    def make(llm: ReportModel) -> Container:
        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            warehouse_admin_dsn=pg_urls.admin,
            warehouse_finance_dsn=pg_urls.finance,
            warehouse_regional_dsn=pg_urls.regional,
            appstate_dsn=pg_urls.appstate,
        )
        c = build_container(settings, llm=llm)  # type: ignore[arg-type]
        made.append(c)
        return c

    yield make
    for c in made:
        c.close()


def report_section_script(n: int) -> list[Any]:
    """Run the regions query, chart it, then report the largest region from the result."""

    def submit(messages: list[dict[str, Any]]) -> Any:
        results = [
            parse_tool_result(b["content"])
            for m in messages[1:]
            if m["role"] == "user"
            for b in m["content"]
            if b["type"] == "tool_result" and "untrusted_data" in b["content"]
        ]
        result = results[0]
        rows = [r for r in result["rows"] if r[0] is not None]
        top = max(rows, key=lambda r: r[1])
        return fake_message(
            [
                tool_use(
                    "submit_answer",
                    {
                        "status": "answered",
                        "answer_markdown": f"Largest region: {top[0]} with {top[1]} accounts.",
                        "assumptions": [],
                        "primary_query_id": f"s{n}_q1",
                        "query_ids": [f"s{n}_q1"],
                        "chart_ids": [f"s{n}_c1"],
                    },
                )
            ],
            stop_reason="tool_use",
        )

    chart = fake_message(
        [
            tool_use(
                "make_chart",
                {"query_id": f"s{n}_q1", "title": f"Accounts by region ({n})", "spec": BAR},
            )
        ],
        stop_reason="tool_use",
    )
    return [run_sql(REGIONS_SQL), chart, submit]


def model() -> ReportModel:
    return ReportModel(
        plans=[plan()],
        summaries=[ReportSummary(summary_markdown="Accounts are concentrated in one region.")],
        sections={i: report_section_script(i) for i in (1, 2, 3)},
    )


async def test_report_runs_on_postgres_and_is_stored(make_container: Any) -> None:
    service: AnalystService = make_container(model()).service
    summary, events, record = await service.run_report(
        brief="Review accounts by region", role=Role.FINANCE
    )
    assert summary.status == "answered"
    assert summary.failed_sql_attempts == 0
    assert [e.index for e in events if isinstance(e, ReportSection)] == [0, 1, 2]
    assert record is not None
    ready = next(e for e in events if isinstance(e, ReportReady))
    stored = service.store.get_report(ready.report_id)
    assert stored is not None
    assert stored.html == record.html
    assert "<svg" in stored.html
    assert stored.markdown == ready.markdown
    assert stored.role == Role.FINANCE
    assert next(r.report_id for r in service.store.list_reports(role=Role.FINANCE)) == (
        ready.report_id
    )
    run = service.store.get_run(summary.run_id)
    assert run is not None
    assert run.kind == "report"
    assert len(run.charts) == 3
    assert {q.query_id for q in run.queries} == {"s1_q1", "s2_q1", "s3_q1"}
    assert all(q.executed_sql for q in run.queries)


async def test_report_respects_the_role_row_scope(make_container: Any) -> None:
    service: AnalystService = make_container(model()).service
    summary, _, record = await service.run_report(
        brief="Review accounts by region", role=Role.REGIONAL_EMEA
    )
    assert record is not None
    for q in summary.queries:
        assert {r[0] for r in q.rows} <= {"EMEA"}
    assert "Largest region: EMEA" in record.markdown
    other = service.store.list_reports(role=Role.FINANCE)
    assert all(r.report_id != record.report_id for r in other)
