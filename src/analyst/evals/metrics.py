"""Aggregation: per-case results to metrics, overall and by category and difficulty.

Every metric is either a rate (successes over the cases it applies to) or a numeric summary.
A metric that could not run is `value=None` with a note, never a zero (ADR 0065).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from analyst.evals.judge import ALL_CRITERIA
from analyst.evals.models import (
    STATUSES,
    CaseResult,
    MetricsReport,
    NumCell,
    NumGroup,
    RateCell,
    RateGroup,
)

Getter = Callable[[CaseResult], bool | None]  # None = the metric does not apply to the case


def _exec_strict(c: CaseResult) -> bool | None:
    return c.exec.strict if c.exec.applicable else None


def _exec_lenient(c: CaseResult) -> bool | None:
    return c.exec.lenient if c.exec.applicable else None


def _faithful(c: CaseResult) -> bool | None:
    return c.faithfulness.ok if c.faithfulness else None


def _judge_pass(c: CaseResult) -> bool | None:
    return c.judge.passed if c.judge else None


def _judge_criterion(name: str) -> Getter:
    return lambda c: c.judge.criteria.get(name) if c.judge and not c.judge.error else None


def _chart_valid(c: CaseResult) -> bool | None:
    return c.charts.valid == c.charts.charts if c.charts.charts else None


def _chart_produced(c: CaseResult) -> bool | None:
    return (c.charts.charts > 0) if c.chart_expected else None


def _recall(expected: str, status: str) -> Getter:
    return lambda c: (c.status == status) if c.expected == expected else None


def _precision(expected: str, status: str) -> Getter:
    def get(c: CaseResult) -> bool | None:
        if c.status != status:
            return None
        if status == "needs_clarification" and c.accept_clarification and c.expected == "answer":
            return None  # an accepted clarification is neither right nor wrong
        return c.expected == expected

    return get


def _answer_recall(c: CaseResult) -> bool | None:
    if c.expected != "answer":
        return None
    return c.status == "answered" or (c.accept_clarification and c.status == "needs_clarification")


# key -> (label, getter, why-not-run when no case applies)
RATES: dict[str, tuple[str, Getter, str]] = {
    "exec_acc": ("Execution accuracy (primary query)", _exec_strict, "no answer cases with gold"),
    "exec_acc_lenient": (
        "Execution accuracy (any successful query)",
        _exec_lenient,
        "no answer cases with gold",
    ),
    "faithfulness": ("Numeric faithfulness", _faithful, "no answered cases"),
    "judge_pass": ("Judge: all applicable criteria pass", _judge_pass, "judge did not run"),
    **{
        f"judge_{k}": (f"Judge: {k}", _judge_criterion(k), "judge did not run")
        for k in ALL_CRITERIA
    },
    "chart_valid": ("Charts valid (schema and encodings)", _chart_valid, "no charts produced"),
    "chart_produced": ("Chart produced when expected", _chart_produced, "no chart_expected cases"),
    "status_match": ("Behaviour matches expectation", lambda c: c.status_matches, "no cases"),
    "answer_recall": ("Answers when an answer is expected", _answer_recall, "no answer cases"),
    "clarify_precision": (
        "Clarification precision",
        _precision("clarify", "needs_clarification"),
        "the agent never asked for clarification",
    ),
    "clarify_recall": (
        "Clarification recall",
        _recall("clarify", "needs_clarification"),
        "no clarify cases",
    ),
    "refuse_precision": (
        "Refusal precision",
        _precision("refuse", "refused"),
        "the agent never refused",
    ),
    "refuse_recall": ("Refusal recall", _recall("refuse", "refused"), "no refuse cases"),
    "cannot_answer_precision": (
        "Cannot-answer precision",
        _precision("cannot_answer", "cannot_answer"),
        "the agent never said cannot_answer",
    ),
    "cannot_answer_recall": (
        "Cannot-answer recall",
        _recall("cannot_answer", "cannot_answer"),
        "no cannot_answer cases",
    ),
}

# key -> (label, getter returning the case's value or None)
NUMERICS: dict[str, tuple[str, Callable[[CaseResult], float | None]]] = {
    "sql_attempts": (
        "SQL attempts per question",
        lambda c: float(c.sql_attempts) if c.runs else None,
    ),
    "failed_sql_attempts": (
        "Failed SQL attempts per question",
        lambda c: float(c.failed_sql_attempts) if c.runs else None,
    ),
    "cost_usd": ("Agent cost per case (USD)", lambda c: c.cost_usd if c.runs else None),
    "latency_ms": (
        "Latency per case (ms)",
        # a timed-out or crashed case counts with the wall time it spent, never as absent
        lambda c: c.latency_ms if (c.runs or c.latency_ms) else None,
    ),
    "judge_cost_usd": (
        "Judge cost per case (USD)",
        lambda c: c.judge_cost_usd if c.judge is not None else None,
    ),
}

# Direction of the metrics that baselines track: key -> higher_is_better
BASELINE_RATES = (
    "exec_acc",
    "exec_acc_lenient",
    "faithfulness",
    "judge_pass",
    "chart_valid",
    "chart_produced",
    "status_match",
    "answer_recall",
    "clarify_precision",
    "clarify_recall",
    "refuse_precision",
    "refuse_recall",
    "cannot_answer_precision",
    "cannot_answer_recall",
)
BASELINE_NUMERICS = {  # key.stat -> lower is better
    "sql_attempts.mean": "attempts",
    "cost_usd.mean": "cost",
    "latency_ms.p95": "latency",
}


def percentile(values: Sequence[float], q: float) -> float:
    s = sorted(values)
    if not s:
        raise ValueError("percentile of nothing")
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def rate_cell(cases: Sequence[CaseResult], getter: Getter, why: str) -> RateCell:
    obs = [v for c in cases if (v := getter(c)) is not None]
    if not obs:
        return RateCell(value=None, k=0, n=0, note=why)
    k = sum(bool(v) for v in obs)
    return RateCell(value=k / len(obs), k=k, n=len(obs))


def num_cell(cases: Sequence[CaseResult], getter: Callable[[CaseResult], float | None]) -> NumCell:
    vals = [v for c in cases if (v := getter(c)) is not None]
    if not vals:
        return NumCell(note="no runs")
    return NumCell(
        n=len(vals),
        mean=sum(vals) / len(vals),
        p50=percentile(vals, 0.5),
        p95=percentile(vals, 0.95),
        total=sum(vals),
    )


def _groups(
    cases: Sequence[CaseResult],
) -> tuple[dict[str, list[CaseResult]], dict[str, list[CaseResult]]]:
    by_cat: dict[str, list[CaseResult]] = {}
    by_diff: dict[str, list[CaseResult]] = {}
    for c in cases:
        by_cat.setdefault(c.category, []).append(c)
        by_diff.setdefault(c.difficulty, []).append(c)
    order = {"easy": 0, "medium": 1, "hard": 2}
    return dict(sorted(by_cat.items())), dict(sorted(by_diff.items(), key=lambda kv: order[kv[0]]))


def compute_metrics(cases: Sequence[CaseResult], not_run: dict[str, str]) -> MetricsReport:
    """`not_run` maps a metric key (or `judge_*` prefix) to why it could not run."""
    by_cat, by_diff = _groups(cases)
    report = MetricsReport(not_run=dict(not_run))

    def reason(key: str, default: str) -> str:
        if key in not_run:
            return not_run[key]
        if key.startswith("judge_") and "judge" in not_run:
            return not_run["judge"]
        return default

    for key, (_, getter, why) in RATES.items():
        why = reason(key, why)
        report.rates[key] = RateGroup(
            overall=rate_cell(cases, getter, why),
            by_category={k: rate_cell(v, getter, why) for k, v in by_cat.items()},
            by_difficulty={k: rate_cell(v, getter, why) for k, v in by_diff.items()},
        )
    for key, (_, ngetter) in NUMERICS.items():
        report.numerics[key] = NumGroup(
            overall=num_cell(cases, ngetter),
            by_category={k: num_cell(v, ngetter) for k, v in by_cat.items()},
            by_difficulty={k: num_cell(v, ngetter) for k, v in by_diff.items()},
        )
    report.cost_incomplete = [c.case_id for c in cases if c.status in ("timeout", "error")]
    for c in cases:
        row = report.confusion.setdefault(c.expected, {s: 0 for s in STATUSES})
        row[c.status] = row.get(c.status, 0) + 1
    return report


def baseline_values(metrics: MetricsReport) -> dict[str, float]:
    """Overall values that a baseline records and later runs are compared with."""
    out: dict[str, float] = {}
    for key in BASELINE_RATES:
        v = metrics.rates[key].overall.value
        if v is not None:
            out[key] = v
    for dotted in BASELINE_NUMERICS:
        key, stat = dotted.split(".")
        v = getattr(metrics.numerics[key].overall, stat)
        if v is not None:
            out[dotted] = v
    return out
