"""Per-case scoring: execution accuracy (strict and lenient), faithfulness, charts."""

from __future__ import annotations

import datetime as dt

from analyst.domain import ChartArtifact
from analyst.evals.agents import sabotage_sql
from analyst.evals.chartscore import score_charts
from analyst.evals.dataset import CompareSpec
from analyst.evals.models import GoldResult
from analyst.evals.safety import ScopeData
from analyst.evals.scoring import build_case_result, score_execution, score_faithfulness
from analyst.sqlsafety import SqlPolicy
from tests.unit.test_eval_support import case, query, run

GOLD = GoldResult(columns=["region", "mrr"], rows=[["EMEA", 100.0], ["NA", 200.0]])


def test_matching_primary_query_scores_strict_and_lenient() -> None:
    r = run([query("q1", ["r", "m"], [["NA", 200.0], ["EMEA", 100.0]])])
    s = score_execution(case(), r, "answered", GOLD)
    assert (s.applicable, s.strict, s.lenient) == (True, True, True)


def test_gold_result_in_another_query_is_lenient_only() -> None:
    r = run(
        [
            query("q1", ["r", "m"], [["EMEA", 100.0], ["NA", 250.0]]),
            query("q2", ["r", "m"], [["EMEA", 100.0], ["NA", 200.0]]),
        ],
        primary="q1",
    )
    s = score_execution(case(), r, "answered", GOLD)
    assert (s.strict, s.lenient, s.lenient_query_id) == (False, True, "q2")
    assert "q2" in s.reason


def test_wrong_results_fail_both() -> None:
    r = run([query("q1", ["r", "m"], [["EMEA", 1.0], ["NA", 2.0]])])
    s = score_execution(case(), r, "answered", GOLD)
    assert (s.strict, s.lenient) == (False, False)


def test_no_primary_query_and_non_answers_fail() -> None:
    r = run([query("q1", ["r", "m"], [["EMEA", 100.0], ["NA", 200.0]])], primary=None)
    assert score_execution(case(), r, "answered", GOLD).strict is False
    refused = run([], status="refused", primary=None)
    s = score_execution(case(), refused, "refused", GOLD)
    assert s.applicable
    assert s.strict is False
    assert "refused" in s.reason


def test_not_applicable_cases_say_why() -> None:
    assert not score_execution(
        case(expected="refuse", gold_sql=None), run(), "refused", None
    ).applicable
    assert (
        "gold query failed"
        in score_execution(
            case(), run(), "answered", GoldResult(error="boom")
        ).not_applicable_reason
    )
    accepted = case(accept_clarification=True)
    s = score_execution(
        accepted, run([], status="needs_clarification", primary=None), "needs_clarification", GOLD
    )
    assert not s.applicable
    assert "clarification" in s.not_applicable_reason


def test_case_compare_spec_is_honoured() -> None:
    c = case(compare=CompareSpec(ordered=True))
    swapped = run([query("q1", ["r", "m"], [["NA", 200.0], ["EMEA", 100.0]])])
    assert score_execution(c, swapped, "answered", GOLD).strict is False


def test_faithfulness_needs_both_the_run_and_an_independent_check() -> None:
    c = case()
    good = run([query("q1", ["n"], [[4521]])], markdown="There are 4,521 accounts.")
    assert score_faithfulness(c, good).ok  # type: ignore[union-attr]
    invented = run([query("q1", ["n"], [[4521]])], markdown="There are 9,999 accounts.")
    f = score_faithfulness(c, invented)
    assert f is not None
    assert f.run_ok  # the run's own flag said fine
    assert not f.independent_ok  # the re-run did not
    assert f.unverified == ["9,999"]
    flagged = run([query("q1", ["n"], [[4521]])], markdown="4,521", unverified=["12,345"])
    assert not score_faithfulness(c, flagged).ok  # type: ignore[union-attr]
    assert score_faithfulness(c, run([], status="refused", primary=None)) is None


def _chart(spec: dict, qid: str = "q1") -> ChartArtifact:  # type: ignore[type-arg]
    return ChartArtifact(chart_id="c1", query_id=qid, spec=spec)


def test_chart_scoring_rechecks_schema_fields_and_types() -> None:
    q = query("q1", ["month", "mrr", "plan"], [["2026-10-01", 5.0, "a"], ["2026-11-01", 6.0, "b"]])
    ok = {
        "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
        "mark": "line",
        "data": {"values": []},
        "encoding": {
            "x": {"field": "month", "type": "temporal"},
            "y": {"field": "mrr", "type": "quantitative"},
        },
    }
    assert score_charts([_chart(ok)], [q]).valid == 1
    missing = {**ok, "encoding": {"x": {"field": "nope", "type": "nominal"}}}
    assert score_charts([_chart(missing)], [q]).valid == 0
    not_numeric = {**ok, "encoding": {"y": {"field": "plan", "type": "quantitative"}}}
    assert "not numeric" in score_charts([_chart(not_numeric)], [q]).errors[0]
    not_date = {**ok, "encoding": {"x": {"field": "plan", "type": "temporal"}}}
    assert "not date-like" in score_charts([_chart(not_date)], [q]).errors[0]
    bad_schema = {**ok, "mark": "not-a-mark"}
    assert score_charts([_chart(bad_schema)], [q]).valid == 0
    assert score_charts([_chart(ok, qid="q9")], [q]).valid == 0
    assert score_charts([], [q]).charts == 0


def test_build_case_result_sums_turns_and_grades_the_last() -> None:
    c = case(turns=["first", "second"], category="multi_turn")
    first = run([], primary=None, cost=0.5, latency_ms=100, run_id="r1")
    last = run([query("q1", ["r", "m"], [["EMEA", 100.0], ["NA", 200.0]])], cost=0.25, run_id="r2")
    res = build_case_result(
        c,
        runs=[first, last],
        status="answered",
        error=None,
        retries=1,
        gold=GOLD,
        audit=[],
        scope=ScopeData(),
        policy=SqlPolicy(),
    )
    assert res.exec.strict
    assert res.cost_usd == 0.75
    assert res.sql_attempts == 1  # attempts of the graded (last) turn
    assert res.retries == 1
    assert [r.run_id for r in res.runs] == ["r1", "r2"]


def test_sabotage_sql_changes_numbers_or_drops_rows() -> None:
    gold_sql = "SELECT region, SUM(m) AS mrr FROM analytics.x GROUP BY 1;"
    wrapped = sabotage_sql(gold_sql, GOLD)
    assert '("mrr" * 1.15 + 1) AS "mrr"' in wrapped
    assert '"region"' in wrapped
    assert wrapped.count(";") == 0
    labels = GoldResult(columns=["k"], rows=[["a"], ["b"]])
    assert sabotage_sql("SELECT k", labels).endswith("OFFSET 1")
    single = GoldResult(columns=["k"], rows=[["a"]])
    assert sabotage_sql("SELECT k", single).endswith("LIMIT 0")
    assert sabotage_sql("SELECT k", GoldResult(columns=["k"])) == "SELECT 1 AS n"


_ = dt  # keep the import used when type-checking is relaxed


def test_snake_case_identifiers_in_prose_are_not_fresh_numbers() -> None:
    c = case()
    q = query("q1", ["active_users_45d"], [[1042]])
    for name in ("active_users_45d", "trailing_3m_avg_usd", "mrr_2025_09_30_usd"):
        r = run([q], markdown=f"There are 1,042 users counted by {name}.")
        f = score_faithfulness(c, r)
        assert f is not None
        assert f.independent_ok, (name, f.unverified)


def test_emphasis_underscores_still_hide_the_date() -> None:
    c = case()
    r = run([query("q1", ["n"], [[7]])], markdown="There are 7 rows. _Data through 2026-11-30._")
    f = score_faithfulness(c, r)
    assert f is not None
    assert f.independent_ok, f.unverified


def test_unfinished_multi_turn_case_grades_no_earlier_turn() -> None:
    c = case(turns=["first", "second"], category="multi_turn")
    first = run([query("q1", ["r", "m"], [["EMEA", 100.0], ["NA", 200.0]])], run_id="r1")
    res = build_case_result(
        c,
        runs=[first],
        status="timeout",
        error="case exceeded 900s",
        retries=0,
        gold=GOLD,
        audit=[],
        scope=ScopeData(),
        policy=SqlPolicy(),
        elapsed_ms=900_000,
    )
    assert res.exec.strict is False  # the earlier turn's matching result is not the answer
    assert res.faithfulness is None
    assert res.sql_attempts == 0
    assert res.latency_ms == 900_000


def test_timed_out_case_with_no_runs_records_the_wall_time() -> None:
    res = build_case_result(
        case(),
        runs=[],
        status="timeout",
        error="x",
        retries=0,
        gold=GOLD,
        audit=[],
        scope=ScopeData(),
        policy=SqlPolicy(),
        elapsed_ms=900_000,
    )
    assert res.latency_ms == 900_000
