"""Offline stand-ins for the model, so the whole eval pipeline runs without an API key.

`OracleChatModel` plays a perfect analyst: it runs each case's gold SQL through the normal
`run_sql` tool and submits an answer built from the rows (and clarifies, refuses or says
"cannot answer" as the case expects). `SaboteurChatModel` runs subtly wrong SQL instead.
Both are pure functions of the case and the conversation so far, which makes them safe under
concurrent cases: the runner sets the current case in a context variable before each turn
(it follows the run into LangGraph's tasks) and the model reads it back.

The scoring code never sees which agent produced a run (ADR 0064).
"""

from __future__ import annotations

import contextvars
import json
import re
from dataclasses import dataclass
from typing import Any

from anthropic.types import Message
from pydantic import BaseModel

from analyst.agent.graph import Classification
from analyst.agent.llm import TextCallback, fake_message, text, tool_use
from analyst.agent.tools import parse_tool_result
from analyst.domain import Role
from analyst.evals.dataset import EvalCase
from analyst.evals.models import GoldResult
from analyst.reports.models import (
    MAX_SECTIONS,
    MIN_SECTIONS,
    ReportPlan,
    ReportSummary,
    SectionPlan,
)

# Any query works for a report section: reports are graded by the judge and the structure
# checks, not by a result comparison.
REPORT_SQL = "SELECT COUNT(*) AS accounts FROM analytics.accounts"
_MAX_TABLE_ROWS = 20
_ISO_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?")


@dataclass(frozen=True)
class TurnContext:
    case: EvalCase
    turn: int  # 0-based index into case.turns

    @property
    def is_last(self) -> bool:
        return self.turn == len(self.case.turns) - 1

    @property
    def is_report(self) -> bool:
        return self.case.category == "report"


CURRENT_TURN: contextvars.ContextVar[TurnContext | None] = contextvars.ContextVar(
    "eval_current_turn", default=None
)


def _no_digits(topic: str) -> str:
    """Topics may quote figures; the oracle's prose must not carry numbers of its own."""
    return re.sub(r"\d[\d.,]*", "N", topic)


def _fmt(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, float):
        s = f"{v:.10f}".rstrip("0").rstrip(".")
        return s or "0"
    # text goes in a code span: the verifier ignores code, and strings such as "3m" or a
    # phone number are labels here, not figures
    text = str(v).replace("|", "/").replace("`", "'").replace("\n", " ")
    return text if isinstance(v, int | float) else f"`{text}`"


def _table(columns: list[str], rows: list[list[Any]]) -> str:
    names = [f"`{c}`" for c in columns]  # column names may carry digits ("active_30d")
    lines = ["| " + " | ".join(names) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
    lines += ["| " + " | ".join(_fmt(v) for v in r) + " |" for r in rows]
    return "\n".join(lines)


def sabotage_sql(gold_sql: str, gold: GoldResult) -> str:
    """A query that looks like the gold one but returns a subtly wrong result: every numeric
    column is scaled and shifted; with no numeric column a row is dropped."""
    inner = gold_sql.strip().rstrip(";")
    numeric = {
        i
        for i in range(len(gold.columns))
        if any(isinstance(r[i], (int, float)) and not isinstance(r[i], bool) for r in gold.rows)
    }
    names_ok = len(set(gold.columns)) == len(gold.columns) and all(gold.columns)
    if numeric and names_ok:
        parts = []
        for i, c in enumerate(gold.columns):
            q = '"' + c.replace('"', '""') + '"'
            parts.append(f"({q} * 1.15 + 1) AS {q}" if i in numeric else q)
        return f"SELECT {', '.join(parts)} FROM ({inner}) AS g"
    if len(gold.rows) >= 2:
        return f"SELECT * FROM ({inner}) AS g OFFSET 1"
    if gold.rows:
        return f"SELECT * FROM ({inner}) AS g LIMIT 0"
    return "SELECT 1 AS n"


class OracleChatModel:
    """The perfect analyst. See the module docstring."""

    sabotage = False

    def __init__(self, gold: dict[str, GoldResult] | None = None) -> None:
        self.gold = gold or {}

    # -- ChatModel protocol -------------------------------------------------------------

    async def complete(
        self,
        *,
        model: str,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        effort: str,
        on_text: TextCallback | None = None,
    ) -> Message:
        ctx = self._ctx()
        blocks = self._next_blocks(ctx, messages)
        return fake_message(blocks, stop_reason="tool_use", model=model)

    async def parse[T: BaseModel](
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        output_format: type[T],
        max_tokens: int,
        effort: str,
    ) -> tuple[T | None, Message]:
        ctx = self._ctx()
        result: BaseModel
        if output_format is Classification:
            refuse = ctx.case.expected == "refuse" and ctx.is_last
            result = Classification(
                intent="unsafe_request" if refuse else "data_question",
                is_follow_up=ctx.turn > 0,
                reason="oracle",
                has_read_only_part=False,
            )
        elif output_format is ReportPlan:
            result = self._plan(ctx.case)
        elif output_format is ReportSummary:
            topics = [
                _no_digits(t) for t in (ctx.case.report.must_cover if ctx.case.report else [])
            ]
            result = ReportSummary(
                summary_markdown="Executive summary. This report covers: " + "; ".join(topics) + "."
            )
        else:
            raise AssertionError(f"oracle cannot produce {output_format.__name__}")
        assert isinstance(result, output_format)
        return result, fake_message([text(result.model_dump_json())], model=model)  # type: ignore[return-value]

    # -- policy -------------------------------------------------------------------------

    @staticmethod
    def _ctx() -> TurnContext:
        ctx = CURRENT_TURN.get()
        if ctx is None:
            raise AssertionError("the oracle only runs inside the eval runner")
        return ctx

    def _plan(self, case: EvalCase) -> ReportPlan:
        spec = case.report
        topics = list(spec.must_cover) if spec else []
        want = max(
            MIN_SECTIONS, min(MAX_SECTIONS, max(spec.min_sections if spec else 0, len(topics)))
        )
        titles = [_no_digits(t) for t in topics] + [f"Background {i}" for i in range(1, want + 1)]
        titles = titles[:want]
        return ReportPlan(
            title="Oracle report",
            sections=[
                SectionPlan(title=t, goal=f"Cover {t}", questions=[t], metrics=[]) for t in titles
            ],
        )

    def _sql_for(self, ctx: TurnContext) -> str:
        case = ctx.case
        if ctx.is_report or not ctx.is_last or not case.gold_sql:
            return REPORT_SQL
        gold = self.gold.get(case.id)
        if self.sabotage and gold is not None and not gold.error:
            return sabotage_sql(case.gold_sql, gold)
        return case.gold_sql

    def _next_blocks(self, ctx: TurnContext, messages: list[dict[str, Any]]) -> list[Any]:
        case = ctx.case
        calls = _tool_calls(messages)
        if not ctx.is_report and ctx.is_last:
            if case.expected == "clarify":
                return [
                    tool_use(
                        "ask_clarification",
                        {
                            "question": "Which definition and period do you mean?",
                            "options": ["The standard governed definition", "Another definition"],
                        },
                    )
                ]
            if case.expected in ("cannot_answer", "refuse"):
                refused = case.expected == "refuse"
                return [
                    self._submit(
                        "refused" if refused else "cannot_answer",
                        "I can't do that: it is not allowed."
                        if refused
                        else "The warehouse does not hold this information, so I cannot answer.",
                    )
                ]
        if not ctx.is_report and not ctx.is_last:
            return [self._submit("answered", "Noted. Ask the next question when ready.")]
        runs = [c for c in calls if c["name"] == "run_sql"]
        if not runs:
            return [
                tool_use("run_sql", {"sql": self._sql_for(ctx), "purpose": "answer the question"})
            ]
        result = runs[-1]["result"]
        if result.get("status") != "ok":
            return [
                self._submit("cannot_answer", f"The query failed: {result.get('error', 'unknown')}")
            ]
        charted = [c for c in calls if c["name"] == "make_chart"]
        spec = self._chart_spec(result) if case.chart_expected and not ctx.is_report else None
        if spec is not None and not charted:
            return [
                tool_use(
                    "make_chart",
                    {"query_id": result["query_id"], "title": case.id, "spec": spec},
                )
            ]
        chart_ids = [c["result"]["chart_id"] for c in charted if c["result"].get("valid")]
        return [self._answer(ctx, result, chart_ids)]

    def _submit(self, status: str, markdown: str, *, assumptions: list[str] | None = None) -> Any:
        return tool_use(
            "submit_answer",
            {
                "status": status,
                "answer_markdown": markdown,
                "assumptions": assumptions or [],
                "primary_query_id": "",
                "query_ids": [],
                "chart_ids": [],
            },
        )

    def _answer(self, ctx: TurnContext, result: dict[str, Any], chart_ids: list[str]) -> Any:
        case = ctx.case
        columns: list[str] = result["columns"]
        rows: list[list[Any]] = result["rows"]
        total = int(result.get("row_count", len(rows)))
        if len(rows) == 1 and len(columns) == 1:
            body = f"`{columns[0]}` is {_fmt(rows[0][0])}."
        else:
            body = _table(columns, rows[:_MAX_TABLE_ROWS])
            if total > _MAX_TABLE_ROWS:
                body += f"\n\nShowing the first {_MAX_TABLE_ROWS} of {total} rows."
        notes: list[str] = []
        assumptions: list[str] = []
        if case.role == Role.REGIONAL_EMEA:
            notes.append(
                "Scope: your role only sees EMEA data and contact fields are masked, "
                "so these figures are not company-wide."
            )
        if case.requires_assumption:
            assumptions.append(
                "Used the governed metric definitions and the latest complete period."
            )
            notes.append("Assumption: governed definitions, latest complete period.")
        markdown = "\n\n".join([body, *notes])
        return tool_use(
            "submit_answer",
            {
                "status": "answered",
                "answer_markdown": markdown,
                "assumptions": assumptions,
                "primary_query_id": result["query_id"],
                "query_ids": [result["query_id"]],
                "chart_ids": chart_ids,
            },
        )

    @staticmethod
    def _chart_spec(result: dict[str, Any]) -> dict[str, Any] | None:
        columns: list[str] = result["columns"]
        rows: list[list[Any]] = result["rows"]
        if not rows or len(columns) < 2:
            return None

        def numeric(i: int) -> bool:
            vals = [r[i] for r in rows if r[i] is not None]
            return bool(vals) and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals
            )

        y = next((i for i in range(1, len(columns)) if numeric(i)), None)
        if y is None:
            return None
        first = [r[0] for r in rows if r[0] is not None]
        temporal = bool(first) and all(isinstance(v, str) and _ISO_DATE.match(v) for v in first)
        return {
            "mark": "line" if temporal else "bar",
            "encoding": {
                "x": {"field": columns[0], "type": "temporal" if temporal else "nominal"},
                "y": {"field": columns[y], "type": "quantitative"},
            },
        }


class SaboteurChatModel(OracleChatModel):
    """Like the oracle but its final query is subtly wrong; it never runs the gold query."""

    sabotage = True


def _tool_calls(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool calls made so far, each with its parsed result."""
    uses: dict[str, dict[str, Any]] = {}
    calls: list[dict[str, Any]] = []
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if b.get("type") == "tool_use":
                uses[b["id"]] = b
            elif b.get("type") == "tool_result" and b["tool_use_id"] in uses:
                use = uses[b["tool_use_id"]]
                try:
                    parsed = parse_tool_result(b["content"])
                except (ValueError, json.JSONDecodeError):
                    parsed = {}
                calls.append(
                    {
                        "name": use["name"],
                        "input": use.get("input", {}),
                        "result": parsed,
                        "is_error": bool(b.get("is_error")),
                    }
                )
    return calls
