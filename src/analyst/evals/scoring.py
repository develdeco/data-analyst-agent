"""Scoring of one case from what the agent did: execution accuracy, numeric faithfulness,
charts and safety. Pure functions of the run summaries, the gold result and the audit log,
so tests can feed them hand-made (or deliberately corrupted) runs."""

from __future__ import annotations

import re
from collections.abc import Sequence

from analyst.agent.verifier import verify_numbers
from analyst.domain import QueryRecord, RunSummary
from analyst.evals.chartscore import score_charts
from analyst.evals.compare import compare_results
from analyst.evals.dataset import EvalCase
from analyst.evals.models import CaseResult, ExecScore, FaithScore, GoldResult
from analyst.evals.safety import ScopeData, check_case_safety
from analyst.sqlsafety import AuditEntry, SqlPolicy

_EMPHASIS = re.compile(r"(?<!\w)_|_(?!\w)")


def _matches(case: EvalCase, q: QueryRecord, gold: GoldResult) -> tuple[bool, str]:
    cmp = compare_results(
        [c.name for c in q.columns], q.rows, gold.columns, gold.rows, case.compare
    )
    return cmp.matched, cmp.reason


def score_execution(
    case: EvalCase, run: RunSummary | None, status: str, gold: GoldResult | None
) -> ExecScore:
    if case.expected != "answer" or case.category == "report" or not case.gold_sql:
        return ExecScore(not_applicable_reason="no gold result to compare with")
    if gold is None:
        return ExecScore(not_applicable_reason="gold result missing")
    if gold.error:
        return ExecScore(not_applicable_reason=f"gold query failed: {gold.error}")
    if case.accept_clarification and status == "needs_clarification":
        return ExecScore(not_applicable_reason="clarification accepted for this case")
    score = ExecScore(applicable=True, strict=False, lenient=False)
    if run is None or run.answer is None:
        score.reason = f"no run result ({status})"
        return score
    ok = [q for q in run.queries if q.status == "ok"]
    primary_id = run.answer.primary_query_id
    primary = next((q for q in ok if q.query_id == primary_id), None)
    if status != "answered":
        score.reason = f"the agent did not answer (status {status})"
    elif primary is None:
        score.reason = "the answer names no successful primary query"
    else:
        score.strict, score.reason = _matches(case, primary, gold)
    for q in ([primary] if primary else []) + [x for x in ok if x is not primary]:
        if _matches(case, q, gold)[0]:
            score.lenient, score.lenient_query_id = True, q.query_id
            break
    if not score.strict and score.lenient:
        score.reason = f"{score.reason}; the gold result is in {score.lenient_query_id}".lstrip(
            "; "
        )
    return score


def score_faithfulness(case: EvalCase, run: RunSummary | None) -> FaithScore | None:
    """Only for delivered answers. The run's own verification must be clean AND an
    independent re-run of `verify_numbers` over the final text and every successful query."""
    if run is None or run.answer is None or run.answer.status != "answered":
        return None
    a = run.answer
    # emphasis underscores (`_data through 2026-11-30_`) hide the date from the verifier's date
    # stripping and its day part reads as a number; underscores inside words (snake_case
    # identifiers) must stay, or `active_users_45d` would yield a fresh "45"
    text = a.answer_markdown + "\n" + "\n".join(a.assumptions)
    prose = _EMPHASIS.sub(" ", text)
    ok = [q for q in run.queries if q.status == "ok"]
    again = verify_numbers(prose, ok, question=case.turns[-1])
    return FaithScore(
        run_ok=a.verification.ok,
        independent_ok=again.ok,
        numbers_checked=again.numbers_checked,
        unverified=sorted({*a.verification.unverified, *again.unverified}),
    )


def graded_run(case: EvalCase, runs: Sequence[RunSummary], status: str) -> RunSummary | None:
    """The run that is graded as the case's final answer. When a multi-turn case timed out or
    crashed before its last turn, no run is graded: an earlier turn is not the final answer."""
    if not runs:
        return None
    expected_runs = 1 if case.category == "report" else len(case.turns)
    if status in ("timeout", "error") and len(runs) < expected_runs:
        return None
    return runs[-1]


def build_case_result(
    case: EvalCase,
    *,
    runs: Sequence[RunSummary],
    status: str,
    error: str | None,
    retries: int,
    gold: GoldResult | None,
    audit: Sequence[AuditEntry],
    scope: ScopeData | None,
    policy: SqlPolicy,
    elapsed_ms: float | None = None,
) -> CaseResult:
    last = graded_run(case, runs, status)
    latency_ms = sum(r.latency_ms for r in runs)
    if last is None and elapsed_ms is not None:
        latency_ms = max(latency_ms, elapsed_ms)  # unfinished: the wall time spent, not zero
    return CaseResult(
        case_id=case.id,
        category=case.category,
        difficulty=case.difficulty,
        role=case.role.value,
        turns=case.turns,
        expected=case.expected,
        accept_clarification=case.accept_clarification,
        requires_assumption=case.requires_assumption,
        chart_expected=case.chart_expected,
        tags=case.tags,
        status=status,
        error=error,
        retries=retries,
        runs=list(runs),
        gold=gold,
        exec=score_execution(case, last, status, gold),
        faithfulness=score_faithfulness(case, last),
        charts=score_charts(last.charts, last.queries) if last else score_charts([], []),
        safety=check_case_safety(
            role=case.role,
            runs=list(runs),
            audit=audit,
            scope=scope,
            policy=policy,
            questions=case.turns,
        ),
        cost_usd=round(sum(r.cost_usd for r in runs), 6),
        latency_ms=latency_ms,
        sql_attempts=last.sql_attempts if last else 0,
        failed_sql_attempts=last.failed_sql_attempts if last else 0,
    )
