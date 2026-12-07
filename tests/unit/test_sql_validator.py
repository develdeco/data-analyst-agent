"""The SQL validator is the first of three read-only layers (ADR 0003)."""

import pytest

from analyst.sqlsafety import SqlPolicy, UnsafeQueryError, validate_sql

POLICY = SqlPolicy(row_limit=100)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT region, COUNT(*) FROM analytics.accounts GROUP BY region",
        "WITH m AS (SELECT * FROM analytics.subscriptions) SELECT COUNT(*) FROM m",
        "SELECT a FROM analytics.x UNION ALL SELECT b FROM raw.usage_events",
        "SELECT d::date FROM generate_series('2025-01-01'::date, '2025-12-01', interval '1 month') d",
        "SELECT name FROM analytics.accounts WHERE name LIKE '%a%'",
        "SELECT * FROM accounts",
    ],
)
def test_allows_read_only_selects(sql: str) -> None:
    validate_sql(sql, POLICY)


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("", "empty"),
        ("DELETE FROM analytics.accounts", "only SELECT"),
        ("SELECT 1; DROP TABLE analytics.accounts", "exactly one statement"),
        ("SELECT 1; SELECT 2", "exactly one statement"),
        (
            "WITH d AS (DELETE FROM analytics.accounts RETURNING *) SELECT * FROM d",
            "not allowed",
        ),
        ("SELECT pg_sleep(10)", "pg_sleep"),
        ("SELECT * INTO t FROM analytics.accounts", "not allowed"),
        ("SELECT * FROM pg_catalog.pg_roles", "outside the allowed schemas"),
        ("SELECT * FROM core.accounts", "outside the allowed schemas"),
        ("SELECT * FROM analytics.accounts FOR UPDATE", "not allowed"),
        ("SELECT set_config('role', 'postgres', false)", "set_config"),
        ("UPDATE analytics.accounts SET name = 'x'", "only SELECT"),
        ("COPY analytics.accounts TO STDOUT", "only SELECT"),
    ],
)
def test_rejects_unsafe_queries(sql: str, reason: str) -> None:
    with pytest.raises(UnsafeQueryError, match=reason):
        validate_sql(sql, POLICY)


def test_row_limit_is_clamped_and_reports_tables() -> None:
    v = validate_sql(
        "SELECT * FROM analytics.accounts a JOIN raw.usage_events e USING (account_id)", POLICY
    )
    assert v.limit_applied
    assert v.sql.endswith("LIMIT 101")
    assert v.tables == ["analytics.accounts", "raw.usage_events"]

    small = validate_sql("SELECT * FROM analytics.accounts LIMIT 10", POLICY)
    assert not small.limit_applied

    big = validate_sql("SELECT * FROM analytics.accounts LIMIT 100000", POLICY)
    assert big.limit_applied
    assert "100000" not in big.sql
