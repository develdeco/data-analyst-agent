"""Execution-accuracy comparison: what counts as the same result set."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from analyst.evals.compare import compare_results
from analyst.evals.dataset import CompareSpec


def cmp(agent_cols, agent_rows, gold_cols, gold_rows, **spec):  # type: ignore[no-untyped-def]
    return compare_results(agent_cols, agent_rows, gold_cols, gold_rows, CompareSpec(**spec))


def test_identical_results_match() -> None:
    assert cmp(["a", "b"], [["x", 1]], ["a", "b"], [["x", 1]]).matched


def test_row_order_is_ignored_unless_ordered() -> None:
    gold = [["a", 3], ["b", 2], ["c", 1]]
    agent = [["c", 1], ["a", 3], ["b", 2]]
    assert cmp(["k", "v"], agent, ["k", "v"], gold).matched
    ordered = cmp(["k", "v"], agent, ["k", "v"], gold, ordered=True)
    assert not ordered.matched
    assert cmp(["k", "v"], gold, ["k", "v"], gold, ordered=True).matched


def test_column_names_and_order_are_ignored() -> None:
    gold = [["EMEA", 10.5], ["NA", 20.25]]
    agent = [[10.5, "EMEA"], [20.25, "NA"]]
    assert cmp(["total", "area"], agent, ["region", "mrr"], gold).matched


def test_columns_are_matched_by_values_even_with_equal_looking_columns() -> None:
    gold = [[1, 1, "a"], [2, 3, "b"]]
    agent = [["b", 3, 2], ["a", 1, 1]]
    assert cmp(["x", "y", "z"], agent, ["p", "q", "r"], gold).matched


def test_extra_agent_columns_are_allowed() -> None:
    assert cmp(["k", "v", "helper"], [["a", 1, 99]], ["k", "v"], [["a", 1]]).matched


def test_gold_columns_subset_is_all_that_must_be_present() -> None:
    gold = [["a", 1, "free text"]]
    assert cmp(["k", "v"], [["a", 1]], ["k", "v", "note"], gold, gold_columns=["k", "v"]).matched
    assert not cmp(["k", "v"], [["a", 1]], ["k", "v", "note"], gold).matched


def test_missing_gold_column_names_fall_back_to_all_columns() -> None:
    assert cmp(["k"], [["a"]], ["k"], [["a"]], gold_columns=["nope"]).matched


def test_wrong_number_wrong_row_count_and_missing_columns_fail_with_a_reason() -> None:
    assert "rows" in cmp(["v"], [[1], [2]], ["v"], [[1]]).reason
    assert "columns" in cmp(["v"], [[1]], ["a", "b"], [[1, 2]]).reason
    assert not cmp(["v"], [[1000]], ["v"], [[1100]]).matched


@pytest.mark.parametrize(
    ("agent", "gold", "spec", "ok"),
    [
        (1000.0, 1004.0, {"numeric_rel_tol": 0.005}, True),  # 0.4% off
        (1000.0, 1010.0, {"numeric_rel_tol": 0.005}, False),
        (0.0136, 0.0136123, {"numeric_abs_tol": 0.0005, "numeric_rel_tol": 0.0}, True),
        (0.0136, 0.0146, {"numeric_abs_tol": 0.0005, "numeric_rel_tol": 0.0}, False),
        (1.36, 0.0136, {"numeric_abs_tol": 0.0005}, False),  # percent is not a fraction
    ],
)
def test_numeric_tolerances(agent: float, gold: float, spec: dict[str, float], ok: bool) -> None:
    assert cmp(["v"], [[agent]], ["v"], [[gold]], **spec).matched is ok


def test_type_normalisation() -> None:
    assert cmp(["v"], [[Decimal("12.50")]], ["v"], [[12.5]]).matched  # Decimal vs float
    assert cmp(["v"], [[12]], ["v"], [[12.0]]).matched  # int vs float
    assert cmp(["v"], [["12.5"]], ["v"], [[12.5]]).matched  # numeric string
    assert cmp(["d"], [["2026-11-30"]], ["d"], [[dt.date(2026, 11, 30)]]).matched
    assert cmp(["d"], [["2026-11-01T00:00:00-04:00"]], ["d"], [["2026-11-01"]]).matched
    assert cmp(
        ["t"], [["2026-11-01T04:00:00+00:00"]], ["t"], [["2026-11-01T00:00:00-04:00"]]
    ).matched
    assert not cmp(["d"], [["2026-11-30"]], ["d"], [["2026-12-01"]]).matched
    assert cmp(["s"], [[" EMEA "]], ["s"], [["emea"]]).matched
    assert cmp(["b"], [["t"]], ["b"], [[True]]).matched


def test_null_matches_only_null() -> None:
    assert cmp(["r", "n"], [[None, 3]], ["r", "n"], [[None, 3]]).matched
    assert not cmp(["r", "n"], [["Unknown", 3]], ["r", "n"], [[None, 3]]).matched
    assert not cmp(["v"], [[0]], ["v"], [[None]]).matched


def test_empty_gold_needs_an_empty_agent_result() -> None:
    assert cmp(["v"], [], ["v"], []).matched
    assert not cmp(["v"], [[1]], ["v"], []).matched


def test_duplicate_rows_are_counted() -> None:
    assert cmp(["v"], [[1], [1], [2]], ["v"], [[1], [2], [2]]).matched is False
    assert cmp(["v"], [[1], [1], [2]], ["v"], [[2], [1], [1]]).matched


def test_all_numeric_rows_match_with_tolerance_in_any_order() -> None:
    gold = [[100.0, 5], [200.0, 6], [300.0, 7]]
    agent = [[300.4, 7], [99.9, 5], [200.2, 6]]
    assert cmp(["a", "b"], agent, ["a", "b"], gold, numeric_rel_tol=0.005).matched
