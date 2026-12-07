"""sqlglot-based gate: a query runs only if it is a single read-only SELECT.

This is one of three independent layers (validator, read-only transaction,
SELECT-only database role). Each must hold on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.expressions.core import Expression

FORBIDDEN_NODES: tuple[type[Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Set,
    exp.Copy,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Into,
    exp.Lock,
    exp.Grant,
)

DENIED_FUNCTIONS = frozenset(
    {
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_advisory_lock",
        "pg_advisory_xact_lock",
        "pg_notify",
        "set_config",
        "current_setting",
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "lo_import",
        "lo_export",
        "lo_get",
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "table_to_xml",
        "cursor_to_xml",
        "database_to_xml",
        "schema_to_xml",
        "txid_current",
        "nextval",
        "setval",
    }
)


class UnsafeQueryError(ValueError):
    """The query was rejected before execution. The message is shown to the agent."""


@dataclass(frozen=True)
class SqlPolicy:
    dialect: str = "postgres"
    allowed_schemas: frozenset[str] = frozenset({"analytics", "raw"})
    default_schema: str = "analytics"
    row_limit: int = 1000


@dataclass(frozen=True)
class ValidatedQuery:
    original_sql: str
    sql: str  # canonical SQL that is actually executed (row limit applied)
    tables: list[str] = field(default_factory=list)
    limit_applied: bool = False


def validate_sql(sql: str, policy: SqlPolicy) -> ValidatedQuery:
    if not sql or not sql.strip():
        raise UnsafeQueryError("empty query")
    try:
        trees = sqlglot.parse(sql, dialect=policy.dialect)
    except SqlglotError as exc:
        raise UnsafeQueryError(f"could not parse SQL: {_short(exc)}") from exc
    statements = [t for t in trees if t is not None]
    if len(statements) != 1 or len(trees) != 1:
        raise UnsafeQueryError("exactly one statement is allowed")
    root = statements[0]
    if not isinstance(root, (exp.Select, exp.SetOperation)):
        raise UnsafeQueryError(f"only SELECT queries are allowed (got {root.key.upper()})")
    for node in root.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise UnsafeQueryError(f"{node.key.upper()} is not allowed; queries must be read-only")
    for func in root.find_all(exp.Func):
        name = (func.name if isinstance(func, exp.Anonymous) else func.sql_name()).lower()
        if name in DENIED_FUNCTIONS:
            raise UnsafeQueryError(f"function {name}() is not allowed")
    tables = _referenced_tables(root, policy)
    limited, applied = _apply_row_limit(root, policy.row_limit)
    return ValidatedQuery(
        original_sql=sql,
        sql=limited.sql(dialect=policy.dialect),
        tables=tables,
        limit_applied=applied,
    )


def _referenced_tables(root: Expression, policy: SqlPolicy) -> list[str]:
    cte_names = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    found: list[str] = []
    for table in root.find_all(exp.Table):
        if not table.name:
            continue  # table-valued function such as generate_series; functions are checked above
        name = table.name.lower()
        schema = (table.db or "").lower()
        if not schema and name in cte_names:
            continue
        if table.catalog:
            raise UnsafeQueryError("cross-database references are not allowed")
        schema = schema or policy.default_schema
        if schema not in policy.allowed_schemas:
            allowed = ", ".join(sorted(policy.allowed_schemas))
            raise UnsafeQueryError(
                f"table {schema}.{name} is outside the allowed schemas ({allowed})"
            )
        qualified = f"{schema}.{name}"
        if qualified not in found:
            found.append(qualified)
    return found


def _apply_row_limit(root: Expression, row_limit: int) -> tuple[Expression, bool]:
    assert isinstance(root, exp.Query)
    lim = root.args.get("limit")
    if (
        isinstance(lim, exp.Limit)
        and lim.expression is not None
        and lim.expression.is_int
        and int(lim.expression.name) <= row_limit
    ):
        return root, False
    # +1 lets the executor detect truncation without scanning the full result.
    return root.limit(row_limit + 1, copy=True), True


def _short(exc: Exception) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:300] if text else exc.__class__.__name__
