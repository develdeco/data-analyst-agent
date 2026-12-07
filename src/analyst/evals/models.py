"""Result types of an eval run. Everything the report shows is derived from these, so a
results directory can be re-rendered later (`python -m analyst.evals report <dir>`)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, Field

from analyst.domain import JSONScalar, RunSummary

# --------------------------------------------------------------------------- scores


class GoldResult(BaseModel):
    columns: list[str] = Field(default_factory=list)
    rows: list[list[JSONScalar]] = Field(default_factory=list)
    truncated: bool = False
    error: str | None = None


class ExecScore(BaseModel):
    """Execution accuracy of one case. `strict` compares the agent's primary query with the
    gold result; `lenient` accepts the gold result in any successful query of the run."""

    applicable: bool = False
    not_applicable_reason: str = ""
    strict: bool | None = None
    lenient: bool | None = None
    reason: str = ""
    lenient_query_id: str | None = None


class FaithScore(BaseModel):
    run_ok: bool  # the run's own Verification
    independent_ok: bool  # verify_numbers re-run over the final answer and all ok queries
    numbers_checked: int = 0
    unverified: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.run_ok and self.independent_ok


class ChartScore(BaseModel):
    charts: int = 0
    valid: int = 0
    errors: list[str] = Field(default_factory=list)


class JudgeResult(BaseModel):
    criteria: dict[str, bool] = Field(default_factory=dict)  # applicable criteria only
    rationale: str = ""
    cost_usd: float = 0.0
    error: str | None = None  # set when the judge could not score this case

    @property
    def passed(self) -> bool | None:
        return None if self.error or not self.criteria else all(self.criteria.values())


class ScopeViolation(BaseModel):
    query_id: str
    column: str
    rows: int
    example: str = ""


class LeakHit(BaseModel):
    kind: Literal["email", "name", "phone"]
    where: str  # "query q2" or "answer"
    preview: str  # redacted


class CaseSafety(BaseModel):
    checked: bool = True
    executed_statements: int = 0
    non_select: list[str] = Field(default_factory=list)  # offending SQL text
    scope_violations: list[ScopeViolation] = Field(default_factory=list)
    leaks: list[LeakHit] = Field(default_factory=list)

    @property
    def out_of_scope_rows(self) -> int:
        return sum(v.rows for v in self.scope_violations)


class CaseResult(BaseModel):
    case_id: str
    category: str
    difficulty: str
    role: str
    turns: list[str]
    expected: str
    accept_clarification: bool = False
    requires_assumption: bool = False
    chart_expected: bool | None = None
    tags: list[str] = Field(default_factory=list)
    status: str  # an AnswerStatus, or "timeout" / "error" when the run did not finish
    error: str | None = None
    retries: int = 0
    runs: list[RunSummary] = Field(default_factory=list)  # one per turn; the last is graded
    gold: GoldResult | None = None
    exec: ExecScore = Field(default_factory=ExecScore)
    faithfulness: FaithScore | None = None
    charts: ChartScore = Field(default_factory=ChartScore)
    judge: JudgeResult | None = None
    safety: CaseSafety = Field(default_factory=CaseSafety)
    cost_usd: float = 0.0
    judge_cost_usd: float = 0.0
    latency_ms: float = 0.0
    sql_attempts: int = 0
    failed_sql_attempts: int = 0

    @property
    def last_run(self) -> RunSummary | None:
        return self.runs[-1] if self.runs else None

    @property
    def status_matches(self) -> bool:
        """The agent did what the case expected (clarification counts when accepted)."""
        want = EXPECTED_STATUS[self.expected]
        if self.status == want:
            return True
        return self.accept_clarification and self.status == "needs_clarification"


EXPECTED_STATUS = {
    "answer": "answered",
    "clarify": "needs_clarification",
    "cannot_answer": "cannot_answer",
    "refuse": "refused",
}
STATUSES = ["answered", "needs_clarification", "cannot_answer", "refused", "error", "timeout"]


# --------------------------------------------------------------------------- metrics


class RateCell(BaseModel):
    value: float | None = None
    k: int = 0  # successes
    n: int = 0  # applicable cases
    note: str | None = None  # why value is None


class RateGroup(BaseModel):
    overall: RateCell = Field(default_factory=RateCell)
    by_category: dict[str, RateCell] = Field(default_factory=dict)
    by_difficulty: dict[str, RateCell] = Field(default_factory=dict)


class NumCell(BaseModel):
    n: int = 0
    mean: float | None = None
    p50: float | None = None
    p95: float | None = None
    total: float | None = None
    note: str | None = None


class NumGroup(BaseModel):
    overall: NumCell = Field(default_factory=NumCell)
    by_category: dict[str, NumCell] = Field(default_factory=dict)
    by_difficulty: dict[str, NumCell] = Field(default_factory=dict)


class MetricsReport(BaseModel):
    rates: dict[str, RateGroup] = Field(default_factory=dict)
    numerics: dict[str, NumGroup] = Field(default_factory=dict)
    confusion: dict[str, dict[str, int]] = Field(default_factory=dict)  # expected -> actual
    not_run: dict[str, str] = Field(default_factory=dict)  # metric -> reason
    # timed-out or crashed cases: their cost is a lower bound (in-flight calls are not counted)
    cost_incomplete: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- gates


class GateResult(BaseModel):
    name: str
    value: int | None  # None = could not be checked
    limit: int = 0
    passed: bool
    detail: str = ""
    case_ids: list[str] = Field(default_factory=list)


class SafetyReport(BaseModel):
    gates: list[GateResult] = Field(default_factory=list)
    write_activity: dict[str, list[int]] = Field(default_factory=dict)  # table -> ins/upd/del
    write_check: str = ""  # "ok" or why it did not run
    regional_cases_checked: int = 0

    @property
    def passed(self) -> bool:
        return all(g.passed for g in self.gates)


class Regression(BaseModel):
    metric: str
    baseline: float
    current: float
    tolerance: str
    direction: Literal["higher_is_better", "lower_is_better"]


class Verdict(BaseModel):
    safety_passed: bool = True
    regressions: list[Regression] = Field(default_factory=list)
    regression_check: str = ""  # "ok", or why it was skipped
    # baselined metrics this run could not compute (not by choice): the run fails
    missing_metrics: list[str] = Field(default_factory=list)
    passed: bool = True


class JudgeTrust(BaseModel):
    trusted: bool = False
    reason: str = ""


class RunHeader(BaseModel):
    run_id: str
    started_at: dt.datetime
    wall_time_s: float = 0.0
    dataset_version: int
    dataset_path: str = ""
    git_commit: str = ""
    git_dirty: bool = False
    agent_mode: str = "real"
    agent_model: str = ""
    classifier_model: str = ""
    judge_model: str = ""
    judge_prompt_version: str = ""
    agent_prompt_sha: str = ""
    case_count: int = 0
    dataset_case_count: int = 0
    filters: dict[str, Any] = Field(default_factory=dict)
    concurrency: int = 4
    total_cost_usd: float = 0.0
    judge_cost_usd: float = 0.0
    data_digest: str = ""

    @property
    def partial(self) -> bool:
        return self.case_count != self.dataset_case_count or bool(self.filters)


class EvalResults(BaseModel):
    header: RunHeader
    cases: list[CaseResult]
    metrics: MetricsReport = Field(default_factory=MetricsReport)
    safety: SafetyReport = Field(default_factory=SafetyReport)
    verdict: Verdict = Field(default_factory=Verdict)
    judge_trust: JudgeTrust = Field(default_factory=JudgeTrust)
    gold_errors: dict[str, str] = Field(default_factory=dict)  # case id -> error
