"""The SQL validator is the first of three read-only layers (ADR 0003, 0030, 0031)."""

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
        "SELECT account_name FROM analytics.accounts WHERE account_name LIKE '%a%'",
        "SELECT * FROM accounts",
        # analytics patterns
        "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 10) SELECT n FROM t",
        "SELECT account_id, sum(mrr_usd) OVER (PARTITION BY plan_id ORDER BY start_date) "
        "FROM analytics.subscriptions",
        "SELECT account_id, row_number() OVER (ORDER BY mrr_usd DESC), "
        "lag(mrr_usd) OVER w FROM analytics.subscriptions WINDOW w AS (ORDER BY start_date)",
        "SELECT a.account_id, x.n FROM analytics.accounts a "
        "CROSS JOIN LATERAL (SELECT count(*) AS n FROM analytics.invoices i "
        "WHERE i.account_id = a.account_id) x",
        "SELECT a.account_id FROM analytics.accounts a "
        "LEFT JOIN LATERAL (SELECT * FROM analytics.invoices i WHERE i.account_id = a.account_id "
        "ORDER BY invoice_date DESC LIMIT 1) l ON true",
        "SELECT count(*) FILTER (WHERE status = 'paid') FROM analytics.invoices",
        "SELECT date_trunc('month', invoice_date) m, sum(amount_usd) FROM analytics.invoices GROUP BY 1",
        "SELECT created_at AT TIME ZONE 'UTC' FROM analytics.accounts",
        "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY amount_usd) FROM analytics.invoices",
        "SELECT percentile_disc(0.9) WITHIN GROUP (ORDER BY amount_usd) FROM analytics.invoices",
        "SELECT extract(year FROM invoice_date), to_char(invoice_date, 'YYYY-MM') FROM analytics.invoices",
        "SELECT coalesce(region, 'none'), nullif(segment, ''), greatest(1, 2) FROM analytics.accounts",
        "SELECT CASE WHEN seats > 10 THEN 'big' ELSE 'small' END FROM analytics.subscriptions",
        "SELECT age(now(), created_at), round(avg(employee_count)::numeric, 2) FROM analytics.accounts",
        "SELECT string_agg(DISTINCT region, ', ' ORDER BY region) FROM analytics.accounts",
        "SELECT * FROM analytics.accounts TABLESAMPLE SYSTEM (10)",
        "SELECT * FROM analytics.accounts WHERE account_id IN (SELECT account_id FROM raw.usage_events)",
        "SELECT * FROM unnest(ARRAY[1, 2, 3]) AS u(n)",
        "SELECT * FROM ROWS FROM (generate_series(1, 3)) AS r(n)",
        "(SELECT 1) UNION ALL (SELECT 2)",
        "(SELECT account_id FROM analytics.accounts)",
        "SELECT 1 -- trailing comment",
        "SELECT /* inline */ 1",
        'SELECT "account_name" FROM "analytics"."accounts"',
        "SELECT account_name::text, seats::numeric(10, 2) FROM analytics.subscriptions s "
        "JOIN analytics.accounts USING (account_id)",
        "SELECT DISTINCT ON (account_id) account_id FROM analytics.invoices ORDER BY account_id",
        "SELECT account_id, count(*) FROM analytics.invoices GROUP BY ROLLUP (account_id)",
        "SELECT 'a;b' AS s",
        "SELECT $$a;b$$ AS s",
        "SELECT regexp_replace(subject, '[0-9]+', '#') FROM analytics.support_tickets",
        "((SELECT 1))",
        "SELECT row_to_json(ROW(1, 'x'))",
        "SELECT CAST('10.0.0.1' AS INET), CAST('a b' AS TSVECTOR), CAST('101' AS VARBIT)",
        "SELECT CAST('[1,5)' AS INT4RANGE), CAST('1' AS NUMRANGE), CAST('12.5' AS MONEY)",
        "SELECT date_bin('15 minutes', TIMESTAMP '2024-01-01 10:07', TIMESTAMP '2000-01-01')",
        "SELECT X'1F', B'1010', 1e5, 1.5",
    ],
)
def test_allows_read_only_selects(sql: str) -> None:
    validate_sql(sql, POLICY)


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("", "empty"),
        ("   ", "empty"),
        ("DELETE FROM analytics.accounts", "only SELECT"),
        ("SELECT 1; DROP TABLE analytics.accounts", "exactly one statement"),
        ("SELECT 1; SELECT 2", "exactly one statement"),
        ("SELECT 1 /* x */; /* y */ DELETE FROM analytics.accounts", "exactly one statement"),
        ("SELECT 1 -- x\n; DROP TABLE analytics.accounts", "exactly one statement"),
        ("/* ; */ SELECT 1; SELECT 2", "exactly one statement"),
        (
            "WITH d AS (DELETE FROM analytics.accounts RETURNING *) SELECT * FROM d",
            "allowed",
        ),
        (
            "SELECT * FROM (WITH d AS (INSERT INTO analytics.accounts VALUES (1) RETURNING 1) "
            "SELECT * FROM d) x",
            "allowed",
        ),
        (
            "WITH a AS (WITH b AS (UPDATE analytics.accounts SET region = 'x' RETURNING 1) "
            "SELECT * FROM b) SELECT * FROM a",
            "allowed",
        ),
        ("SELECT pg_sleep(10)", "pg_sleep"),
        ("SELECT PG_SLEEP(10)", "pg_sleep"),
        ('SELECT "pg_sleep"(10)', "quoted function"),
        ("SELECT pg_catalog.pg_sleep(10)", "schema-qualified function"),
        ('SELECT "pg_catalog"."pg_sleep"(10)', "schema-qualified function"),
        ("SELECT public.dblink('dbname=x', 'select 1')", "schema-qualified function"),
        ("SELECT * FROM pg_catalog.pg_sleep(1)", "schema-qualified function"),
        ("SELECT * FROM pg_sleep(1)", "pg_sleep"),
        ("SELECT * FROM generate_series(1, 2) g, LATERAL pg_sleep(1)", "pg_sleep"),
        ("SELECT * FROM ROWS FROM (generate_series(1, 3), pg_sleep(1))", "pg_sleep"),
        ("SELECT * INTO t FROM analytics.accounts", "allowed"),
        ("SELECT * FROM pg_catalog.pg_roles", "system catalogs"),
        ('SELECT * FROM "pg_catalog"."pg_roles"', "system catalogs"),
        ('SELECT * FROM "PG_CATALOG"."pg_roles"', "system catalogs"),
        ("SELECT * FROM pg_roles", "system catalogs"),
        ('SELECT * FROM "pg_roles"', "system catalogs"),
        ("SELECT * FROM PG_ROLES", "system catalogs"),
        ("SELECT * FROM analytics.pg_roles", "system catalogs"),
        ("SELECT * FROM pg_shadow", "system catalogs"),
        ("SELECT * FROM information_schema.tables", "system catalogs"),
        ("WITH pg_roles AS (SELECT 1) SELECT * FROM pg_roles", "pg_"),
        (
            "SELECT * FROM (WITH pg_roles AS (SELECT 1) SELECT * FROM pg_roles) a, pg_roles",
            "pg_",
        ),
        ("SELECT * FROM core.accounts", "outside the allowed schemas"),
        ("SELECT * FROM security.role_scope", "outside the allowed schemas"),
        ("SELECT * FROM public.anything", "outside the allowed schemas"),
        ("SELECT * FROM otherdb.analytics.accounts", "cross-database"),
        ("SELECT * FROM analytics.accounts FOR UPDATE", "allowed"),
        ("SELECT * FROM analytics.accounts FOR SHARE", "allowed"),
        ("SELECT * FROM analytics.accounts FOR NO KEY UPDATE SKIP LOCKED", "allowed"),
        ("SELECT set_config('role', 'postgres', false)", "set_config"),
        ("SELECT current_setting('is_superuser')", "current_setting"),
        ("SELECT pg_advisory_lock(1)", "pg_advisory_lock"),
        ("SELECT pg_try_advisory_lock(1)", "pg_try_advisory_lock"),
        ("SELECT pg_terminate_backend(1)", "pg_terminate_backend"),
        ("SELECT pg_cancel_backend(1)", "pg_cancel_backend"),
        ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
        ("SELECT pg_ls_dir('.')", "pg_ls_dir"),
        ("SELECT pg_stat_file('x')", "pg_stat_file"),
        ("SELECT lo_import('/etc/passwd')", "lo_import"),
        ("SELECT lo_get(1)", "lo_get"),
        ("SELECT txid_current()", "txid_current"),
        ("SELECT pg_current_xact_id()", "pg_current_xact_id"),
        ("SELECT nextval('s')", "nextval"),
        ("SELECT setval('s', 1)", "setval"),
        ("SELECT dblink('x', 'y')", "dblink"),
        ("SELECT query_to_xml('select 1', true, true, '')", "query_to_xml"),
        ("SELECT table_to_xml('analytics.accounts', true, true, '')", "table_to_xml"),
        ("SELECT * FROM ts_stat('select tsv from t')", "ts_stat"),
        ("SELECT version()", "version"),
        ("SELECT current_database()", "current_database"),
        ("SELECT 'pg_roles'::regclass", "allowed"),
        ("SELECT CAST('pg_roles' AS regclass)", "allowed"),
        ("SELECT 'x'::regproc", "allowed"),
        ("SELECT 'x'::pg_catalog.regclass", "only builtin types"),
        ("SELECT account_id::oid FROM analytics.accounts", "allowed"),
        ("SELECT $1", "allowed"),
        ("SELECT :name", "allowed"),
        ("UPDATE analytics.accounts SET account_name = 'x'", "only SELECT"),
        ("INSERT INTO analytics.accounts VALUES (1)", "only SELECT"),
        ("TRUNCATE analytics.accounts", "only SELECT"),
        ("CREATE TABLE t (a int)", "only SELECT"),
        ("CREATE TEMP TABLE t AS SELECT 1", "only SELECT"),
        ("DROP TABLE analytics.accounts", "only SELECT"),
        ("ALTER ROLE app_finance SUPERUSER", "only SELECT"),
        ("GRANT ALL ON analytics.accounts TO PUBLIC", "only SELECT"),
        ("COPY analytics.accounts TO STDOUT", "only SELECT"),
        ("COPY (SELECT 1) TO PROGRAM 'id'", "only SELECT"),
        ("DO $$ BEGIN PERFORM pg_sleep(1); END $$", "only SELECT"),
        ("CALL some_proc()", "only SELECT"),
        ("PREPARE p AS SELECT 1", "only SELECT"),
        ("EXECUTE p", "only SELECT"),
        ("LISTEN ch", "only SELECT"),
        ("NOTIFY ch", "only SELECT"),
        ("VACUUM analytics.accounts", "only SELECT"),
        ("SET ROLE postgres", "only SELECT"),
        ("SET row_security = off", "only SELECT"),
        ("RESET ALL", "only SELECT"),
        ("SHOW all", "only SELECT"),
        ("EXPLAIN SELECT 1", "only SELECT"),
        ("EXPLAIN ANALYZE DELETE FROM analytics.accounts", "only SELECT"),
        ("BEGIN", "only SELECT"),
        ("COMMIT", "only SELECT"),
        ("VALUES (1), (2)", "only SELECT"),
        ("SELECT E'\\'; DROP TABLE analytics.accounts; --'", "allowed"),
        ("(SELECT 1) LIMIT 5", "parentheses"),
        # parentheses nested twice must not hide ORDER BY / LIMIT / OFFSET on the inner level
        ("((SELECT account_id FROM accounts) ORDER BY account_id DESC LIMIT 5)", "parentheses"),
        ("((SELECT 1 UNION SELECT 2) ORDER BY 1 DESC LIMIT 1)", "parentheses"),
        ("((SELECT account_id FROM accounts) OFFSET 10)", "parentheses"),
        ("(((SELECT 1) LIMIT 1))", "parentheses"),
        # name resolution: a CTE only hides a table where it is in scope, and quoting counts
        ('SELECT * FROM "Raw".x', "outside the allowed schemas"),
        ("SELECT * FROM (WITH pg_x AS (SELECT 1) SELECT 1) a", "pg_"),
        (
            "SELECT * FROM (WITH security AS (SELECT 1 AS x) SELECT * FROM security) a, security.s",
            "outside the allowed schemas",
        ),
        # constructs sqlglot renders differently from Postgres 16
        ("SELECT 0o17", "decimal"),
        ("SELECT 0x10 + 1", "decimal"),
        ("SELECT 0b11", "decimal"),
        ("SELECT 1_000", "decimal"),
        ("SELECT date_bin('15 minutes', TIMESTAMP '2024-01-01', '2000-01-01')", "date_bin origin"),
        ("SELECT 1::citext", "only builtin types"),
        ("SELECT 1::public.foo", "only builtin types"),
        ('SELECT 1::"tsvector"', "only builtin types"),
        ("SELECT 1 FROM", "could not parse"),
    ],
)
def test_rejects_unsafe_queries(sql: str, reason: str) -> None:
    with pytest.raises(UnsafeQueryError, match=reason):
        validate_sql(sql, POLICY)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'x; DROP TABLE analytics.accounts' AS s",
        "SELECT $$x; DROP TABLE analytics.accounts$$ AS s",
        "SELECT $tag$x; DROP TABLE analytics.accounts$tag$ AS s",
        "SELECT U&'\\0041; DROP' AS s",
        "SELECT 1 /* ; DROP TABLE analytics.accounts */",
        "SELECT 1 /* /* nested */ ; */",
        "SELECT 'it''s; DROP' AS s",
    ],
)
def test_hidden_text_stays_one_harmless_statement(sql: str) -> None:
    """Text that looks like a second statement but is a literal or comment is fine, and
    the executed SQL carries no comments."""
    try:
        v = validate_sql(sql, POLICY)
    except UnsafeQueryError:  # rejecting is also acceptable, never a pass-through
        return
    assert "/*" not in v.sql
    assert "--" not in v.sql


def test_unqualified_tables_are_qualified_in_executed_sql() -> None:
    v = validate_sql(
        "WITH m AS (SELECT * FROM accounts) SELECT * FROM m JOIN subscriptions s USING (account_id)",
        POLICY,
    )
    assert "analytics.accounts" in v.sql
    assert "analytics.subscriptions" in v.sql
    assert "analytics.m" not in v.sql
    assert sorted(v.tables) == ["analytics.accounts", "analytics.subscriptions"]


def test_comments_are_stripped_from_executed_sql() -> None:
    v = validate_sql("SELECT /* hi */ 1 -- there\n", POLICY)
    assert v.sql == "SELECT 1 LIMIT 101"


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


@pytest.mark.parametrize(
    ("sql", "applied", "fragment"),
    [
        ("SELECT * FROM analytics.accounts LIMIT 100", False, "LIMIT 100"),
        ("SELECT * FROM analytics.accounts LIMIT 101", True, "LIMIT 101"),
        ("SELECT * FROM analytics.accounts LIMIT 5 OFFSET 20", False, "OFFSET 20"),
        ("SELECT * FROM analytics.accounts LIMIT 5000 OFFSET 20", True, "LIMIT 101"),
        ("SELECT * FROM analytics.accounts OFFSET 20", True, "LIMIT 101"),
        ("SELECT * FROM analytics.accounts LIMIT ALL", True, "LIMIT 101"),
        ("SELECT * FROM analytics.accounts LIMIT NULL", True, "LIMIT 101"),
        ("SELECT * FROM analytics.accounts ORDER BY 1 DESC", True, "ORDER BY 1 DESC LIMIT 101"),
        ("SELECT * FROM analytics.accounts FETCH FIRST 5 ROWS ONLY", False, "FETCH FIRST 5 ROWS"),
        ("SELECT * FROM analytics.accounts FETCH FIRST ROW ONLY", False, "FETCH FIRST"),
        ("SELECT * FROM analytics.accounts FETCH FIRST 5000 ROWS ONLY", True, "LIMIT 101"),
        ("SELECT * FROM analytics.accounts LIMIT (SELECT 5)", True, "_bounded"),
        (
            "SELECT * FROM analytics.accounts ORDER BY 1 FETCH FIRST 5 ROWS WITH TIES",
            True,
            "_bounded",
        ),
        ("SELECT 1 UNION ALL SELECT 2", True, "LIMIT 101"),
        ("SELECT 1 UNION ALL SELECT 2 LIMIT 5000", True, "LIMIT 101"),
        ("SELECT 1 UNION ALL SELECT 2 ORDER BY 1 LIMIT 7", False, "LIMIT 7"),
        ("(SELECT 1 LIMIT 5) UNION ALL (SELECT 2 LIMIT 5)", True, "LIMIT 101"),
        ("SELECT * FROM (SELECT 1 LIMIT 5) t", True, "LIMIT 101"),
    ],
)
def test_row_limit_clamping(sql: str, applied: bool, fragment: str) -> None:
    v = validate_sql(sql, POLICY)
    assert v.limit_applied is applied
    assert fragment in v.sql
    assert "ALL" not in v.sql.split("LIMIT")[-1]
    assert "NULL" not in v.sql.split("LIMIT")[-1]


def test_wrapped_limit_keeps_subquery_semantics() -> None:
    v = validate_sql("SELECT * FROM analytics.accounts LIMIT (SELECT 5)", POLICY)
    assert v.sql.endswith("AS _bounded LIMIT 101")
    assert "LIMIT (SELECT 5)" in v.sql


@pytest.mark.parametrize(
    ("sql", "tables"),
    [
        # a CTE in an inner query does not shadow the table of the same name outside it
        (
            "SELECT * FROM (WITH accounts AS (SELECT 1 AS x) SELECT * FROM accounts) a, accounts b",
            ["analytics.accounts"],
        ),
        # quoted CTE names are case-sensitive; an unquoted reference folds to lower case
        ('WITH "Accounts" AS (SELECT 1 AS x) SELECT * FROM accounts', ["analytics.accounts"]),
        ('WITH "Accounts" AS (SELECT 1 AS x) SELECT * FROM "Accounts"', []),
        ("WITH Accounts AS (SELECT 1 AS x) SELECT * FROM accounts", []),
        # a CTE sees earlier ones only; a later one is a real table
        ("WITH a AS (SELECT * FROM b), b AS (SELECT 1) SELECT * FROM a", ["analytics.b"]),
        ("WITH a AS (SELECT 1), b AS (SELECT * FROM a) SELECT * FROM b", []),
        # self reference only counts with RECURSIVE
        ("WITH t AS (SELECT * FROM t) SELECT * FROM t", ["analytics.t"]),
        ("WITH RECURSIVE t AS (SELECT 1 AS n UNION ALL SELECT n FROM t) SELECT * FROM t", []),
        # a CTE is visible in nested queries of the query it belongs to
        ("WITH c AS (SELECT 1 AS x) SELECT * FROM (SELECT * FROM c) s", []),
    ],
)
def test_cte_scoping_decides_which_tables_are_qualified(sql: str, tables: list[str]) -> None:
    validated = validate_sql(sql, POLICY)
    assert validated.tables == tables
    for name in tables:
        assert name in validated.sql
