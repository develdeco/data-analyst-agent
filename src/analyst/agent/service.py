"""Run orchestration: thread handling, event streaming, persistence of run summaries.

`AnalystService.ask` and `AnalystService.report` are the entry points used by the API
(streamed over SSE) and by the eval runner (`run_ask` / `run_report`, which collect the
stream).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from langgraph.errors import GraphRecursionError

from analyst.agent.graph import AgentDeps, build_ask_graph
from analyst.agent.llm import ChatModel
from analyst.agent.prompts import build_analyst_system_prompt, recursion_reply, run_failure_reply
from analyst.agent.tools import ToolRunner
from analyst.appstate.store import AppStore, ReportRecord
from analyst.config import Settings
from analyst.domain import Answer, AnswerStatus, Role, RunSummary
from analyst.events import AnswerReady, ErrorEvent, Event, ReportReady, RunFinished, RunStarted
from analyst.reports import (
    ReportDeps,
    ReportResult,
    build_report_graph,
    build_section_graph,
    run_report_workflow,
)
from analyst.reports.prompts import build_planner_system_prompt
from analyst.semantic.models import SemanticLayer
from analyst.semantic.retrieval import SemanticRetriever
from analyst.sqlsafety import AuditLog, GuardedExecutor, SqlPolicy
from analyst.tracing import NoopTracer, TraceHandle, Tracer
from analyst.warehouse.base import Warehouse


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


async def _drain(queue: asyncio.Queue[Event], task: asyncio.Future[Any]) -> AsyncIterator[Event]:
    """Yield queued events until `task` is done, then whatever is left in the queue."""
    while True:
        getter = asyncio.ensure_future(queue.get())
        try:
            done, _ = await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not getter.done():
                getter.cancel()
        if getter in done:
            yield getter.result()
            continue
        break
    while not queue.empty():
        yield queue.get_nowait()


class ThreadRoleMismatchError(ValueError):
    """A thread belongs to one role; switching roles starts a new thread."""


class AnalystService:
    def __init__(
        self,
        *,
        settings: Settings,
        llm: ChatModel,
        warehouse: Warehouse,
        layer: SemanticLayer,
        retriever: SemanticRetriever,
        store: AppStore,
        tracer: Tracer | None = None,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.warehouse = warehouse
        self.layer = layer
        self.retriever = retriever
        self.store = store
        self.tracer = tracer or NoopTracer()
        self._graph = build_ask_graph()
        self._report_graph = build_report_graph()
        self._section_graph = build_section_graph()
        self._planner_system = build_planner_system_prompt(layer)
        self.system_blocks: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": build_analyst_system_prompt(layer),
                "cache_control": {"type": "ephemeral"},
            }
        ]

    def executor_for(self, role: Role, audit: AuditLog | None = None) -> GuardedExecutor:
        policy = SqlPolicy(dialect=self.warehouse.dialect, row_limit=self.settings.sql_row_limit)
        return GuardedExecutor(
            self.warehouse,
            role=role,
            policy=policy,
            timeout_ms=self.settings.sql_statement_timeout_ms,
            audit=audit,
        )

    async def ask(
        self,
        *,
        question: str,
        role: Role,
        thread_id: str | None = None,
        user_name: str = "demo",
        audit: AuditLog | None = None,
    ) -> AsyncIterator[Event]:
        s = self.settings
        run_id = new_id("run")
        thread_id = thread_id or new_id("thr")
        thread = await asyncio.to_thread(self.store.get_thread, thread_id)
        if thread is None:
            await asyncio.to_thread(
                self.store.create_thread,
                thread_id=thread_id,
                role=role,
                user_name=user_name,
                title=question[:120],
            )
            history: list[RunSummary] = []
        else:
            if thread.role != role:
                raise ThreadRoleMismatchError("this thread belongs to a different role")
            history = [r for r in thread.runs if r.status != "running"]

        queue: asyncio.Queue[Event] = asyncio.Queue()

        async def emit(event: Event) -> None:
            await queue.put(event)

        runner = ToolRunner(
            executor=self.executor_for(role, audit),
            layer=self.layer,
            retriever=self.retriever,
            question=question,
            rows_shown_to_model=s.rows_shown_to_model,
            max_failed_sql=s.agent_max_sql_attempts,
        )
        deps = AgentDeps(
            settings=s,
            llm=self.llm,
            system=self.system_blocks,
            tools=runner,
            emit=emit,
            role=role,
            question=question,
            history=history,
            tracer=self.tracer,
        )
        summary = RunSummary(
            run_id=run_id,
            thread_id=thread_id,
            kind="ask",
            role=role,
            question=question,
            status="running",
            agent_model=s.agent_model,
            classifier_model=s.classifier_model,
        )
        await asyncio.to_thread(self.store.save_run, summary)
        yield RunStarted(run_id=run_id, thread_id=thread_id, kind="ask", role=role.value)

        started = time.perf_counter()
        trace_ids: dict[str, str | None] = {"id": None, "url": None}

        async def drive() -> dict[str, Any]:
            with self.tracer.run(
                run_id=run_id,
                thread_id=thread_id,
                role=role.value,
                kind="ask",
                question=question,
                user_name=user_name,
            ) as trace:
                trace_ids["id"], trace_ids["url"] = trace.trace_id, trace.trace_url
                try:
                    state = await self._graph.ainvoke(
                        {"messages": [], "llm_calls": 0, "nudged": False, "answer": None},
                        config={"recursion_limit": s.agent_max_steps * 3 + 10},
                        context=deps,
                    )
                except Exception as exc:
                    _trace_failure(trace, exc)
                    raise
                raw = state.get("answer")
                if raw is not None:
                    done = Answer.model_validate(raw)
                    _trace_output(trace, status=done.status, markdown=done.answer_markdown)
                return state

        task = asyncio.create_task(drive())
        try:
            async for event in _drain(queue, task):
                yield event
            error: str | None = None
            try:
                final_state = task.result()
                answer = Answer.model_validate(final_state.get("answer") or {"status": "error"})
            except GraphRecursionError:
                answer = Answer(status="error", answer_markdown=recursion_reply())
                yield AnswerReady(answer=answer)
            except Exception as exc:
                error = f"{exc.__class__.__name__}: {exc}"
                answer = Answer(status="error", answer_markdown=run_failure_reply(error))
                yield ErrorEvent(message=error)
            failed = sum(1 for q in runner.queries if q.status != "ok")
            summary = summary.model_copy(
                update={
                    "status": answer.status,
                    "answer": answer,
                    "queries": runner.queries,
                    "charts": runner.charts,
                    "usage": deps.usage,
                    "sql_attempts": len(runner.queries),
                    "failed_sql_attempts": failed,
                    "cost_usd": round(sum(u.cost_usd for u in deps.usage), 6),
                    "latency_ms": (time.perf_counter() - started) * 1000,
                    "trace_id": trace_ids["id"],
                    "trace_url": trace_ids["url"],
                }
            )
            await asyncio.to_thread(self.store.save_run, summary)
            yield RunFinished(
                run_id=run_id,
                status=answer.status,
                cost_usd=summary.cost_usd,
                latency_ms=summary.latency_ms,
                sql_attempts=summary.sql_attempts,
                trace_url=summary.trace_url,
            )
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            self.tracer.flush()

    async def run_ask(
        self,
        *,
        question: str,
        role: Role,
        thread_id: str | None = None,
        audit: AuditLog | None = None,
    ) -> tuple[RunSummary, list[Event]]:
        """Run a question to completion (evals, scripts). Returns the stored summary."""
        events: list[Event] = []
        run_id: str | None = None
        async for event in self.ask(question=question, role=role, thread_id=thread_id, audit=audit):
            events.append(event)
            if isinstance(event, RunStarted):
                run_id = event.run_id
        assert run_id is not None
        summary = await asyncio.to_thread(self.store.get_run, run_id)
        assert summary is not None
        return summary, events

    async def report(
        self,
        *,
        brief: str,
        role: Role,
        user_name: str = "demo",
        audit: AuditLog | None = None,
    ) -> AsyncIterator[Event]:
        """Plan and write a multi-section report from a brief, streaming progress.

        Events: RunStarted(kind="report"); Status / Narration / ToolCall / SqlExecuted /
        ChartReady as sections are researched (up to three at once, so their events
        interleave); one ReportSection per finished section, in index order (0-based);
        Status "summarizing" and "assembling"; ReportReady(report_id, title, markdown);
        RunFinished. When no plan can be made there is no ReportReady: an AnswerReady with
        status "error" carries the reason, then RunFinished(status="error"). Saves a
        RunSummary with kind="report" (queries and charts of every section) and a
        ReportRecord whose markdown and html are the exportable documents. See ADR 0045-0047.
        """
        brief = brief.strip()
        if not brief:
            raise ValueError("a report needs a brief")
        s = self.settings
        run_id = new_id("run")
        thread_id = new_id("thr")
        report_id = new_id("rep")
        await asyncio.to_thread(
            self.store.create_thread,
            thread_id=thread_id,
            role=role,
            user_name=user_name,
            title=brief[:120],
        )
        queue: asyncio.Queue[Event] = asyncio.Queue()

        async def emit(event: Event) -> None:
            await queue.put(event)

        deps = ReportDeps(
            settings=s,
            llm=self.llm,
            system=self.system_blocks,
            planner_system=self._planner_system,
            layer=self.layer,
            retriever=self.retriever,
            executor=self.executor_for(role, audit),
            emit=emit,
            role=role,
            brief=brief,
            tracer=self.tracer,
            section_graph=self._section_graph,
        )
        summary = RunSummary(
            run_id=run_id,
            thread_id=thread_id,
            kind="report",
            role=role,
            question=brief,
            status="running",
            agent_model=s.agent_model,
            classifier_model=s.classifier_model,
        )
        await asyncio.to_thread(self.store.save_run, summary)
        yield RunStarted(run_id=run_id, thread_id=thread_id, kind="report", role=role.value)

        started = time.perf_counter()
        trace_ids: dict[str, str | None] = {"id": None, "url": None}

        async def drive() -> ReportResult:
            with self.tracer.run(
                run_id=run_id,
                thread_id=thread_id,
                role=role.value,
                kind="report",
                question=brief,
                user_name=user_name,
            ) as trace:
                trace_ids["id"], trace_ids["url"] = trace.trace_id, trace.trace_url
                try:
                    result = await run_report_workflow(self._report_graph, deps)
                except Exception as exc:
                    _trace_failure(trace, exc)
                    raise
                _trace_output(
                    trace,
                    status=result.status,
                    markdown=result.markdown if result.produced else (result.error or ""),
                    title=result.title if result.produced else None,
                )
                return result

        task = asyncio.create_task(drive())
        try:
            async for event in _drain(queue, task):
                yield event
            result: ReportResult | None = None
            status: AnswerStatus = "error"
            answer: Answer
            try:
                result = task.result()
            except Exception as exc:
                error = f"{exc.__class__.__name__}: {exc}"
                answer = Answer(status="error", answer_markdown=run_failure_reply(error))
                yield ErrorEvent(message=error)
            else:
                status = result.status
                if result.produced:
                    answer = Answer(
                        status=result.status,
                        answer_markdown=result.markdown,
                        query_ids=result.appendix_query_ids,
                        chart_ids=[c.chart_id for c in result.charts],
                        verification=result.verification,
                    )
                else:
                    answer = Answer(status="error", answer_markdown=result.error or "")
                    yield AnswerReady(answer=answer)
            queries = result.queries if result else []
            usage = result.usage if result else list(deps.plan_usage)
            summary = summary.model_copy(
                update={
                    "status": status,
                    "answer": answer,
                    "queries": queries,
                    "charts": result.charts if result else [],
                    "usage": usage,
                    "sql_attempts": len(queries),
                    "failed_sql_attempts": sum(1 for q in queries if q.status != "ok"),
                    "cost_usd": round(sum(u.cost_usd for u in usage), 6),
                    "latency_ms": (time.perf_counter() - started) * 1000,
                    "trace_id": trace_ids["id"],
                    "trace_url": trace_ids["url"],
                }
            )
            await asyncio.to_thread(self.store.save_run, summary)
            if result is not None and result.produced:
                record = ReportRecord(
                    report_id=report_id,
                    run_id=run_id,
                    title=result.title,
                    markdown=result.markdown,
                    html=result.html,
                    brief=brief,
                    role=role,
                )
                await asyncio.to_thread(self.store.save_report, record)
                yield ReportReady(report_id=report_id, title=result.title, markdown=result.markdown)
            yield RunFinished(
                run_id=run_id,
                status=status,
                cost_usd=summary.cost_usd,
                latency_ms=summary.latency_ms,
                sql_attempts=summary.sql_attempts,
                trace_url=summary.trace_url,
            )
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            self.tracer.flush()

    async def run_report(
        self,
        *,
        brief: str,
        role: Role,
        audit: AuditLog | None = None,
    ) -> tuple[RunSummary, list[Event], ReportRecord | None]:
        """Run a report to completion (evals, scripts)."""
        events: list[Event] = []
        run_id: str | None = None
        report_id: str | None = None
        async for event in self.report(brief=brief, role=role, audit=audit):
            events.append(event)
            if isinstance(event, RunStarted):
                run_id = event.run_id
            elif isinstance(event, ReportReady):
                report_id = event.report_id
        assert run_id is not None
        summary = await asyncio.to_thread(self.store.get_run, run_id)
        assert summary is not None
        record = await asyncio.to_thread(self.store.get_report, report_id) if report_id else None
        return summary, events, record


def _trace_output(
    trace: TraceHandle, *, status: str, markdown: str, title: str | None = None
) -> None:
    """Give the run's root observation its outcome (Langfuse shows it as the trace output)."""
    output: dict[str, Any] = {"status": status, "summary": markdown[:2000]}
    if title is not None:
        output["title"] = title
    trace.update(output=output, level="ERROR" if status == "error" else None)


def _trace_failure(trace: TraceHandle, exc: BaseException) -> None:
    trace.update(level="ERROR", status_message=f"{exc.__class__.__name__}: {exc}"[:500])
