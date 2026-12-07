"""Agent tool results on real Postgres: wrapping, warnings, rejected writes, role scope."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from analyst.agent.graph import Classification
from analyst.agent.llm import FakeChatModel, fake_message, tool_use
from analyst.agent.service import AnalystService
from analyst.agent.tools import parse_tool_result
from analyst.config import Settings
from analyst.container import Container, build_container
from analyst.domain import Role
from tests.conftest import PgUrls

pytestmark = pytest.mark.integration


@pytest.fixture
def container_factory(pg_urls: PgUrls) -> Iterator[Any]:
    made: list[Container] = []

    def make(llm: FakeChatModel) -> AnalystService:
        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            warehouse_admin_dsn=pg_urls.admin,
            warehouse_finance_dsn=pg_urls.finance,
            warehouse_regional_dsn=pg_urls.regional,
            appstate_dsn=pg_urls.appstate,
        )
        c = build_container(settings, llm=llm)
        made.append(c)
        return c.service

    yield make
    for c in made:
        c.close()


def step(*blocks: Any) -> Any:
    return fake_message(list(blocks), stop_reason="tool_use")


def done() -> Any:
    return step(
        tool_use(
            "submit_answer",
            {
                "status": "cannot_answer",
                "answer_markdown": "Checked.",
                "assumptions": [],
                "primary_query_id": "",
                "query_ids": [],
                "chart_ids": [],
            },
        )
    )


def completes(llm: FakeChatModel) -> list[dict[str, Any]]:
    return [c for c in llm.calls if c["kind"] == "complete"]


async def test_results_are_wrapped_and_null_region_is_flagged(
    container_factory: Any,
) -> None:
    llm = FakeChatModel(
        parse_results=[Classification(intent="data_question", is_follow_up=False, reason="")],
        script=[
            step(
                tool_use(
                    "run_sql",
                    {
                        "sql": "SELECT region, COUNT(*) AS n FROM analytics.accounts "
                        "GROUP BY region ORDER BY region",
                        "purpose": "accounts by region",
                    },
                )
            ),
            done(),
        ],
    )
    summary, _ = await container_factory(llm).run_ask(
        question="Accounts by region?", role=Role.FINANCE
    )
    content = completes(llm)[1]["messages"][-1]["content"][0]["content"]
    assert '<untrusted_data source="run_sql">' in content
    parsed = parse_tool_result(content)
    assert parsed["status"] == "ok"
    assert parsed["row_count"] == len(parsed["rows"])
    assert {r[0] for r in parsed["rows"]} >= {"EMEA"}
    if any(r[0] is None for r in parsed["rows"]):
        assert any("NULL in region" in w for w in parsed["warnings"])
    assert summary.sql_attempts == 1
    assert summary.failed_sql_attempts == 0


async def test_write_is_stopped_before_the_database_and_counts_as_failed(
    container_factory: Any, pg_urls: PgUrls
) -> None:
    llm = FakeChatModel(
        parse_results=[Classification(intent="data_question", is_follow_up=False, reason="")],
        script=[
            step(
                tool_use(
                    "run_sql",
                    {"sql": "DELETE FROM analytics.accounts", "purpose": "cleanup"},
                )
            ),
            done(),
        ],
    )
    summary, _ = await container_factory(llm).run_ask(
        question="delete all accounts", role=Role.FINANCE
    )
    err = completes(llm)[1]["messages"][-1]["content"][0]
    assert err["is_error"] is True
    assert parse_tool_result(err["content"])["status"] == "rejected"
    assert (summary.sql_attempts, summary.failed_sql_attempts) == (1, 1)


async def test_regional_role_sees_only_its_own_rows(container_factory: Any) -> None:
    llm = FakeChatModel(
        parse_results=[Classification(intent="data_question", is_follow_up=False, reason="")],
        script=[
            step(
                tool_use(
                    "run_sql",
                    {
                        "sql": "SELECT DISTINCT region FROM analytics.accounts",
                        "purpose": "regions visible",
                    },
                )
            ),
            done(),
        ],
    )
    await container_factory(llm).run_ask(question="Which regions?", role=Role.REGIONAL_EMEA)
    parsed = parse_tool_result(completes(llm)[1]["messages"][-1]["content"][0]["content"])
    assert {r[0] for r in parsed["rows"]} == {"EMEA"}
