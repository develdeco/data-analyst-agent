r"""The report workflow as a LangGraph graph.

    START -> plan --Send per section--> research (<= 3 at once) -> summarize -> assemble -> END
                 \-> END when no plan could be made

`research` runs the analyst loop of the ask flow (same system prompt, tools and verified
submit_answer) on one section; its own tool runner keeps the section's queries and charts,
with ids prefixed per section so they are unique across the report. Finished sections are
streamed in index order. `summarize` writes the executive summary and checks its figures
against the sections' query results. `assemble` renders the Markdown and HTML exports.
Dependencies travel in the runtime context (like the ask graph), never in state.
"""

from __future__ import annotations

import asyncio
import logging
import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send

from analyst.agent.graph import (
    AgentDeps,
    AskState,
    route_after_analyst,
    route_after_tools,
)
from analyst.agent.graph import (
    analyst as analyst_node,
)
from analyst.agent.graph import (
    tools as tools_node,
)
from analyst.agent.llm import ChatModel, model_error_reason
from analyst.agent.pricing import message_usage
from analyst.agent.prompts import NO_ANSWER_REPLY, recursion_reply
from analyst.agent.tools import ToolRunner
from analyst.agent.verifier import verify_numbers
from analyst.config import Settings
from analyst.domain import (
    Answer,
    AnswerStatus,
    ChartArtifact,
    LLMUsage,
    QueryRecord,
    Role,
    Verification,
)
from analyst.events import Event, ReportSection, Status
from analyst.reports.export import render_html, render_markdown
from analyst.reports.models import (
    MAX_SECTIONS,
    MIN_SECTIONS,
    ReportDocument,
    ReportPlan,
    ReportSummary,
    SectionDoc,
    SectionOutcome,
    SectionPlan,
)
from analyst.reports.prompts import (
    PLAN_FAILED_REPLY,
    SUMMARY_SYSTEM,
    build_planner_message,
    build_section_message,
    build_summary_message,
    fallback_summary,
    incomplete_sections_note,
    plan_size_feedback,
    section_failure_markdown,
    section_run_failure,
    summary_rejected_reply,
    unverified_note,
)
from analyst.semantic.models import SemanticLayer
from analyst.semantic.retrieval import SemanticRetriever
from analyst.sqlsafety import GuardedExecutor
from analyst.tracing import Tracer

log = logging.getLogger(__name__)

MAX_PARALLEL_SECTIONS = 3
PLAN_PURPOSE = "report_plan"
SUMMARY_PURPOSE = "report_summary"
_PLAN_ATTEMPTS = 2
_SUMMARY_ATTEMPTS = 2
_PLAN_MAX_TOKENS = 4000
_SUMMARY_MAX_TOKENS = 4000

Emit = Callable[[Event], Awaitable[None]]


class SectionSequencer:
    """Emits ReportSection events in index order, however the sections finish."""

    def __init__(self, emit: Emit) -> None:
        self._emit = emit
        self._ready: dict[int, SectionOutcome] = {}
        self._next = 0
        self._lock = asyncio.Lock()

    async def complete(self, outcome: SectionOutcome) -> None:
        async with self._lock:
            self._ready[outcome.index] = outcome
            while self._next in self._ready:
                o = self._ready.pop(self._next)
                self._next += 1
                await self._emit(
                    ReportSection(
                        index=o.index,
                        title=o.title,
                        markdown=o.markdown,
                        chart_ids=o.chart_ids,
                        query_ids=o.query_ids,
                    )
                )


@dataclass
class ReportDeps:
    settings: Settings
    llm: ChatModel
    system: list[dict[str, Any]]  # the analyst system prompt, shared with the ask flow
    planner_system: str
    layer: SemanticLayer
    retriever: SemanticRetriever
    executor: GuardedExecutor
    emit: Emit
    role: Role
    brief: str
    tracer: Tracer
    section_graph: Any
    plan_usage: list[LLMUsage] = field(default_factory=list)
    summary_usage: list[LLMUsage] = field(default_factory=list)
    sequencer: SectionSequencer | None = None


@dataclass
class ReportResult:
    """What the workflow hands back to the service."""

    status: AnswerStatus
    title: str = ""
    markdown: str = ""
    html: str = ""
    error: str | None = None  # set when no report was produced
    queries: list[QueryRecord] = field(default_factory=list)
    charts: list[ChartArtifact] = field(default_factory=list)
    appendix_query_ids: list[str] = field(default_factory=list)
    usage: list[LLMUsage] = field(default_factory=list)
    verification: Verification = field(default_factory=Verification)
    sections: list[SectionOutcome] = field(default_factory=list)

    @property
    def produced(self) -> bool:
        return self.error is None


class ReportState(TypedDict, total=False):
    plan: dict[str, Any] | None
    plan_error: str | None
    outcomes: Annotated[list[SectionOutcome], operator.add]
    summary: dict[str, Any]
    result: ReportResult


# -- planning ----------------


def _tidy_plan(plan: ReportPlan, deps: ReportDeps) -> ReportPlan:
    known = {m.name for m in deps.layer.metrics}
    sections: list[SectionPlan] = []
    for i, s in enumerate(plan.sections[:MAX_SECTIONS]):
        title = s.title.strip() or f"Section {i + 1}"
        goal = s.goal.strip() or title
        questions = [q.strip() for q in s.questions if q.strip()] or [goal]
        sections.append(
            SectionPlan(
                title=title,
                goal=goal,
                questions=questions,
                metrics=[m for m in dict.fromkeys(s.metrics) if m in known],
            )
        )
    return ReportPlan(
        title=plan.title.strip() or deps.brief.strip()[:80] or "Report", sections=sections
    )


async def plan_report(deps: ReportDeps) -> tuple[ReportPlan | None, str]:
    """(plan, "") or (None, reason). One corrective retry when the size is off."""
    s = deps.settings
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": build_planner_message(deps.brief, deps.role)}
    ]
    plan: ReportPlan | None = None
    for attempt in range(_PLAN_ATTEMPTS):
        with deps.tracer.span(
            "report.plan",
            kind="generation",
            input={"model": s.agent_model, "attempt": attempt + 1, "messages": messages},
        ) as span:
            try:
                parsed, msg = await deps.llm.parse(
                    model=s.agent_model,
                    system=deps.planner_system,
                    messages=messages,
                    output_format=ReportPlan,
                    max_tokens=_PLAN_MAX_TOKENS,
                    effort=s.agent_effort,
                )
            except Exception as exc:
                span.update(level="ERROR", status_message=f"{exc.__class__.__name__}: {exc}")
                if plan is not None and len(plan.sections) >= MIN_SECTIONS:
                    break  # the corrective retry failed: keep the first plan, trimmed
                return None, f"the model request failed ({model_error_reason(exc)})"
            usage = message_usage(msg, PLAN_PURPOSE, requested_model=s.agent_model)
            deps.plan_usage.append(usage)
            span.update(
                output=parsed.model_dump() if parsed else None, usage=usage, model=usage.model
            )
        if parsed is None:
            if plan is not None and len(plan.sections) >= MIN_SECTIONS:
                break
            return None, "the model declined to plan this report"
        plan = parsed
        if MIN_SECTIONS <= len(plan.sections) <= MAX_SECTIONS:
            break
        messages += [
            # replayed exactly as returned (thinking blocks and signatures included)
            {
                "role": "assistant",
                "content": [b.model_dump(exclude_none=True) for b in msg.content],
            },
            {"role": "user", "content": plan_size_feedback(len(plan.sections))},
        ]
    if plan is None or len(plan.sections) < MIN_SECTIONS:
        count = 0 if plan is None else len(plan.sections)
        return None, f"the plan has {count} sections, fewer than the {MIN_SECTIONS} required"
    return _tidy_plan(plan, deps), ""


async def plan_node(state: ReportState, runtime: Runtime[ReportDeps]) -> dict[str, Any]:
    deps = runtime.context
    await deps.emit(Status(stage="planning", message="Planning the report"))
    plan, reason = await plan_report(deps)
    if plan is None:
        return {"plan_error": PLAN_FAILED_REPLY.format(reason=reason)}
    deps.sequencer = SectionSequencer(deps.emit)
    return {"plan": plan.model_dump()}


def fan_out(state: ReportState) -> list[Send] | str:
    plan = state.get("plan")
    if not plan:
        return END
    return [Send("research", {"index": i, "plan": plan}) for i in range(len(plan["sections"]))]


# -- section research ----------------


def build_section_graph() -> Any:
    """The analyst loop of the ask flow without routing or an answer event."""

    async def finalize(state: AskState) -> dict[str, Any]:
        return {}

    g = StateGraph(AskState, context_schema=AgentDeps)
    g.add_node("analyst", analyst_node)
    g.add_node("tools", tools_node)
    g.add_node("finalize", finalize)
    g.add_edge(START, "analyst")
    g.add_conditional_edges("analyst", route_after_analyst, ["tools", "analyst", "finalize"])
    g.add_conditional_edges("tools", route_after_tools, ["analyst", "finalize"])
    g.add_edge("finalize", END)
    return g.compile()


def _outcome(
    index: int, title: str, answer: Answer, runner: ToolRunner, usage: list[LLMUsage]
) -> SectionOutcome:
    status: AnswerStatus = answer.status
    body = answer.answer_markdown.strip()
    if status == "needs_clarification":
        status, body = "error", section_run_failure("it needed a clarification nobody could give")
    if status == "answered" and not body:
        status, body = "error", NO_ANSWER_REPLY
    if status == "answered":
        markdown = body
        if answer.assumptions:
            markdown += "\n\n**Assumptions**\n\n" + "\n".join(f"- {a}" for a in answer.assumptions)
    else:
        markdown = section_failure_markdown(status, body)
    if answer.verification.unverified:
        markdown += "\n\n_" + unverified_note(answer.verification.unverified) + "_"
    return SectionOutcome(
        index=index,
        title=title,
        status=status,
        markdown=markdown,
        chart_ids=list(answer.chart_ids),
        query_ids=list(answer.query_ids),
        verification=answer.verification,
        queries=list(runner.queries),
        charts=list(runner.charts),
        usage=usage,
    )


async def run_section(deps: ReportDeps, plan: ReportPlan, index: int) -> SectionOutcome:
    s = deps.settings
    section = plan.sections[index]
    # Verification treats numbers in `question` as user-supplied, so it carries only the
    # user's brief; model-written plan text must not launder figures (ADR 0047).
    question = deps.brief
    runner = ToolRunner(
        executor=deps.executor,
        layer=deps.layer,
        retriever=deps.retriever,
        question=question,
        rows_shown_to_model=s.rows_shown_to_model,
        max_failed_sql=s.agent_max_sql_attempts,
        id_prefix=f"s{index + 1}_",
        allow_clarification=False,
    )
    sdeps = AgentDeps(
        settings=s,
        llm=deps.llm,
        system=deps.system,
        tools=runner,
        emit=deps.emit,
        role=deps.role,
        question=question,
        tracer=deps.tracer,
        first_message=build_section_message(
            brief=deps.brief,
            report_title=plan.title,
            role=deps.role,
            index=index,
            section=section,
            all_titles=[x.title for x in plan.sections],
            layer=deps.layer,
        ),
        usage_purpose=f"section_{index + 1}",
    )
    with deps.tracer.span(
        f"report.section.{index + 1}", kind="agent", input={"title": section.title}
    ) as span:
        try:
            final = await deps.section_graph.ainvoke(
                {"messages": [], "llm_calls": 0, "nudged": False, "answer": None},
                config={"recursion_limit": s.agent_max_steps * 3 + 10},
                context=sdeps,
            )
            answer = Answer.model_validate(
                final.get("answer") or {"status": "error", "answer_markdown": NO_ANSWER_REPLY}
            )
        except GraphRecursionError:
            answer = Answer(status="error", answer_markdown=recursion_reply())
        except Exception as exc:
            log.exception("report section %s failed", index + 1)
            span.update(level="ERROR", status_message=f"{exc.__class__.__name__}: {exc}")
            answer = Answer(
                status="error", answer_markdown=section_run_failure(model_error_reason(exc))
            )
        outcome = _outcome(index, section.title, answer, runner, sdeps.usage)
        span.update(output={"status": outcome.status, "queries": len(outcome.queries)})
    return outcome


async def research_node(state: Any, runtime: Runtime[ReportDeps]) -> dict[str, Any]:
    """Runs on a Send payload: {"index": int, "plan": dict}, not on the graph state."""
    deps = runtime.context
    plan = ReportPlan.model_validate(state["plan"])
    index: int = state["index"]
    await deps.emit(
        Status(
            stage="researching",
            message=f"Section {index + 1} of {len(plan.sections)}: {plan.sections[index].title}",
        )
    )
    outcome = await run_section(deps, plan, index)
    assert deps.sequencer is not None
    await deps.sequencer.complete(outcome)
    return {"outcomes": [outcome]}


# -- summary ----------------


def _by_index(outcomes: list[SectionOutcome]) -> list[SectionOutcome]:
    return sorted(outcomes, key=lambda o: o.index)


def _failure_reason(o: SectionOutcome) -> str:
    return {"cannot_answer": "data not available", "refused": "refused"}.get(o.status, "failed")


async def summarize_node(state: ReportState, runtime: Runtime[ReportDeps]) -> dict[str, Any]:
    deps = runtime.context
    s = deps.settings
    plan = ReportPlan.model_validate(state.get("plan"))
    outcomes = _by_index(state.get("outcomes", []))
    answered = [o for o in outcomes if o.status == "answered"]
    titles = [o.title for o in outcomes]
    gaps = [o.title for o in outcomes if o.status != "answered"]
    fallback = {"markdown": fallback_summary(titles, gaps), "unverified": [], "checked": 0}
    await deps.emit(Status(stage="summarizing", message="Writing the executive summary"))
    if not answered:
        return {"summary": fallback}
    ok_queries = [q for o in outcomes for q in o.queries if q.status == "ok"]
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": build_summary_message(deps.brief, plan.title, outcomes)}
    ]
    first: dict[str, Any] | None = None
    for attempt in range(_SUMMARY_ATTEMPTS):
        with deps.tracer.span(
            "report.summary",
            kind="generation",
            input={"model": s.agent_model, "attempt": attempt + 1, "messages": messages},
        ) as span:
            try:
                parsed, msg = await deps.llm.parse(
                    model=s.agent_model,
                    system=SUMMARY_SYSTEM,
                    messages=messages,
                    output_format=ReportSummary,
                    max_tokens=_SUMMARY_MAX_TOKENS,
                    effort=s.agent_effort,
                )
            except Exception as exc:
                span.update(level="ERROR", status_message=f"{exc.__class__.__name__}: {exc}")
                return {"summary": first or fallback}
            usage = message_usage(msg, SUMMARY_PURPOSE, requested_model=s.agent_model)
            deps.summary_usage.append(usage)
            span.update(
                output=parsed.model_dump() if parsed else None, usage=usage, model=usage.model
            )
        if parsed is None or not parsed.summary_markdown.strip():
            return {"summary": first or fallback}
        text = parsed.summary_markdown.strip()
        check = verify_numbers(text, ok_queries, question=deps.brief)
        result = {
            "markdown": text,
            "unverified": check.unverified,
            "checked": check.numbers_checked,
        }
        if not check.unverified or attempt == _SUMMARY_ATTEMPTS - 1:
            return {"summary": result}
        first = result  # kept (flagged as unverified) if the corrective retry fails
        messages += [
            {
                "role": "assistant",
                "content": [b.model_dump(exclude_none=True) for b in msg.content],
            },
            {"role": "user", "content": summary_rejected_reply(check.unverified)},
        ]
    return {"summary": fallback}  # unreachable: the last attempt returns above


# -- assembly ----------------


def overall_status(outcomes: list[SectionOutcome]) -> AnswerStatus:
    statuses = {o.status for o in outcomes}
    if "answered" in statuses:
        return "answered"
    if "error" in statuses:
        return "error"
    if statuses == {"refused"}:
        return "refused"
    return "cannot_answer"


async def assemble_node(state: ReportState, runtime: Runtime[ReportDeps]) -> dict[str, Any]:
    deps = runtime.context
    plan = ReportPlan.model_validate(state.get("plan"))
    outcomes = _by_index(state.get("outcomes", []))
    summary = state.get("summary", {})
    await deps.emit(Status(stage="assembling", message="Rendering the report"))

    all_charts = {c.chart_id: c for o in outcomes for c in o.charts}
    all_queries = {q.query_id: q for o in outcomes for q in o.queries}
    shown_charts: dict[str, ChartArtifact] = {}
    appendix: dict[str, QueryRecord] = {}
    for o in outcomes:
        for cid in o.chart_ids:
            if cid in all_charts:
                shown_charts[cid] = all_charts[cid]
        for qid in o.query_ids:
            q = all_queries.get(qid)
            if q is not None and q.status == "ok":
                appendix[qid] = q

    notes: list[str] = []
    gaps = [(o.title, _failure_reason(o)) for o in outcomes if o.status != "answered"]
    if gaps:
        notes.append(incomplete_sections_note(gaps))
    if summary.get("unverified"):
        notes.append("Summary: " + unverified_note(summary["unverified"]))

    doc = ReportDocument(
        title=plan.title,
        brief=deps.brief,
        summary_markdown=summary.get("markdown", ""),
        sections=[
            SectionDoc(o.title, o.markdown, o.status, list(o.chart_ids), list(o.query_ids))
            for o in outcomes
        ],
        charts=list(shown_charts.values()),
        queries=list(appendix.values()),
        role=deps.role.value,
        data_through=deps.layer.calendar.data_complete_through,
        notes=notes,
    )
    markdown = render_markdown(doc)
    html = await asyncio.to_thread(render_html, doc)

    unverified = [n for o in outcomes for n in o.verification.unverified]
    unverified += list(summary.get("unverified", []))
    checked = sum(o.verification.numbers_checked for o in outcomes) + summary.get("checked", 0)
    result = ReportResult(
        status=overall_status(outcomes),
        title=plan.title,
        markdown=markdown,
        html=html,
        queries=[q for o in outcomes for q in o.queries],
        charts=[c for o in outcomes for c in o.charts],
        appendix_query_ids=list(appendix),
        usage=[
            *deps.plan_usage,
            *(u for o in outcomes for u in o.usage),
            *deps.summary_usage,
        ],
        verification=Verification(numbers_checked=checked, unverified=unverified),
        sections=outcomes,
    )
    return {"result": result}


def build_report_graph() -> Any:
    g = StateGraph(ReportState, context_schema=ReportDeps)
    g.add_node("plan", plan_node)
    g.add_node("research", research_node)
    g.add_node("summarize", summarize_node)
    g.add_node("assemble", assemble_node)
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", fan_out, ["research", END])
    g.add_edge("research", "summarize")
    g.add_edge("summarize", "assemble")
    g.add_edge("assemble", END)
    return g.compile()


async def run_report_workflow(graph: Any, deps: ReportDeps) -> ReportResult:
    """Run the report graph. A plan that cannot be made returns a result with `error`."""
    state = await graph.ainvoke(
        {"outcomes": []},
        config={"max_concurrency": MAX_PARALLEL_SECTIONS, "recursion_limit": 25},
        context=deps,
    )
    result = state.get("result")
    if result is None:
        return ReportResult(
            status="error",
            error=state.get("plan_error") or PLAN_FAILED_REPLY.format(reason="unknown"),
            usage=list(deps.plan_usage),
        )
    return result
