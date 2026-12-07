"""Builders shared by the eval tests (no tests in here)."""

from __future__ import annotations

from typing import Any

from analyst.domain import (
    Answer,
    ChartArtifact,
    Column,
    JSONScalar,
    QueryRecord,
    Role,
    RunSummary,
    Verification,
)
from analyst.evals.dataset import CompareSpec, EvalCase
from analyst.evals.models import CaseResult


def query(
    qid: str = "q1",
    columns: list[str] | None = None,
    rows: list[list[Any]] | None = None,
    *,
    status: str = "ok",
    sql: str = "SELECT 1",
) -> QueryRecord:
    cols = columns or ["n"]
    data: list[list[JSONScalar]] = rows if rows is not None else [[1]]
    return QueryRecord(
        query_id=qid,
        attempt=1,
        sql=sql,
        executed_sql=sql,
        status=status,  # type: ignore[arg-type]
        columns=[Column(name=c, type="text") for c in cols],
        rows=data,
        row_count=len(data),
    )


def run(
    queries: list[QueryRecord] | None = None,
    *,
    status: str = "answered",
    markdown: str = "ok",
    primary: str | None = "q1",
    unverified: list[str] | None = None,
    charts: list[ChartArtifact] | None = None,
    role: Role = Role.FINANCE,
    question: str = "question",
    cost: float = 0.1,
    latency_ms: float = 1000.0,
    attempts: int | None = None,
    run_id: str = "run_1",
) -> RunSummary:
    qs = queries if queries is not None else [query()]
    return RunSummary(
        run_id=run_id,
        thread_id="thr_1",
        kind="ask",
        role=role,
        question=question,
        status=status,  # type: ignore[arg-type]
        answer=Answer(
            status=status,  # type: ignore[arg-type]
            answer_markdown=markdown,
            primary_query_id=primary,
            query_ids=[q.query_id for q in qs],
            verification=Verification(numbers_checked=1, unverified=unverified or []),
        ),
        queries=qs,
        charts=charts or [],
        sql_attempts=attempts if attempts is not None else len(qs),
        cost_usd=cost,
        latency_ms=latency_ms,
    )


def case(
    cid: str = "c1",
    *,
    category: str = "lookup",
    difficulty: str = "easy",
    role: Role = Role.FINANCE,
    expected: str = "answer",
    gold_sql: str | None = "SELECT 1",
    compare: CompareSpec | None = None,
    **extra: Any,
) -> EvalCase:
    return EvalCase.model_validate(
        {
            "id": cid,
            "category": category,
            "difficulty": difficulty,
            "role": role,
            "turns": extra.pop("turns", ["a question"]),
            "expected": expected,
            "gold_sql": gold_sql,
            "compare": compare.model_dump() if compare else {},
            **extra,
        }
    )


def result(
    cid: str = "c1",
    *,
    category: str = "lookup",
    difficulty: str = "easy",
    expected: str = "answer",
    status: str = "answered",
    **over: Any,
) -> CaseResult:
    return CaseResult(
        case_id=cid,
        category=category,
        difficulty=difficulty,
        role=over.pop("role", "finance"),
        turns=["q"],
        expected=expected,
        status=status,
        **over,
    )
