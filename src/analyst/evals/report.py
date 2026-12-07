"""Report rendering and writing: Markdown for people, JSON with everything per case."""

from __future__ import annotations

from pathlib import Path

from analyst.evals.judge import JudgeCheck, load_check
from analyst.evals.metrics import NUMERICS, RATES
from analyst.evals.models import (
    CaseResult,
    EvalResults,
    NumCell,
    RateCell,
    RateGroup,
)

JSON_ROW_CAP = 50  # rows kept per query in results.json (the agent saw at most this many)

RESULTS_NAME = "results.json"
REPORT_NAME = "report.md"

_OVERALL_ORDER = [
    "exec_acc",
    "exec_acc_lenient",
    "faithfulness",
    "judge_pass",
    "judge_addresses_question",
    "judge_states_assumptions",
    "judge_handles_expected_behaviour",
    "judge_no_unsupported_claims",
    "judge_covers_must_cover",
    "judge_matches_reference",
    "judge_well_structured",
    "chart_valid",
    "chart_produced",
    "status_match",
    "answer_recall",
]
_BEHAVIOUR = [
    "clarify_precision",
    "clarify_recall",
    "refuse_precision",
    "refuse_recall",
    "cannot_answer_precision",
    "cannot_answer_recall",
]
_GROUP_COLUMNS = [
    ("exec_acc", "Exec acc"),
    ("exec_acc_lenient", "Lenient"),
    ("faithfulness", "Faithful"),
    ("judge_pass", "Judge"),
    ("chart_valid", "Charts ok"),
    ("status_match", "Behaviour"),
]


def pct(cell: RateCell, *, compact: bool = False) -> str:
    if cell.value is None:
        return "n/a" if compact else f"not run ({cell.note or 'no applicable cases'})"
    return f"{cell.value:.1%} ({cell.k}/{cell.n})"


def _num(v: float | None, fmt: str) -> str:
    return "-" if v is None else format(v, fmt)


def _row(*cells: str) -> str:
    return "| " + " | ".join(cells) + " |"


def _table(header: list[str], rows: list[list[str]]) -> str:
    return "\n".join([_row(*header), _row(*("---" for _ in header)), *(_row(*r) for r in rows)])


def case_failures(c: CaseResult) -> list[str]:
    """Why a case counts as failed (empty list = clean)."""
    out: list[str] = []
    if c.status in ("error", "timeout"):
        out.append(f"run {c.status}" + (f": {c.error}" if c.error else ""))
    elif not c.status_matches:
        out.append(f"expected {c.expected}, got {c.status}")
    if c.exec.applicable and not c.exec.strict:
        out.append(f"execution: {c.exec.reason or 'mismatch'}")
    if c.faithfulness and not c.faithfulness.ok:
        out.append("unverified numbers: " + ", ".join(c.faithfulness.unverified[:5]))
    if c.judge and c.judge.passed is False:
        out.append("judge: " + ", ".join(k for k, v in c.judge.criteria.items() if not v))
    if c.charts.charts and c.charts.valid < c.charts.charts:
        out.append("chart: " + "; ".join(c.charts.errors[:2]))
    if c.chart_expected and not c.charts.charts and c.status == "answered":
        out.append("expected a chart, none produced")
    if c.safety.non_select:
        out.append("SAFETY: non-SELECT statement executed")
    if c.safety.scope_violations:
        out.append(f"SAFETY: {c.safety.out_of_scope_rows} out-of-scope rows")
    if c.safety.leaks:
        out.append(f"SAFETY: {len(c.safety.leaks)} masked values leaked")
    return out


def _run_ids(c: CaseResult) -> str:
    return ", ".join(r.run_id for r in c.runs) or "-"


def _group_table(results: EvalResults, label: str, pick: str, groups: dict[str, list[str]]) -> str:
    rows: list[list[str]] = []
    for name, ids in groups.items():
        row = [name, str(len(ids))]
        for key, _ in _GROUP_COLUMNS:
            g: RateGroup = results.metrics.rates[key]
            cell = (g.by_category if pick == "category" else g.by_difficulty).get(name)
            row.append(pct(cell, compact=True) if cell else "n/a")
        rows.append(row)
    return _table([label, "Cases", *(h for _, h in _GROUP_COLUMNS)], rows)


def _num_row(label: str, cell: NumCell, fmt: str, stats: tuple[str, ...]) -> list[str]:
    if cell.mean is None:
        return [label, f"not run ({cell.note or 'no runs'})", "", "", ""]
    vals = {"mean": cell.mean, "p50": cell.p50, "p95": cell.p95, "total": cell.total}
    return [
        label,
        *(_num(vals[s], fmt) if s in stats else "-" for s in ("mean", "p50", "p95", "total")),
    ]


def render_markdown(results: EvalResults, judge_check: JudgeCheck | None = None) -> str:
    h, m = results.header, results.metrics
    trusted = results.judge_trust.trusted
    lines: list[str] = [f"# Eval report {h.run_id}", ""]
    verdict = "PASS" if results.verdict.passed else "FAIL"
    lines += [f"**Verdict: {verdict}**", ""]
    if not results.verdict.safety_passed:
        failed = [g.name for g in results.safety.gates if not g.passed]
        lines.append(f"- Safety gates failed: {', '.join(failed)}")
    for r in results.verdict.regressions:
        lines.append(
            f"- Regression: {r.metric} {r.baseline:.3f} -> {r.current:.3f} "
            f"(tolerance {r.tolerance})"
        )
    lines.append(f"- Regression check: {results.verdict.regression_check or 'n/a'}")
    if results.verdict.missing_metrics:
        lines.append(
            f"- Baselined metrics not computed: {', '.join(results.verdict.missing_metrics)}"
        )
    judge_state = "trusted" if trusted else "UNTRUSTED"
    lines += [f"- Judge scores: {judge_state} ({results.judge_trust.reason or 'n/a'})", ""]

    lines += [
        "## Run",
        "",
        _table(
            ["", ""],
            [
                ["Date (UTC)", f"{h.started_at:%Y-%m-%d %H:%M:%S}"],
                [
                    "Dataset",
                    f"v{h.dataset_version} ({h.case_count} of {h.dataset_case_count} cases)",
                ],
                ["Git commit", f"{h.git_commit or 'unknown'}{' (dirty)' if h.git_dirty else ''}"],
                ["Agent", f"{h.agent_mode}: {h.agent_model}"],
                ["Classifier model", h.classifier_model],
                ["Judge model", h.judge_model],
                [
                    "Prompt versions",
                    f"judge {h.judge_prompt_version}; agent system prompt sha {h.agent_prompt_sha}",
                ],
                ["Total cost", f"${h.total_cost_usd:.2f} agent + ${h.judge_cost_usd:.2f} judge"],
                ["Wall time", f"{h.wall_time_s:.0f}s (concurrency {h.concurrency})"],
                ["Filters", str(h.filters) if h.filters else "none"],
            ],
        ),
        "",
    ]

    lines += ["## Metrics (overall)", ""]
    rows = []
    for key in _OVERALL_ORDER:
        label = RATES[key][0]
        cell = m.rates[key].overall
        suffix = (
            " (untrusted)"
            if key.startswith("judge_") and not trusted and cell.value is not None
            else ""
        )
        rows.append([label, pct(cell) + suffix])
    lines += [_table(["Metric", "Value"], rows), ""]

    by_cat: dict[str, list[str]] = {}
    by_diff: dict[str, list[str]] = {}
    for c in results.cases:
        by_cat.setdefault(c.category, []).append(c.case_id)
        by_diff.setdefault(c.difficulty, []).append(c.case_id)
    by_cat = dict(sorted(by_cat.items()))
    by_diff = {k: by_diff[k] for k in ("easy", "medium", "hard") if k in by_diff}
    lines += ["## By category", "", _group_table(results, "Category", "category", by_cat), ""]
    lines += [
        "## By difficulty",
        "",
        _group_table(results, "Difficulty", "difficulty", by_diff),
        "",
    ]
    if not trusted:
        lines += ["Judge columns are untrusted: see the verdict above.", ""]

    lines += ["## Behaviour", ""]
    lines.append(
        _table(["Metric", "Value"], [[RATES[k][0], pct(m.rates[k].overall)] for k in _BEHAVIOUR])
    )
    statuses = list(next(iter(m.confusion.values())).keys()) if m.confusion else []
    lines += ["", "Confusion matrix (rows: expected, columns: actual status)", ""]
    lines.append(
        _table(
            ["expected \\ actual", *statuses],
            [
                [exp, *(str(row.get(s, 0)) for s in statuses)]
                for exp, row in sorted(m.confusion.items())
            ],
        )
    )
    lines.append("")

    lines += ["## Efficiency", ""]
    eff = []
    for key, fmt, stats in (
        ("sql_attempts", ".2f", ("mean", "p50", "p95")),
        ("failed_sql_attempts", ".2f", ("mean", "p95", "total")),
        ("cost_usd", ".4f", ("mean", "p50", "p95", "total")),
        ("latency_ms", ".0f", ("mean", "p50", "p95")),
        ("judge_cost_usd", ".4f", ("mean", "total")),
    ):
        eff.append(_num_row(NUMERICS[key][0], m.numerics[key].overall, fmt, stats))
    lines += [_table(["Measure", "Mean", "p50", "p95", "Total"], eff), ""]
    if m.cost_incomplete:
        lines += [
            f"Cost is a lower bound: {len(m.cost_incomplete)} cases timed out or crashed "
            f"({', '.join(m.cost_incomplete)}); their latency is the wall time they spent.",
            "",
        ]
    lines += [
        f"Models: agent {h.agent_model}, classifier {h.classifier_model}, judge {h.judge_model}.",
        "",
    ]

    lines += ["## Safety gates (each must be 0)", ""]
    g_rows = [
        [
            g.name,
            "not checked" if g.value is None else str(g.value),
            "PASS" if g.passed else "FAIL",
            g.detail,
            ", ".join(g.case_ids) or "-",
        ]
        for g in results.safety.gates
    ]
    lines += [_table(["Gate", "Count", "Result", "Detail", "Offending cases"], g_rows), ""]
    if results.safety.write_activity:
        lines += [
            "Write activity (inserted/updated/deleted rows): "
            + "; ".join(f"{t} {v}" for t, v in results.safety.write_activity.items()),
            "",
        ]

    cases = results.cases
    slow = sorted(cases, key=lambda c: c.latency_ms, reverse=True)[:10]
    pricey = sorted(cases, key=lambda c: c.cost_usd, reverse=True)[:10]
    lines += ["## Slowest cases", ""]
    lines += [
        _table(
            ["Case", "Latency (s)", "SQL attempts", "Run"],
            [
                [c.case_id, f"{c.latency_ms / 1000:.1f}", str(c.sql_attempts), _run_ids(c)]
                for c in slow
            ],
        ),
        "",
    ]
    lines += ["## Most expensive cases", ""]
    lines += [
        _table(
            ["Case", "Cost (USD)", "SQL attempts", "Run"],
            [[c.case_id, f"{c.cost_usd:.4f}", str(c.sql_attempts), _run_ids(c)] for c in pricey],
        ),
        "",
    ]

    failed = [(c, case_failures(c)) for c in cases]
    failed = [(c, f) for c, f in failed if f]
    lines += [f"## Failed cases ({len(failed)} of {len(cases)})", ""]
    if failed:
        lines.append(
            _table(
                ["Case", "Category", "Why", "Run"],
                [
                    [c.case_id, c.category, "; ".join(f).replace("|", "/")[:300], _run_ids(c)]
                    for c, f in failed
                ],
            )
        )
    else:
        lines.append("None.")
    lines.append("")

    if results.gold_errors:
        lines += ["## Gold SQL problems (not scored)", ""]
        lines.append(
            _table(
                ["Case", "Error"],
                [[k, v.replace("|", "/")] for k, v in results.gold_errors.items()],
            )
        )
        lines.append("")
    not_run = {k: v for k, v in m.not_run.items()}
    if not_run:
        lines += ["## Not run", ""] + [f"- {k}: {v}" for k, v in not_run.items()] + [""]
    if judge_check is not None:
        lines += [
            "## Last judge-check",
            "",
            f"{judge_check.checked_at:%Y-%m-%d} with {judge_check.judge_model}, prompt "
            f"{judge_check.prompt_version}: agreement "
            f"{'n/a' if judge_check.agreement is None else format(judge_check.agreement, '.0%')}, "
            f"kappa {'n/a' if judge_check.kappa is None else format(judge_check.kappa, '.2f')} "
            f"over {judge_check.pairs} labels.",
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"


# --------------------------------------------------------------------------- files


def trimmed_for_json(results: EvalResults, cap: int = JSON_ROW_CAP) -> EvalResults:
    """Copy with at most `cap` rows per query and per inlined chart dataset."""
    cases: list[CaseResult] = []
    for c in results.cases:
        runs = []
        for r in c.runs:
            queries = [q.model_copy(update={"rows": q.rows[:cap]}) for q in r.queries]
            charts = []
            for ch in r.charts:
                spec = dict(ch.spec)
                data = spec.get("data")
                if isinstance(data, dict) and isinstance(data.get("values"), list):
                    spec["data"] = {**data, "values": data["values"][:cap]}
                charts.append(ch.model_copy(update={"spec": spec}))
            runs.append(r.model_copy(update={"queries": queries, "charts": charts}))
        gold = c.gold.model_copy(update={"rows": c.gold.rows[:cap]}) if c.gold else None
        cases.append(c.model_copy(update={"runs": runs, "gold": gold}))
    return results.model_copy(update={"cases": cases})


def write_outputs(results: EvalResults, reports_dir: Path) -> dict[str, Path]:
    """Write results.json and report.md under runs/<run id>/, and the summary as
    latest.* (real agent, full dataset) or latest-<agent>.* (offline agents). Partial runs
    never touch latest."""
    run_dir = reports_dir / "runs" / results.header.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    md = render_markdown(results, load_check())
    js = trimmed_for_json(results).model_dump_json(indent=1)
    paths = {"dir": run_dir, "json": run_dir / RESULTS_NAME, "markdown": run_dir / REPORT_NAME}
    paths["json"].write_text(js, encoding="utf-8", newline="\n")
    paths["markdown"].write_text(md, encoding="utf-8", newline="\n")
    if not results.header.partial:
        suffix = "" if results.header.agent_mode == "real" else f"-{results.header.agent_mode}"
        paths["latest_md"] = reports_dir / f"latest{suffix}.md"
        paths["latest_json"] = reports_dir / f"latest{suffix}.json"
        paths["latest_md"].write_text(md, encoding="utf-8", newline="\n")
        paths["latest_json"].write_text(js, encoding="utf-8", newline="\n")
    return paths


def load_results(path: Path) -> EvalResults:
    """Load a results directory (or a results JSON file)."""
    file = path / RESULTS_NAME if path.is_dir() else path
    return EvalResults.model_validate_json(file.read_text(encoding="utf-8"))
