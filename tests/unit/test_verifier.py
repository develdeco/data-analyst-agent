"""Numeric faithfulness: numbers in prose must come from a successful query result."""

from analyst.agent.verifier import extract_numbers, verify_numbers
from analyst.domain import QueryRecord


def _q(rows: list[list[object]], status: str = "ok") -> QueryRecord:
    return QueryRecord.model_validate(
        {
            "query_id": "q1",
            "attempt": 1,
            "sql": "select",
            "status": status,
            "rows": rows,
            "row_count": len(rows),
        }
    )


def test_formatted_numbers_match_results() -> None:
    q = _q([["EMEA", 412, 1234567.891, 0.0734]])
    prose = "EMEA has 412 active accounts, $1.23M MRR ($1,234,568), and churn of 7.3%."
    v = verify_numbers(prose, [q])
    assert v.ok, v.unverified
    assert v.numbers_checked == 4


def test_flags_numbers_not_in_any_result() -> None:
    q = _q([[412, 999.0]])
    v = verify_numbers("There are 77 accounts and $999K of MRR.", [q])
    assert v.unverified == ["77", "$999K"]


def test_structural_numbers_are_exempt() -> None:
    prose = (
        "In November 2026 (2026-11-30), Q3 and the last 90 days, the top 5 plans across "
        "3 regions in 2025 grew; see `LIMIT 1000`."
    )
    assert extract_numbers(prose) == []


def test_numbers_from_the_question_are_exempt() -> None:
    v = verify_numbers(
        "Accounts with more than 250 seats: 17.", [_q([[17]])], question="more than 250 seats?"
    )
    assert v.ok


def test_failed_queries_do_not_count() -> None:
    v = verify_numbers("Total is 4,210.", [_q([[4210]], status="error")])
    assert v.unverified == ["4,210"]


def test_row_count_counts_as_a_result_value() -> None:
    v = verify_numbers("I found 14 accounts.", [_q([[f"acct-{i}"] for i in range(14)])])
    assert v.ok


def test_dates_inside_markdown_emphasis_are_exempt() -> None:
    assert extract_numbers("_Lumenkin, data through 2026-11-30_ and *2026-12-01*") == []
