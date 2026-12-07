"""The scripted demo model (tests/support) drives the real service end to end."""

from __future__ import annotations

from analyst.agent.service import AnalystService
from analyst.appstate import InMemoryStore
from analyst.config import Settings
from analyst.domain import Role
from analyst.events import AnswerReady, ChartReady, Clarification, ReportReady, ReportSection
from analyst.semantic import KeywordRetriever, load_semantic_layer
from tests.fakes import FakeWarehouse
from tests.support.demo_model import (
    CLARIFY_OPTIONS,
    DemoChatModel,
    choose_plan,
    needs_clarification,
)


def service(region_rows: list[list[object]] | None = None) -> AnalystService:
    wh = FakeWarehouse()
    wh.add(
        "generate_series", ["month_end", "mrr_usd"], [["2025-12-31", 3000.5], ["2026-11-30", 4500]]
    )
    wh.add("group by a.segment", ["segment", "active_accounts"], [["smb", 180], ["enterprise", 32]])
    regions = region_rows or [["NA", 511], ["EMEA", 300]]
    wh.add("coalesce(a.region", ["region", "active_accounts"], regions)
    settings = Settings(_env_file=None, anthropic_api_key=None)  # type: ignore[call-arg]
    layer = load_semantic_layer(settings.semantic_layer_path)
    return AnalystService(
        settings=settings,
        llm=DemoChatModel(),
        warehouse=wh,
        layer=layer,
        retriever=KeywordRetriever(layer),
        store=InMemoryStore(),
    )


def test_plan_choice_and_clarification_rules() -> None:
    assert choose_plan("accounts by region").key == "region"
    assert choose_plan("top industries").key == "industry"
    assert choose_plan("monthly MRR").key == "mrr_series"
    assert needs_clarification("What was our revenue last month?")
    assert not needs_clarification("What was our recurring revenue?")
    assert not needs_clarification("Billings (invoiced revenue)")


async def test_question_runs_a_query_draws_a_chart_and_verifies() -> None:
    summary, events = await service().run_ask(
        question="Show monthly MRR as a chart", role=Role.FINANCE
    )
    assert summary.status == "answered"
    assert summary.answer is not None
    assert summary.answer.verification.ok
    assert summary.answer.verification.numbers_checked == 2
    assert [c.chart_id for c in summary.charts] == ["c1"]
    assert any(isinstance(e, ChartReady) for e in events)


async def test_a_single_visible_region_is_not_called_the_largest() -> None:
    svc = service(region_rows=[["EMEA", 300]])
    summary, _ = await svc.run_ask(question="Accounts by region", role=Role.REGIONAL_EMEA)
    assert summary.answer is not None
    assert summary.answer.answer_markdown.startswith("Only **EMEA** is visible to this role")
    assert summary.answer.verification.ok


async def test_bare_revenue_asks_and_the_choice_continues_the_thread() -> None:
    svc = service()
    first, events = await svc.run_ask(question="What was our revenue?", role=Role.FINANCE)
    assert first.status == "needs_clarification"
    clar = next(e for e in events if isinstance(e, Clarification))
    assert clar.options == CLARIFY_OPTIONS
    assert not first.queries
    second, _ = await svc.run_ask(
        question=CLARIFY_OPTIONS[0], role=Role.FINANCE, thread_id=first.thread_id
    )
    assert second.thread_id == first.thread_id
    assert second.status == "answered"
    assert second.queries
    assert "mrr" in second.queries[0].sql.lower()


async def test_report_has_three_sections_and_a_summary() -> None:
    _, events, record = await service().run_report(
        brief="Monthly revenue review for November 2026", role=Role.FINANCE
    )
    sections = [e for e in events if isinstance(e, ReportSection)]
    assert [e.index for e in sections] == [0, 1, 2]
    assert any(isinstance(e, ReportReady) for e in events)
    assert not any(isinstance(e, AnswerReady) for e in events)
    assert record is not None
    assert "## Executive summary" in record.markdown
