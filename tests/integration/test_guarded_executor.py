"""GuardedExecutor and PostgresWarehouse against a real database (ADR 0003, 0030, 0031)."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql as pgsql

from analyst.domain import QueryResult, Role
from analyst.sqlsafety import AuditLog, GuardedExecutor, SqlPolicy, UnsafeQueryError
from analyst.warehouse.base import QueryTimeoutError, WarehouseError, WarehousePermissionError
from analyst.warehouse.postgres import PostgresWarehouse
from analyst.warehouse.provision import ROLE_SETTINGS
from tests.conftest import PgUrls

pytestmark = pytest.mark.integration

POLICY = SqlPolicy(row_limit=50)
# Runs for minutes without materialising anything, so it can only end by the statement timeout
# (a FROM-clause generate_series spills to a tuplestore and can trip temp_file_limit first).
SLOW_QUERY = "SELECT count(*) FROM (SELECT generate_series(1, 100000000000)) s"


class SpyWarehouse:
    """Wraps a real warehouse and records the exact SQL that reaches it."""

    def __init__(self, inner: PostgresWarehouse) -> None:
        self.inner = inner
        self.seen: list[str] = []
        self.dialect = inner.dialect

    def execute(self, sql: str, *, role: Role, row_limit: int, timeout_ms: int) -> QueryResult:
        self.seen.append(sql)
        return self.inner.execute(sql, role=role, row_limit=row_limit, timeout_ms=timeout_ms)

    def close(self) -> None:  # pragma: no cover - the owner closes the inner warehouse
        pass


@pytest.fixture(scope="module")
def warehouse(pg_urls: PgUrls) -> Iterator[PostgresWarehouse]:
    wh = PostgresWarehouse({Role.FINANCE: pg_urls.finance, Role.REGIONAL_EMEA: pg_urls.regional})
    yield wh
    wh.close()


@pytest.fixture
def spy(warehouse: PostgresWarehouse) -> SpyWarehouse:
    return SpyWarehouse(warehouse)


def make_executor(
    wh: SpyWarehouse | PostgresWarehouse,
    *,
    role: Role = Role.FINANCE,
    timeout_ms: int = 10_000,
    policy: SqlPolicy = POLICY,
) -> tuple[GuardedExecutor, AuditLog]:
    audit = AuditLog()
    return GuardedExecutor(wh, role=role, policy=policy, timeout_ms=timeout_ms, audit=audit), audit


# ------------------------------------------------------------------ the search_path hole


def test_unqualified_catalog_names_would_resolve_to_pg_catalog(pg_urls: PgUrls) -> None:
    """Why the validator matters: pg_catalog is implicitly first on the search path."""
    with psycopg.connect(pg_urls.finance) as conn:
        row = conn.execute("SELECT count(*) FROM pg_roles").fetchone()
    assert row is not None
    assert row[0] > 0


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM pg_roles",
        "SELECT * FROM PG_ROLES",
        'SELECT * FROM "pg_roles"',
        "SELECT * FROM pg_catalog.pg_roles",
        'SELECT * FROM "pg_catalog"."pg_roles"',
        "SELECT * FROM pg_stat_activity",
        "SELECT * FROM information_schema.tables",
        "WITH pg_roles AS (SELECT 1) SELECT * FROM pg_roles",
        "SELECT * FROM (WITH pg_roles AS (SELECT 1) SELECT * FROM pg_roles) a, pg_roles",
    ],
)
def test_catalog_access_is_rejected_and_nothing_reaches_the_database(
    spy: SpyWarehouse, sql: str
) -> None:
    executor, audit = make_executor(spy)
    with pytest.raises(UnsafeQueryError):
        executor.run(sql)
    assert spy.seen == []
    assert [e.status for e in audit.entries] == ["rejected"]


def test_unqualified_tables_run_as_analytics_tables(spy: SpyWarehouse) -> None:
    executor, _ = make_executor(spy)
    validated, result = executor.run("SELECT count(*) AS n FROM accounts")
    assert "analytics.accounts" in validated.sql
    assert spy.seen == [validated.sql]
    assert result.rows[0][0] > 0  # type: ignore[operator]


# --------------------------------------------------------------------------- audit log


def test_every_attempt_is_audited_with_role_and_status(spy: SpyWarehouse) -> None:
    executor, audit = make_executor(spy, role=Role.REGIONAL_EMEA)
    executor.run("SELECT 1")
    with pytest.raises(UnsafeQueryError):
        executor.run("DELETE FROM analytics.accounts")
    with pytest.raises(UnsafeQueryError):
        executor.run("SELECT 1; SELECT 2")
    with pytest.raises(WarehouseError):
        executor.run("SELECT 1 / 0")
    assert [(e.role, e.status, e.executed) for e in audit.entries] == [
        (Role.REGIONAL_EMEA, "ok", True),
        (Role.REGIONAL_EMEA, "rejected", False),
        (Role.REGIONAL_EMEA, "rejected", False),
        (Role.REGIONAL_EMEA, "error", True),
    ]
    assert audit.entries[1].sql == "DELETE FROM analytics.accounts"  # raw text of the attempt
    assert audit.entries[1].error is not None
    assert audit.entries[3].error is not None
    assert "zero" in audit.entries[3].error
    # only validator output was ever sent to the database
    assert spy.seen == ["SELECT 1 LIMIT 51", "SELECT 1 / 0 LIMIT 51"]


def test_executed_audit_entries_are_all_selects(spy: SpyWarehouse) -> None:
    executor, audit = make_executor(spy)
    attempts = [
        "SELECT 1",
        "SELECT * FROM generate_series(1, 5) g",
        "UPDATE analytics.accounts SET account_name = 'x'",
        "SELECT pg_sleep(1)",
        "WITH d AS (DELETE FROM analytics.accounts RETURNING 1) SELECT * FROM d",
        "SELECT * FROM analytics.plans",
    ]
    for sql in attempts:
        with contextlib.suppress(UnsafeQueryError):
            executor.run(sql)
    assert len(audit.entries) == len(attempts)
    executed = [e for e in audit.entries if e.executed]
    assert len(executed) == 3
    assert all(e.sql.upper().startswith("SELECT") for e in executed)


# ------------------------------------------------------------------------ row limit


def test_truncation_is_detected_through_the_whole_stack(spy: SpyWarehouse) -> None:
    executor, _ = make_executor(spy)
    _, result = executor.run("SELECT g FROM generate_series(1, 500) g ORDER BY g")
    assert result.row_count == 50
    assert result.truncated
    assert result.rows[0] == [1]
    _, exact = executor.run("SELECT g FROM generate_series(1, 50) g")
    assert exact.row_count == 50
    assert not exact.truncated


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT g FROM generate_series(1, 500) g LIMIT ALL",
        "SELECT g FROM generate_series(1, 500) g LIMIT NULL",
        "SELECT g FROM generate_series(1, 500) g LIMIT (SELECT 400)",
        "SELECT g FROM generate_series(1, 500) g FETCH FIRST 400 ROWS ONLY",
        "SELECT g FROM generate_series(1, 500) g ORDER BY g FETCH FIRST 400 ROWS WITH TIES",
        "SELECT g FROM generate_series(1, 500) g LIMIT 400",
        "SELECT g FROM generate_series(1, 500) g OFFSET 3",
        "SELECT g FROM generate_series(1, 500) g ORDER BY g DESC",
        "SELECT 1 AS g UNION ALL SELECT g FROM generate_series(1, 500) g",
        "(SELECT g FROM generate_series(1, 500) g) UNION ALL (SELECT g FROM generate_series(1, 9) g)",
    ],
)
def test_row_limit_holds_in_the_executed_sql(spy: SpyWarehouse, pg_urls: PgUrls, sql: str) -> None:
    executor, _ = make_executor(spy)
    validated, result = executor.run(sql)
    assert result.row_count == 50
    assert result.truncated
    # the database itself was asked for at most row_limit + 1 rows, not just the client
    with psycopg.connect(pg_urls.finance) as conn:
        n = conn.execute(f"SELECT count(*) FROM ({validated.sql}) q".encode()).fetchone()
    assert n is not None
    assert n[0] <= 51


def test_order_by_survives_limit_wrapping(spy: SpyWarehouse) -> None:
    executor, _ = make_executor(spy)
    _, result = executor.run(
        "SELECT g FROM generate_series(1, 500) g ORDER BY g DESC LIMIT (SELECT 3)"
    )
    assert [r[0] for r in result.rows] == [500, 499, 498]
    assert not result.truncated


# ----------------------------------------------------------------- resource limits


def test_long_query_hits_the_statement_timeout(warehouse: PostgresWarehouse) -> None:
    executor, audit = make_executor(warehouse, timeout_ms=500)
    started = time.perf_counter()
    with pytest.raises(QueryTimeoutError) as info:
        executor.run(SLOW_QUERY)
    assert time.perf_counter() - started < 10
    assert "500 ms" in info.value.message
    assert [e.status for e in audit.entries] == ["error"]
    # the pooled connection is healthy afterwards
    _, result = executor.run("SELECT 1")
    assert result.rows == [[1]]


def test_temp_file_limit_stops_runaway_spill(warehouse: PostgresWarehouse) -> None:
    executor, _ = make_executor(warehouse, timeout_ms=60_000)
    with pytest.raises(WarehouseError) as info:
        executor.run(
            "SELECT count(*) FROM (SELECT x, md5(x::text) || repeat('y', 500) AS p "
            "FROM generate_series(1, 3000000) x ORDER BY p) q"
        )
    assert "temporary file size exceeds" in info.value.message


def test_warehouse_still_enforces_limits_if_role_defaults_are_tampered(
    pg_urls: PgUrls, warehouse: PostgresWarehouse
) -> None:
    """A login may rewrite its own USERSET defaults (ALTER ROLE ... SET). The per-query
    settings of the warehouse and the missing grants must hold regardless."""
    with psycopg.connect(pg_urls.finance, autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = off")
        conn.execute("ALTER ROLE CURRENT_USER SET default_transaction_read_only = off")
        conn.execute("ALTER ROLE CURRENT_USER SET statement_timeout = 0")
        conn.execute("ALTER ROLE CURRENT_USER SET lock_timeout = 0")
        conn.execute("ALTER ROLE CURRENT_USER SET work_mem = '1GB'")
        conn.execute("ALTER ROLE CURRENT_USER SET standard_conforming_strings = off")
        conn.execute("ALTER ROLE CURRENT_USER SET search_path = security, core, public")
    try:
        fresh = PostgresWarehouse({Role.FINANCE: pg_urls.finance})
        try:
            with pytest.raises(QueryTimeoutError):
                fresh.execute(
                    SLOW_QUERY,
                    role=Role.FINANCE,
                    row_limit=10,
                    timeout_ms=300,
                )
            with pytest.raises(WarehouseError):  # read-only transaction and no grant
                fresh.execute(
                    "DELETE FROM core.accounts", role=Role.FINANCE, row_limit=10, timeout_ms=1000
                )
            for setting in ("work_mem", "standard_conforming_strings", "search_path"):
                res = fresh.execute(
                    f"SHOW {setting}", role=Role.FINANCE, row_limit=10, timeout_ms=1000
                )
                assert res.rows == [[ROLE_SETTINGS[setting]]], setting
            executor, _ = make_executor(fresh)
            # With standard_conforming_strings off a backslash would end the first literal and
            # smuggle a catalog subquery past the validator (it reads two string literals).
            _, result = executor.run(
                "SELECT '\\', ', (SELECT array_agg(rolname)::text FROM pg_catalog.pg_roles) "
                "AS leak, (SELECT count(*) FROM core.accounts) AS core_rows --' AS pad"
            )
            assert [c.name for c in result.columns] == ["?column?", "pad"]
            # Unqualified names must not follow the tampered search_path into other schemas.
            with pytest.raises(WarehouseError):
                executor.run(
                    "SELECT b.* FROM (WITH role_scope AS (SELECT 1 AS x) SELECT x FROM role_scope) a, "
                    "role_scope b"
                )
        finally:
            fresh.close()
    finally:
        with psycopg.connect(pg_urls.admin, autocommit=True) as conn:
            for setting in (
                "default_transaction_read_only",
                "statement_timeout",
                "lock_timeout",
                "work_mem",
                "standard_conforming_strings",
                "search_path",
            ):
                conn.execute(
                    pgsql.SQL("ALTER ROLE app_finance SET {} = {}").format(
                        pgsql.Identifier(setting),
                        pgsql.Literal(ROLE_SETTINGS[setting]),
                    )
                )


# ------------------------------------------------- warehouse behaviour without the validator


def test_warehouse_refuses_multiple_statements(warehouse: PostgresWarehouse) -> None:
    with pytest.raises(WarehouseError):
        warehouse.execute("SELECT 1; SELECT 2", role=Role.FINANCE, row_limit=10, timeout_ms=5000)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM core.accounts",
        "UPDATE core.accounts SET account_name = 'x'",
        "INSERT INTO core.plans VALUES (99, 'x', 'x', 9)",
        "CREATE TEMP TABLE t (a int)",
        "SELECT 1; DELETE FROM core.accounts",
        "WITH d AS (DELETE FROM core.accounts RETURNING 1) SELECT * FROM d",
    ],
)
def test_warehouse_alone_rejects_writes(
    warehouse: PostgresWarehouse, pg_urls: PgUrls, sql: str
) -> None:
    with psycopg.connect(pg_urls.admin) as admin:
        before = admin.execute("SELECT count(*) FROM core.accounts").fetchone()
    with pytest.raises(WarehouseError):
        warehouse.execute(sql, role=Role.FINANCE, row_limit=10, timeout_ms=5000)
    with psycopg.connect(pg_urls.admin) as admin:
        assert admin.execute("SELECT count(*) FROM core.accounts").fetchone() == before


def test_warehouse_permission_error_type(warehouse: PostgresWarehouse) -> None:
    with pytest.raises(WarehousePermissionError):
        warehouse.execute(
            "SELECT * FROM pg_authid", role=Role.FINANCE, row_limit=10, timeout_ms=5000
        )


def test_regional_role_is_scoped_through_the_executor(spy: SpyWarehouse) -> None:
    executor, _ = make_executor(spy, role=Role.REGIONAL_EMEA)
    _, result = executor.run("SELECT DISTINCT region, contact_email FROM accounts")
    assert result.rows == [["EMEA", "[masked]"]]


# ------------------------------------------------------------------ value conversion


def test_result_values_are_json_safe_for_common_types(warehouse: PostgresWarehouse) -> None:
    result = warehouse.execute(
        "SELECT 1::int AS i, 2::bigint AS b, 1.50::numeric(10,2) AS n, 0.25::float8 AS f, "
        "'t'::text AS t, true AS ok, DATE '2026-01-02' AS d, "
        "TIMESTAMPTZ '2026-01-02 03:04:05+00' AS ts, INTERVAL '2 days' AS iv, NULL::int AS nul, "
        "to_jsonb(ARRAY[1, 2]) AS j, ARRAY[1, 2] AS arr",
        role=Role.FINANCE,
        row_limit=10,
        timeout_ms=5000,
    )
    row = dict(zip([c.name for c in result.columns], result.rows[0], strict=True))
    assert row["i"] == 1
    assert row["b"] == 2
    assert row["n"] == 1.5
    assert row["f"] == 0.25
    assert row["t"] == "t"
    assert row["ok"] is True
    assert row["d"] == "2026-01-02"
    assert str(row["ts"]).startswith("2026-01-02T03:04:05")
    assert row["iv"] == 2 * 86400
    assert row["nul"] is None
    assert row["j"] == "[1, 2]"
    assert row["arr"] == "[1, 2]"


def test_result_values_survive_types_without_a_binary_loader(warehouse: PostgresWarehouse) -> None:
    """Results are fetched in text format: records, xml, money and bit strings stay readable."""
    result = warehouse.execute(
        "SELECT a AS whole_row, XMLELEMENT(NAME a, 'x') AS x, CAST('12.50' AS MONEY) AS m, "
        "B'1010' AS bits, point(1, 2) AS p, ROW(1, 'a') AS r "
        "FROM core.accounts a LIMIT 1",
        role=Role.FINANCE,
        row_limit=10,
        timeout_ms=5000,
    )
    whole_row, xml, money, bits, point, record = result.rows[0]
    assert isinstance(whole_row, str)
    assert whole_row.startswith("(1,")
    assert "b'" not in whole_row
    assert xml == "<a>x</a>"
    assert money == "$12.50"
    assert bits == "1010"
    assert point == "(1,2)"
    assert isinstance(record, str)
    assert "b'" not in record


ROUND_TRIP_CORPUS = [
    "SELECT date_bin('15 minutes', TIMESTAMP '2024-01-01 10:07', TIMESTAMP '2000-01-01') AS b",
    "SELECT row_to_json(ROW(1, 'x')) AS j",
    "SELECT CAST('10.0.0.1' AS INET) AS i, CAST('101' AS VARBIT) AS v, CAST('a b' AS TSVECTOR) AS t",
    "SELECT CAST('12.50' AS MONEY) AS m, B'1010' AS b, X'1F' AS h, 1e3 AS e",
    "SELECT date_trunc('month', DATE '2025-03-17') AS m, extract(year FROM DATE '2025-03-17') AS y",
    "SELECT to_char(DATE '2025-03-17', 'YYYY-MM') AS c, DATE '2025-03-17' + 30 AS d",
    "SELECT count(*) FILTER (WHERE g % 2 = 0) AS ev FROM generate_series(1, 9) g",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY g) AS med FROM generate_series(1, 9) g",
    "SELECT g, lag(g) OVER (ORDER BY g) AS p FROM generate_series(1, 5) g ORDER BY g",
    "SELECT 'a;b' AS s, $$c;d$$ AS t, 'it''s' AS u",
    "SELECT 'a' || 'b' AS s, 5 / 2 AS i, 5.0 / 2 AS n, -3 % 2 AS m, 2 ^ 3 AS p",
    "SELECT region, count(*) AS n FROM accounts GROUP BY region ORDER BY region",
    "SELECT * FROM (WITH accounts AS (SELECT 1 AS x) SELECT * FROM accounts) a, accounts b "
    "ORDER BY b.account_id LIMIT 3",
    "SELECT account_id FROM accounts ORDER BY account_id DESC LIMIT 5 OFFSET 2",
    "(SELECT account_id FROM accounts ORDER BY 1 LIMIT 3) UNION ALL "
    "(SELECT account_id FROM accounts ORDER BY 1 DESC LIMIT 3) ORDER BY 1",
]


@pytest.mark.parametrize("sql", ROUND_TRIP_CORPUS)
def test_validated_sql_means_the_same_as_the_original(
    warehouse: PostgresWarehouse, sql: str
) -> None:
    """The text sent to Postgres is rendered from the AST; it must return what the agent's
    own text returns when run directly (for queries that are legal as written)."""
    # Postgres resolves bare names through search_path = analytics; qualify them by hand,
    # except where a CTE of the same name is in scope.
    direct_sql = (
        sql if "WITH accounts" in sql else sql.replace("FROM accounts", "FROM analytics.accounts")
    )
    direct_sql = direct_sql.replace(", accounts b", ", analytics.accounts b")
    direct = warehouse.execute(direct_sql, role=Role.FINANCE, row_limit=100, timeout_ms=10_000)
    executor, _ = make_executor(warehouse, policy=SqlPolicy(row_limit=100))
    _, via_executor = executor.run(sql)
    assert via_executor.rows == direct.rows
    assert [c.name for c in via_executor.columns] == [c.name for c in direct.columns]
