"""Report workflow end to end with a scripted model and a fake warehouse (no network).

The model double routes by prompt, not by call order, because sections are researched
concurrently: the planner and summary calls are `parse` calls keyed by output type, and a
section's `complete` calls are keyed by the section number in its first message.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any

import pytest
from pydantic import BaseModel

from analyst.agent.llm import fake_message, text, tool_use
from analyst.agent.service import AnalystService
from analyst.appstate import InMemoryStore
from analyst.config import Settings
from analyst.domain import Role
from analyst.events import (
    AnswerReady,
    ChartReady,
    ErrorEvent,
    Event,
    ReportReady,
    ReportSection,
    RunFinished,
    RunStarted,
    SqlExecuted,
    Status,
)
from analyst.reports import MAX_PARALLEL_SECTIONS, ReportPlan, ReportSummary, SectionPlan
from analyst.semantic import KeywordRetriever, load_semantic_layer
from tests.fakes import FakeWarehouse
from tests.unit.test_agent_behaviors import RecTracer

ACCOUNTS_SQL = "SELECT region, COUNT(*) AS n FROM analytics.accounts GROUP BY region"
INVOICES_SQL = "SELECT COUNT(*) AS n FROM analytics.invoices"
TICKETS_SQL = "SELECT COUNT(*) AS n FROM analytics.support_tickets"
BAR = {
    "mark": "bar",
    "encoding": {
        "x": {"field": "region", "type": "nominal"},
        "y": {"field": "n", "type": "quantitative"},
    },
}


@dataclass
class ReportModel:
    """ChatModel double. `sections[n]` is the script of section n (1-based)."""

    plans: list[ReportPlan] = field(default_factory=list)
    summaries: list[ReportSummary | None] = field(default_factory=list)
    sections: dict[int, list[Any]] = field(default_factory=dict)
    delay: float = 0.0
    section_delays: dict[int, float] = field(default_factory=dict)
    fail_parse: bool = False
    fail_parse_from: int = 10**9  # index of the first parse call that raises
    calls: list[dict[str, Any]] = field(default_factory=list)
    in_flight: int = 0
    peak: int = 0
    sections_in_flight: set[int] = field(default_factory=set)
    peak_sections: int = 0

    async def complete(
        self,
        *,
        model: str,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        effort: str,
        on_text: Any = None,
    ) -> Any:
        first = messages[0]["content"]
        match = re.search(r'"number": (\d+)', first)
        assert match, "section analysts must get the section brief as first message"
        n = int(match.group(1))
        self.calls.append({"kind": "complete", "section": n, "model": model, "messages": messages})
        self.sections_in_flight.add(n)
        self.peak_sections = max(self.peak_sections, len(self.sections_in_flight))
        try:
            await asyncio.sleep(self.section_delays.get(n, self.delay))
        finally:
            self.sections_in_flight.discard(n)
        step = self.sections[n].pop(0)
        msg: Any = step(messages) if callable(step) else step
        return msg.model_copy(update={"model": model})

    async def parse(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        output_format: type[BaseModel],
        max_tokens: int,
        effort: str,
    ) -> tuple[Any, Any]:
        self.calls.append(
            {
                "kind": "parse",
                "format": output_format.__name__,
                "model": model,
                "messages": messages,
            }
        )
        if self.fail_parse or len(self.calls_of("parse")) > self.fail_parse_from:
            raise RuntimeError("model down")
        queue: list[Any] = self.plans if output_format is ReportPlan else self.summaries
        result = queue.pop(0)
        return result, fake_message([text("{}")], model=model)

    def calls_of(self, kind: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["kind"] == kind]


def plan(titles: list[str] | None = None) -> ReportPlan:
    titles = titles or ["Customers", "Billing", "Support"]
    return ReportPlan(
        title="Quarterly <b>business</b> review",
        sections=[
            SectionPlan(
                title=t,
                goal=f"Understand {t.lower()}",
                questions=[f"What changed in {t.lower()}?"],
                metrics=["mrr", "not_a_metric"],
            )
            for t in titles
        ],
    )


def step(*blocks: Any):
    return fake_message(list(blocks), stop_reason="tool_use")


def run_sql(sql: str):
    return step(tool_use("run_sql", {"sql": sql, "purpose": "numbers"}))


def submit(markdown: str, *, query: str, charts: list[str] | None = None, **over: Any):
    args: dict[str, Any] = {
        "status": "answered",
        "answer_markdown": markdown,
        "assumptions": [],
        "primary_query_id": query,
        "query_ids": [query],
        "chart_ids": charts or [],
    }
    return step(tool_use("submit_answer", {**args, **over}))


def customers_script() -> list[Any]:
    return [
        run_sql(ACCOUNTS_SQL),
        step(
            tool_use(
                "make_chart", {"query_id": "s1_q1", "title": "Accounts by region", "spec": BAR}
            )
        ),
        submit(
            "# Customers\n\nThere are 20 accounts in EMEA, 10 in NA. <script>alert(1)</script>",
            query="s1_q1",
            charts=["s1_c1"],
            assumptions=["Counts are as of today."],
        ),
    ]


def billing_script() -> list[Any]:
    return [
        run_sql(INVOICES_SQL),
        submit("Billing issued 1,234 invoices.", query="s2_q1"),
    ]


def failing_script(attempts: int = 2) -> list[Any]:
    return [run_sql(TICKETS_SQL) for _ in range(attempts)]


def warehouse() -> FakeWarehouse:
    wh = FakeWarehouse()
    wh.add("group by region", ["region", "n"], [["NA", 10], ["EMEA", 20], ["APAC", 7]])
    wh.add("analytics.invoices", ["n"], [[1234]])
    wh.fail("analytics.support_tickets", "relation is broken")
    return wh


def make_service(
    llm: ReportModel,
    wh: FakeWarehouse | None = None,
    *,
    store: InMemoryStore | None = None,
    tracer: Any = None,
) -> AnalystService:
    settings = Settings(_env_file=None, anthropic_api_key=None, agent_max_sql_attempts=2)  # type: ignore[call-arg]
    layer = load_semantic_layer(settings.semantic_layer_path)
    return AnalystService(
        settings=settings,
        llm=llm,  # type: ignore[arg-type]
        warehouse=wh or warehouse(),
        layer=layer,
        retriever=KeywordRetriever(layer),
        store=store or InMemoryStore(),
        tracer=tracer,
    )


def standard_model(**kw: Any) -> ReportModel:
    return ReportModel(
        plans=[plan()],
        summaries=[
            ReportSummary(
                summary_markdown="- Accounts: 20 in EMEA, 10 in NA.\n- Billing: 1,234 invoices."
            )
        ],
        sections={1: customers_script(), 2: billing_script(), 3: failing_script()},
        **kw,
    )


def types(events: list[Event]) -> list[str]:
    return [e.type for e in events]


async def test_report_end_to_end_with_one_failing_section() -> None:
    llm = standard_model()
    service = make_service(llm)
    summary, events, record = await service.run_report(
        brief="Quarterly review of customers, billing and support", role=Role.FINANCE
    )

    # contract order: started, planning, progress, sections 0..2 in order, ready, finished
    assert isinstance(events[0], RunStarted)
    assert events[0].kind == "report"
    assert isinstance(events[-1], RunFinished)
    assert isinstance(events[-2], ReportReady)
    assert isinstance(events[1], Status)
    assert events[1].stage == "planning"
    sections = [e for e in events if isinstance(e, ReportSection)]
    assert [e.index for e in sections] == [0, 1, 2]
    assert [e.title for e in sections] == ["Customers", "Billing", "Support"]
    ready_pos = events.index(events[-2])
    assert all(events.index(e) < ready_pos for e in sections)
    summarizing = next(
        i for i, e in enumerate(events) if isinstance(e, Status) and e.stage == "summarizing"
    )
    assert all(events.index(e) < summarizing for e in sections)
    assert not any(isinstance(e, ErrorEvent) for e in events)
    assert any(isinstance(e, SqlExecuted) for e in events)
    assert any(isinstance(e, ChartReady) for e in events)

    # section content: verified, headings demoted later, charts and queries attached
    first, second, failed = sections
    assert "20 accounts in EMEA" in first.markdown
    assert first.chart_ids == ["s1_c1"]
    assert first.query_ids == ["s1_q1"]
    assert "Counts are as of today." in first.markdown
    assert second.query_ids == ["s2_q1"]
    assert failed.markdown.startswith("_This section could not be completed._")
    assert "relation is broken" in failed.markdown
    assert failed.chart_ids == []
    assert failed.query_ids == []

    # report ready carries the markdown; it is what is stored
    ready = events[-2]
    assert isinstance(ready, ReportReady)
    assert record is not None
    assert record.report_id == ready.report_id
    assert record.title == ready.title == "Quarterly <b>business</b> review"
    assert record.markdown == ready.markdown
    assert record.brief == "Quarterly review of customers, billing and support"
    assert record.role == Role.FINANCE
    assert "## Executive summary" in record.markdown
    assert "Sections not completed: Support (failed)." in record.markdown
    assert record.markdown.index("## Customers") < record.markdown.index("## Billing")
    assert "### Customers" in record.markdown  # model heading demoted under the section
    assert "## Appendix: queries" in record.markdown
    assert ACCOUNTS_SQL.split(" FROM")[0] in record.markdown

    # html: titles, chart svg, escaped content, no active content
    html = record.html
    assert html.startswith("<!doctype html>")
    for title in ("Customers", "Billing", "Support", "Executive summary"):
        assert f"<h2>{title}</h2>" in html
    assert "<svg" in html
    assert "Accounts by region" in html
    assert "<script>" not in html
    assert "alert(1)" in html
    assert "&lt;script&gt;" in html
    assert "&lt;b&gt;business&lt;/b&gt;" in html
    assert "Content-Security-Policy" in html

    # run summary
    assert summary.kind == "report"
    assert summary.status == "answered"
    assert summary.answer is not None
    assert summary.answer.answer_markdown == record.markdown
    assert summary.answer.verification.ok
    assert {q.query_id for q in summary.queries} == {"s1_q1", "s2_q1", "s3_q1", "s3_q2"}
    assert [c.chart_id for c in summary.charts] == ["s1_c1"]
    assert summary.failed_sql_attempts == 2
    stored = service.store.get_run(summary.run_id)
    assert stored is not None
    assert stored.status == "answered"
    assert service.store.list_reports()[0].report_id == record.report_id


async def test_report_streams_sections_in_index_order_when_they_finish_out_of_order() -> None:
    llm = standard_model(section_delays={1: 0.15, 2: 0.0, 3: 0.0})
    _, events, _ = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    order = [e.index for e in events if isinstance(e, ReportSection)]
    assert order == [0, 1, 2]
    # section 2's queries ran before section 1 finished: their events precede its ReportSection
    sql_s2 = next(
        i
        for i, e in enumerate(events)
        if isinstance(e, SqlExecuted) and e.query.query_id == "s2_q1"
    )
    first_section = next(i for i, e in enumerate(events) if isinstance(e, ReportSection))
    assert sql_s2 < first_section


async def test_concurrency_is_bounded_to_three_sections() -> None:
    titles = [f"Topic {i}" for i in range(1, 7)]  # the planner's maximum
    llm = ReportModel(
        plans=[plan(titles)],
        summaries=[ReportSummary(summary_markdown="Billing: 1,234 invoices.")],
        sections={i: billing_script_for(i) for i in range(1, 7)},
        delay=0.05,
    )
    _, events, record = await make_service(llm).run_report(brief="many topics", role=Role.FINANCE)
    assert MAX_PARALLEL_SECTIONS == 3
    assert llm.peak_sections == 3
    assert [e.index for e in events if isinstance(e, ReportSection)] == [0, 1, 2, 3, 4, 5]
    assert record is not None


def billing_script_for(n: int) -> list[Any]:
    return [
        run_sql(INVOICES_SQL),
        submit("Billing issued 1,234 invoices.", query=f"s{n}_q1"),
    ]


async def test_query_and_chart_ids_are_unique_across_sections() -> None:
    llm = standard_model()
    summary, _, _ = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    ids = [q.query_id for q in summary.queries]
    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"s\d_q\d", i) for i in ids)


async def test_cost_is_aggregated_over_planner_sections_and_summary() -> None:
    llm = standard_model()
    summary, _, _ = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    purposes = [u.purpose for u in summary.usage]
    assert purposes[0] == "report_plan"
    assert purposes[-1] == "report_summary"
    assert sorted(set(purposes)) == [
        "report_plan",
        "report_summary",
        "section_1",
        "section_2",
        "section_3",
    ]
    # section 1: three model calls, section 2: two, section 3: two; plus plan and summary
    assert len(summary.usage) == 1 + 3 + 2 + 2 + 1
    per_call = summary.usage[0].cost_usd
    assert per_call > 0  # priced by the requested model, the fake reports it back
    assert summary.cost_usd == pytest.approx(sum(u.cost_usd for u in summary.usage))
    assert summary.cost_usd == pytest.approx(per_call * len(summary.usage))
    finished = [
        e for e in await _events(make_service(standard_model())) if isinstance(e, RunFinished)
    ]
    assert finished[0].cost_usd == pytest.approx(per_call * 9)
    # planner and summary use the strong model like the analysts
    assert {c["model"] for c in llm.calls} == {Settings(_env_file=None).agent_model}  # type: ignore[call-arg]


async def _events(service: AnalystService) -> list[Event]:
    return [e async for e in service.report(brief="review", role=Role.FINANCE)]


async def test_planner_gets_semantic_layer_and_brief() -> None:
    llm = standard_model()
    await make_service(llm).run_report(brief="Review the enterprise segment", role=Role.FINANCE)
    plan_call = llm.calls_of("parse")[0]
    assert plan_call["format"] == "ReportPlan"
    assert "Review the enterprise segment" in plan_call["messages"][0]["content"]
    section_msg = llm.calls_of("complete")[0]["messages"][0]["content"]
    assert "Quarterly <b>business</b> review" in section_msg
    assert '"other_sections"' in section_msg
    assert '"metrics_to_use": [\n   "mrr"\n  ]' in section_msg or '"mrr"' in section_msg
    assert "not_a_metric" not in section_msg  # unknown metric names are dropped
    assert "ask_clarification is not available" in section_msg


async def test_plan_with_wrong_size_gets_one_retry_then_is_clamped() -> None:
    too_many = plan([f"T{i}" for i in range(8)])
    llm = ReportModel(
        plans=[too_many, plan([f"T{i}" for i in range(8)])],
        summaries=[ReportSummary(summary_markdown="Billing: 1,234 invoices.")],
        sections={i: billing_script_for(i) for i in range(1, 7)},
    )
    _, events, _ = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    assert len(llm.calls_of("parse")) == 3  # plan, corrective plan, summary
    retry_messages = llm.calls_of("parse")[1]["messages"]
    assert "has 8 sections" in retry_messages[-1]["content"]
    assert len([e for e in events if isinstance(e, ReportSection)]) == 6


async def test_unplannable_brief_ends_with_error_and_no_report() -> None:
    llm = ReportModel(plans=[None], summaries=[])  # type: ignore[list-item]
    service = make_service(llm)
    summary, events, record = await service.run_report(brief="x", role=Role.FINANCE)
    assert record is None
    assert summary.status == "error"
    assert not any(isinstance(e, ReportReady) for e in events)
    answer = next(e for e in events if isinstance(e, AnswerReady))
    assert "could not be planned" in answer.answer.answer_markdown
    assert isinstance(events[-1], RunFinished)
    assert events[-1].status == "error"
    assert service.store.list_reports() == []


async def test_model_failure_while_planning_is_a_clean_error() -> None:
    llm = ReportModel(fail_parse=True)
    summary, events, record = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    assert record is None
    assert summary.status == "error"
    assert (
        "model request failed"
        in next(e for e in events if isinstance(e, AnswerReady)).answer.answer_markdown
    )


async def test_summary_with_invented_figures_is_sent_back_once() -> None:
    llm = standard_model()
    llm.summaries = [
        ReportSummary(summary_markdown="Accounts grew 91% to 5,555."),
        ReportSummary(summary_markdown="There are 20 accounts in EMEA and 1,234 invoices."),
    ]
    _, _, record = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    assert record is not None
    assert "91%" not in record.markdown
    assert "20 accounts in EMEA and 1,234 invoices" in record.markdown
    retry = llm.calls_of("parse")[2]["messages"][-1]["content"]
    assert "91%" in retry
    assert "5,555" in retry


async def test_summary_that_stays_unverified_is_delivered_flagged() -> None:
    llm = standard_model()
    llm.summaries = [
        ReportSummary(summary_markdown="Accounts grew 91%."),
        ReportSummary(summary_markdown="Accounts grew 91% again."),
    ]
    summary, _, record = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    assert record is not None
    assert "Summary: Figures not matched to a query result: 91%." in record.markdown
    assert summary.answer is not None
    assert summary.answer.verification.unverified == ["91%"]


async def test_unverified_numbers_in_a_section_are_flagged_after_one_rejection() -> None:
    llm = standard_model()
    bad = "Accounts grew 91% to 5,555."
    llm.sections[1] = [
        run_sql(ACCOUNTS_SQL),
        submit(bad, query="s1_q1"),
        submit(bad, query="s1_q1"),
    ]
    summary, events, _ = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    section = next(e for e in events if isinstance(e, ReportSection))
    assert "Figures not matched to a query result: 91%, 5,555" in section.markdown
    assert summary.answer is not None
    assert "91%" in summary.answer.verification.unverified


async def test_summary_failure_falls_back_without_failing_the_report() -> None:
    llm = standard_model()
    llm.summaries = [None]
    _, events, record = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    assert record is not None
    assert "executive summary could not be written" in record.markdown
    assert isinstance(events[-2], ReportReady)


async def test_all_sections_failing_still_produces_a_report_with_error_status() -> None:
    llm = ReportModel(
        plans=[plan()],
        summaries=[],
        sections={1: failing_script(), 2: failing_script(), 3: failing_script()},
    )
    summary, events, record = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    assert summary.status == "error"
    assert record is not None
    assert "could not be completed" in record.markdown
    assert not llm.calls_of("parse")[1:]  # no summary call when nothing was answered
    assert isinstance(events[-1], RunFinished)
    assert events[-1].status == "error"


async def test_cannot_answer_section_is_reported_as_data_not_available() -> None:
    llm = standard_model()
    llm.sections[3] = [
        step(
            tool_use(
                "submit_answer",
                {
                    "status": "cannot_answer",
                    "answer_markdown": "Support data does not exist for this period.",
                    "assumptions": [],
                    "primary_query_id": "",
                    "query_ids": [],
                    "chart_ids": [],
                },
            )
        )
    ]
    _, events, record = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    section = [e for e in events if isinstance(e, ReportSection)][2]
    assert section.markdown.startswith("_The warehouse cannot answer this section._")
    assert record is not None
    assert "Support (data not available)" in record.markdown


async def test_clarification_is_refused_inside_a_section() -> None:
    llm = standard_model()
    llm.sections[2] = [
        step(
            tool_use(
                "ask_clarification", {"question": "Which revenue?", "options": ["MRR", "Billings"]}
            )
        ),
        run_sql(INVOICES_SQL),
        submit("Billing issued 1,234 invoices.", query="s2_q1"),
    ]
    _, events, _ = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    sections = [e for e in events if isinstance(e, ReportSection)]
    assert "1,234 invoices" in sections[1].markdown
    retry = next(
        c for c in llm.calls_of("complete") if c["section"] == 2 and len(c["messages"]) == 3
    )
    tool_result = retry["messages"][-1]["content"][0]
    assert tool_result["is_error"] is True
    assert "not available" in tool_result["content"]


async def test_a_crashing_section_does_not_stop_the_report() -> None:
    llm = standard_model()

    def boom(messages: list[dict[str, Any]]) -> Any:
        raise RuntimeError("model blew up")

    llm.sections[2] = [boom]
    _, events, record = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    # a model call that raises is turned into a clean error answer by the analyst loop
    sections = [e for e in events if isinstance(e, ReportSection)]
    assert [e.index for e in sections] == [0, 1, 2]
    assert sections[1].markdown.startswith("_This section could not be completed._")
    assert record is not None


async def test_empty_brief_is_rejected_before_anything_runs() -> None:
    service = make_service(standard_model())
    with pytest.raises(ValueError, match="needs a brief"):
        _ = [e async for e in service.report(brief="   ", role=Role.FINANCE)]
    assert service.store.list_runs() == []


async def test_report_runs_as_the_requesting_role() -> None:
    wh = warehouse()
    llm = standard_model()
    await make_service(llm, wh).run_report(brief="x", role=Role.REGIONAL_EMEA)
    assert {role for role, _ in wh.executed} == {Role.REGIONAL_EMEA}


async def test_planner_summary_and_sections_are_traced() -> None:
    tracer = RecTracer()
    llm = standard_model()
    await make_service(llm, tracer=tracer).run_report(brief="review", role=Role.FINANCE)
    assert tracer.runs[0]["kind"] == "report"
    names = [sp["name"] for sp in tracer.spans]
    assert "report.plan" in names
    assert "report.summary" in names
    assert {f"report.section.{i}" for i in (1, 2, 3)} <= set(names)
    plan_span = next(sp for sp in tracer.spans if sp["name"] == "report.plan")
    assert plan_span["kind"] == "generation"
    assert plan_span["updates"]["usage"].purpose == "report_plan"
    assert plan_span["updates"]["model"] == Settings(_env_file=None).agent_model  # type: ignore[call-arg]
    failed = next(sp for sp in tracer.spans if sp["name"] == "tool.run_sql")
    assert failed["kind"] == "tool"


async def test_system_prompts_are_byte_stable_across_runs() -> None:
    service = make_service(standard_model())
    analyst_before = service.system_blocks[0]["text"]
    planner_before = service._planner_system
    await service.run_report(brief="review", role=Role.FINANCE)
    assert service.system_blocks[0]["text"] == analyst_before
    assert service._planner_system == planner_before
    assert "# Metrics" in planner_before
    assert "mrr:" in planner_before


def _assistant_content(call: dict[str, Any], index: int) -> Any:
    return [m for m in call["messages"] if m["role"] == "assistant"][index]["content"]


async def test_plan_retry_replays_the_assistant_turn_as_returned() -> None:
    llm = ReportModel(
        plans=[plan([f"T{i}" for i in range(8)]), plan()],
        summaries=[ReportSummary(summary_markdown="Billing: 1,234 invoices.")],
        sections={i: billing_script_for(i) for i in range(1, 4)},
    )
    await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    replayed = _assistant_content(llm.calls_of("parse")[1], 0)
    assert replayed == [{"type": "text", "text": "{}"}]  # the original content blocks


async def test_failed_plan_retry_keeps_the_trimmed_first_plan() -> None:
    llm = ReportModel(
        plans=[plan([f"T{i}" for i in range(8)])],
        summaries=[ReportSummary(summary_markdown="Billing: 1,234 invoices.")],
        sections={i: billing_script_for(i) for i in range(1, 7)},
        fail_parse_from=1,
    )
    # the summary call also raises (index 2): the report still ships with the fallback
    _, events, record = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    assert record is not None
    assert len([e for e in events if isinstance(e, ReportSection)]) == 6


async def test_plan_with_too_few_sections_after_retry_is_a_planning_failure() -> None:
    llm = ReportModel(plans=[plan(["Only"]), plan(["Only"])], summaries=[])
    summary, events, record = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    assert record is None
    assert summary.status == "error"
    assert (
        "fewer than" in next(e for e in events if isinstance(e, AnswerReady)).answer.answer_markdown
    )


async def test_failed_summary_retry_delivers_the_first_summary_flagged() -> None:
    llm = standard_model(fail_parse_from=1)
    llm.summaries = [ReportSummary(summary_markdown="Accounts grew 91%.")]
    llm.fail_parse_from = 1  # plan ok (index 0), summary 1 ok? see below
    llm.plans = [plan()]
    # parse calls: plan (0), summary (1) -> make the retry (2) fail instead
    llm.fail_parse_from = 2
    summary, _, record = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    assert record is not None
    assert "Accounts grew 91%." in record.markdown
    assert summary.answer is not None
    assert summary.answer.verification.unverified == ["91%"]


async def test_summary_retry_replays_the_assistant_turn_as_returned() -> None:
    llm = standard_model()
    llm.summaries = [
        ReportSummary(summary_markdown="Accounts grew 91%."),
        ReportSummary(summary_markdown="There are 20 accounts in EMEA."),
    ]
    await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    assert _assistant_content(llm.calls_of("parse")[2], 0) == [{"type": "text", "text": "{}"}]


async def test_numbers_only_in_the_plan_are_not_treated_as_user_supplied() -> None:
    invented = ReportPlan(
        title="Review",
        sections=[
            SectionPlan(
                title=t,
                goal="Explain why MRR reached $4,812,337 and churn hit 7.35%",
                questions=["What happened?"],
                metrics=[],
            )
            for t in ("A", "B", "C")
        ],
    )
    llm = standard_model()
    llm.plans = [invented]
    claim = "MRR reached $4,812,337 while churn hit 7.35%."
    llm.sections[1] = [
        run_sql(INVOICES_SQL),
        submit(claim, query="s1_q1"),
        submit(claim, query="s1_q1"),
    ]
    _, events, _ = await make_service(llm).run_report(brief="review", role=Role.FINANCE)
    section = next(e for e in events if isinstance(e, ReportSection))
    assert "Figures not matched to a query result" in section.markdown
    assert "4,812,337" in section.markdown.split("Figures not matched")[1]


async def test_unverified_note_is_kept_on_a_cannot_answer_section() -> None:
    llm = standard_model()
    body = "Support is unavailable; last year it was 91%."
    refusal = step(
        tool_use(
            "submit_answer",
            {
                "status": "cannot_answer",
                "answer_markdown": body,
                "assumptions": [],
                "primary_query_id": "",
                "query_ids": [],
                "chart_ids": [],
            },
        )
    )
    llm.sections[3] = [refusal, refusal]
    _, events, _ = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    section = [e for e in events if isinstance(e, ReportSection)][2]
    assert "Figures not matched to a query result: 91%" in section.markdown


async def test_summarizing_status_is_emitted_even_when_no_section_answered() -> None:
    llm = ReportModel(
        plans=[plan()],
        summaries=[],
        sections={1: failing_script(), 2: failing_script(), 3: failing_script()},
    )
    _, events, _ = await make_service(llm).run_report(brief="x", role=Role.FINANCE)
    stages = [e.stage for e in events if isinstance(e, Status)]
    assert stages[-2:] == ["summarizing", "assembling"]
