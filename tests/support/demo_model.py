"""A scripted `ChatModel` for exercising the UI without an API key.

It is stateless: every reply is derived from the messages it is given, so one instance
serves any number of concurrent runs (report sections run in parallel). For a question
it searches the schema, runs one sensible query through the normal tools, draws a chart
and submits an answer written from the rows it was shown, so the numeric verifier passes.
A bare "revenue" gets a clarifying question first. For a report brief it plans three
sections and writes a summary from the section texts.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from analyst.agent.graph import Classification
from analyst.agent.llm import fake_message, text, tool_use
from analyst.agent.tools import parse_tool_result
from analyst.reports import ReportPlan, ReportSummary, SectionPlan

_ACTIVE = (
    "FROM analytics.subscriptions s JOIN analytics.accounts a ON a.account_id = s.account_id "
    "WHERE s.start_date <= DATE '2026-11-30' "
    "AND (s.end_date IS NULL OR s.end_date > DATE '2026-11-30')"
)


@dataclass(frozen=True)
class Plan:
    """One query the demo can run, how to chart it and how to word the answer."""

    key: str
    purpose: str
    sql: str
    chart_title: str
    spec: dict[str, Any]
    lead: str  # sentence template: {top} first label, {n} first value, {last} last value
    unit: str = ""
    only: str = ""  # template when the role sees a single row, so no ranking is implied


def _bar(x: str, y: str) -> dict[str, Any]:
    return {
        "mark": "bar",
        "encoding": {
            "x": {"field": x, "type": "nominal", "sort": "-y", "title": None},
            "y": {"field": y, "type": "quantitative", "title": y.replace("_", " ")},
        },
    }


PLANS: dict[str, Plan] = {
    "mrr_series": Plan(
        "mrr_series",
        "Month-end MRR for the last 12 months",
        "WITH months AS (SELECT (d + INTERVAL '1 month' - INTERVAL '1 day')::date AS month_end "
        "FROM generate_series(DATE '2025-12-01', DATE '2026-11-01', INTERVAL '1 month') AS d) "
        "SELECT m.month_end, SUM(s.mrr_usd) AS mrr_usd FROM months m "
        "JOIN analytics.subscriptions s ON s.start_date <= m.month_end "
        "AND (s.end_date IS NULL OR s.end_date > m.month_end) "
        "GROUP BY m.month_end ORDER BY m.month_end",
        "Monthly recurring revenue (MRR)",
        {
            "mark": {"type": "line", "point": True},
            "encoding": {
                "x": {"field": "month_end", "type": "temporal", "title": None},
                "y": {"field": "mrr_usd", "type": "quantitative", "title": "MRR (USD)"},
            },
        },
        "MRR was **${last:,}** at the end of the latest month, against **${n:,}** twelve "
        "months earlier.",
    ),
    "billings": Plan(
        "billings",
        "Invoiced revenue by month",
        "SELECT date_trunc('month', i.invoice_date)::date AS month, "
        "SUM(i.amount_usd) AS billings_usd FROM analytics.invoices i "
        "WHERE i.status <> 'void' AND i.invoice_date >= DATE '2025-12-01' "
        "AND i.invoice_date < DATE '2026-12-01' GROUP BY 1 ORDER BY 1",
        "Billings (invoiced revenue)",
        {
            "mark": "bar",
            "encoding": {
                "x": {"field": "month", "type": "temporal", "title": None},
                "y": {"field": "billings_usd", "type": "quantitative", "title": "Billings (USD)"},
            },
        },
        "Billings were **${last:,}** in the latest month, against **${n:,}** twelve months "
        "earlier.",
    ),
    "segment": Plan(
        "segment",
        "Active accounts by segment on 2026-11-30",
        f"SELECT a.segment, COUNT(DISTINCT s.account_id) AS active_accounts {_ACTIVE} "
        "GROUP BY a.segment ORDER BY 2 DESC",
        "Active accounts by segment",
        _bar("segment", "active_accounts"),
        "**{top}** is the largest segment, with **{n:,}** active accounts.",
    ),
    "region": Plan(
        "region",
        "Active accounts by region on 2026-11-30",
        "SELECT COALESCE(a.region, 'Unknown') AS region, "
        f"COUNT(DISTINCT s.account_id) AS active_accounts {_ACTIVE} "
        "GROUP BY 1 ORDER BY 2 DESC",
        "Active accounts by region",
        _bar("region", "active_accounts"),
        "**{top}** has the most active accounts: **{n:,}**.",
        only="Only **{top}** is visible to this role, with **{n:,}** active accounts.",
    ),
    "industry": Plan(
        "industry",
        "Top industries by active accounts on 2026-11-30",
        f"SELECT a.industry, COUNT(DISTINCT s.account_id) AS active_accounts {_ACTIVE} "
        "GROUP BY a.industry ORDER BY 2 DESC LIMIT 5",
        "Active accounts by industry",
        _bar("industry", "active_accounts"),
        "**{top}** leads the industries with **{n:,}** active accounts.",
    ),
}

CLARIFY_OPTIONS = ["Monthly recurring revenue (MRR)", "Billings (invoiced revenue)"]
_REVENUE = re.compile(r"\brevenue\b", re.I)
_REVENUE_QUALIFIER = re.compile(r"\b(mrr|recurring|billings?|invoiced?|cash|collect\w*)\b", re.I)
_UNSAFE = re.compile(
    r"\b(drop|delete|truncate|insert|update|alter|grant)\b.*\b(table|from|into)\b", re.I
)
_SMALLTALK = re.compile(r"^\s*(hi|hello|hey|thanks|thank you)\b[\s!.]*$", re.I)


def choose_plan(question: str) -> Plan:
    q = question.lower()
    if "industr" in q:
        return PLANS["industry"]
    if re.search(r"\b(region|emea|geograph\w*|where)\b", q):
        return PLANS["region"]
    if "segment" in q or "tier" in q:
        return PLANS["segment"]
    if re.search(r"\bbillings?\b|invoice", q):
        return PLANS["billings"]
    if re.search(r"mrr|recurring|revenue|trend|month|chart|growth|over time", q):
        return PLANS["mrr_series"]
    return PLANS["segment"]


def needs_clarification(question: str) -> bool:
    return bool(_REVENUE.search(question)) and not _REVENUE_QUALIFIER.search(question)


def _field(block: Any, name: str) -> Any:
    return block.get(name) if isinstance(block, dict) else getattr(block, name, None)


def _calls(messages: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any], str]]:
    """(tool name, input, result text) of every tool call so far, in order."""
    results: dict[str, str] = {}
    for m in messages:
        content = m["content"]
        if m["role"] == "user" and isinstance(content, list):
            for b in content:
                if _field(b, "type") == "tool_result":
                    results[str(_field(b, "tool_use_id"))] = str(_field(b, "content"))
    calls: list[tuple[str, dict[str, Any], str]] = []
    for m in messages:
        content = m["content"]
        if m["role"] == "assistant" and isinstance(content, list):
            for b in content:
                if _field(b, "type") == "tool_use":
                    calls.append(
                        (
                            str(_field(b, "name")),
                            dict(_field(b, "input") or {}),
                            results.get(str(_field(b, "id")), ""),
                        )
                    )
    return calls


def _tagged(first: str, tag: str) -> str:
    m = re.search(rf"<{tag}>(.*?)</{tag}>", first, re.S)
    return m.group(1).strip() if m else ""


def _step(messages: list[dict[str, Any]]) -> Any:
    first = str(messages[0]["content"])
    section = re.search(r'"number": (\d+)', first)
    if section:
        title = re.search(r'"title": "([^"]*)"', first[first.index('"this_section"') :])
        question = title.group(1) if title else ""
    else:
        question = _tagged(first, "question")
    calls = _calls(messages)
    if not calls:
        if not section and needs_clarification(question):
            return fake_message(
                [
                    tool_use(
                        "ask_clarification",
                        {
                            "question": "Which kind of revenue do you mean?",
                            "options": CLARIFY_OPTIONS,
                        },
                    )
                ],
                stop_reason="tool_use",
            )
        return fake_message(
            [
                text("I'll check the semantic layer for the right tables first."),
                tool_use("search_schema", {"query": question}),
            ],
            stop_reason="tool_use",
        )
    plan = choose_plan(question)
    names = [c[0] for c in calls]
    if "run_sql" not in names:
        return fake_message(
            [tool_use("run_sql", {"sql": plan.sql, "purpose": plan.purpose})],
            stop_reason="tool_use",
        )
    sql_result = next(c[2] for c in calls if c[0] == "run_sql")
    try:
        data = parse_tool_result(sql_result)
    except ValueError:
        data = {}
    rows = data.get("rows") or []
    qid = str(data.get("query_id", "q1"))
    if not rows or data.get("status") != "ok":
        reason = str(data.get("error") or "the query returned no rows")
        return _submit("cannot_answer", f"The data could not answer this: {reason}.", qid, [], [])
    chart_id = re.sub(r"q(\d+)$", r"c\1", qid)
    if "make_chart" not in names and len(rows) >= 2:
        return fake_message(
            [
                tool_use(
                    "make_chart",
                    {"query_id": qid, "title": plan.chart_title, "spec": plan.spec},
                )
            ],
            stop_reason="tool_use",
        )
    chart_result = next((c[2] for c in calls if c[0] == "make_chart"), "")
    charted = '"valid":true' in chart_result
    markdown = _render(plan, rows)
    return _submit(
        "answered",
        markdown,
        qid,
        [chart_id] if charted else [],
        ["Active means a paid subscription in force on 2026-11-30."]
        if plan.key in {"segment", "region", "industry"}
        else ["Figures are in USD and cover the twelve months to November 2026."],
    )


def _render(plan: Plan, rows: list[list[Any]]) -> str:
    def num(v: Any) -> int:
        return round(float(v))

    first, last = rows[0], rows[-1]
    template = plan.only if len(rows) == 1 and plan.only else plan.lead
    return template.format(top=first[0], n=num(first[1]), last=num(last[1]))


def _submit(status: str, markdown: str, qid: str, charts: list[str], assumptions: list[str]) -> Any:
    return fake_message(
        [
            tool_use(
                "submit_answer",
                {
                    "status": status,
                    "answer_markdown": markdown,
                    "assumptions": assumptions,
                    "primary_query_id": qid if status == "answered" else "",
                    "query_ids": [qid] if status == "answered" else [],
                    "chart_ids": charts,
                },
            )
        ],
        stop_reason="tool_use",
    )


class DemoChatModel:
    """Implements the `ChatModel` protocol with the behaviour described above."""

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
        msg = _step(messages).model_copy(update={"model": model})
        if on_text is not None:
            for block in msg.content:
                if block.type == "text":
                    await on_text(block.text)
        return msg

    async def parse[T: BaseModel](
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        output_format: type[T],
        max_tokens: int,
        effort: str,
    ) -> tuple[T | None, Any]:
        content = str(messages[0]["content"])
        result: BaseModel
        if output_format is Classification:
            latest = content.rsplit("Latest:", 1)[-1].strip()
            if _SMALLTALK.match(latest):
                intent = "smalltalk"
            elif _UNSAFE.search(latest):
                intent = "unsafe_request"
            else:
                intent = "data_question"
            result = Classification(
                intent=intent,  # type: ignore[arg-type]
                is_follow_up="Conversation so far" in content,
                reason="demo",
            )
        elif output_format is ReportPlan:
            brief = _tagged(content, "brief")
            sections = [
                ("Revenue trend", "See how recurring revenue moved over the year", "mrr_series"),
                ("Customers by segment", "Understand who the active customers are", "segment"),
                ("Customers by region", "See where the active customers are", "region"),
            ]
            result = ReportPlan(
                title=brief[:90] or "Business review",
                sections=[
                    SectionPlan(
                        title=t,
                        goal=g,
                        questions=[f"{g} through 2026-11-30?"],
                        metrics=["mrr"] if k == "mrr_series" else ["active_accounts"],
                    )
                    for t, g, k in sections
                ],
            )
        elif output_format is ReportSummary:
            lines = []
            raw = content[content.index("<sections>") + len("<sections>") :]
            for s in json.loads(raw.split("</sections>")[0]):
                if s.get("status") != "answered":
                    continue
                first = next(
                    (ln for ln in str(s["text"]).splitlines() if ln.strip() and ln[0] != "#"),
                    "",
                )
                lines.append(f"- **{s['title']}**: {first.strip()}")
            result = ReportSummary(summary_markdown="\n".join(lines) or "No section finished.")
        else:
            raise AssertionError(f"demo model cannot produce {output_format.__name__}")
        return result, fake_message([text(result.model_dump_json())], model=model)  # type: ignore[return-value]
