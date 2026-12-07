"""sqlglot-based gate: a query runs only if it is a single read-only SELECT.

This is one of three independent layers (validator, read-only transaction,
SELECT-only database role). Each must hold on its own. See ADR 0030 and 0031.

What reaches the database is not the model's text: it is the canonical SQL rendered from
the validated AST (comments stripped, every table schema-qualified, row limit clamped),
and that rendering is parsed and checked again before it is returned.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.expressions.core import Expression
from sqlglot.tokenizer_core import TokenType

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
    exp.Placeholder,  # $1, :name, %s, ? - nothing is ever bound
    exp.Parameter,
    exp.ObjectIdentifier,  # ::regclass, ::regproc, ::oid ... turn text into catalog objects
    exp.ByteString,  # E'..' strings: backslash escapes could desync our parser from Postgres
)

# Functions rejected by name even when sqlglot knows them as a typed function.
# (Functions sqlglot does not know are governed by the allow-list below.)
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
        "ts_stat",
        "txid_current",
        "nextval",
        "setval",
        "version",
        "current_database",
        "current_catalog",
        "current_schemas",
        "current_version",
    }
)
DENIED_FUNCTION_PREFIXES = ("pg_", "lo_", "txid_", "dblink", "xact_", "pgp_")

# Functions sqlglot has no typed node for. A call to anything else that sqlglot does not
# know (ts_stat, query_to_xml, a user-defined function ...) is rejected. Typed functions
# (count, sum, date_trunc, percentile_cont, extract, coalesce, ...) are a closed set of
# pure builtins and need no entry here.
ALLOWED_FUNCTIONS = frozenset(
    {
        # set-returning / series
        "generate_series", "generate_subscripts", "unnest",
        # date and time
        "age", "date_bin", "date_part", "isfinite", "justify_days", "justify_hours",
        "justify_interval", "make_date", "make_interval", "make_time", "make_timestamp",
        "make_timestamptz", "timezone", "to_char", "to_date", "to_number", "to_timestamp",
        # strings
        "ascii", "bit_length", "btrim", "char_length", "character_length", "chr", "concat",
        "concat_ws", "format", "initcap", "left", "lpad", "ltrim", "md5", "octet_length",
        "overlay", "regexp_count", "regexp_instr", "regexp_like", "regexp_match",
        "regexp_matches", "regexp_replace", "regexp_split_to_array", "regexp_split_to_table",
        "regexp_substr", "repeat", "reverse", "right", "rpad", "rtrim", "split_part",
        "starts_with", "string_to_array", "string_to_table", "strpos", "translate",
        # numeric
        "abs", "cbrt", "ceil", "ceiling", "div", "exp", "floor", "gcd", "greatest", "lcm",
        "least", "ln", "log", "log10", "mod", "power", "random", "round", "sign", "sqrt",
        "trunc", "width_bucket",
        # aggregates, ordered-set and window functions
        "any_value", "array_agg", "avg", "bit_and", "bit_or", "bool_and", "bool_or", "corr",
        "count", "covar_pop", "covar_samp", "cume_dist", "dense_rank", "every", "first_value",
        "json_agg", "json_object_agg", "jsonb_agg", "jsonb_object_agg", "lag", "last_value",
        "lead", "max", "min", "mode", "nth_value", "ntile", "percent_rank", "percentile_cont",
        "percentile_disc", "rank", "regr_avgx", "regr_avgy", "regr_count", "regr_intercept",
        "regr_r2", "regr_slope", "row_number", "stddev", "stddev_pop", "stddev_samp",
        "string_agg", "sum", "var_pop", "var_samp", "variance",
        # arrays and json
        "array_append", "array_cat", "array_dims", "array_length", "array_lower",
        "array_position", "array_positions", "array_prepend", "array_remove", "array_to_string",
        "array_upper", "cardinality", "json_array_elements", "json_array_elements_text",
        "json_array_length", "json_build_array", "json_build_object", "json_each",
        "json_each_text", "json_extract_path", "json_extract_path_text", "json_object_keys",
        "json_typeof", "jsonb_array_elements", "jsonb_array_elements_text", "jsonb_array_length",
        "jsonb_build_array", "jsonb_build_object", "jsonb_each", "jsonb_each_text",
        "jsonb_extract_path", "jsonb_extract_path_text", "jsonb_object_keys", "jsonb_set",
        "jsonb_strip_nulls", "jsonb_typeof", "row_to_json", "to_json", "to_jsonb",
        # misc
        "coalesce", "nullif", "num_nonnulls", "num_nulls", "row",
    }
)  # fmt: skip

# Builtin types sqlglot has no typed node for: it reports them as unqualified user-defined
# types. These names resolve to pg_catalog types; anything else is rejected.
BUILTIN_TYPE_NAMES = frozenset(
    {
        "tsvector", "tsquery", "varbit", "cidr", "macaddr", "macaddr8", "box", "line", "lseg",
        "path", "polygon", "circle",
    }
)  # fmt: skip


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
    _reject_non_decimal_numbers(sql, policy)
    root = _parse_single(sql, policy)
    tables = _check(root, policy, qualify=True)
    limited, applied = _apply_row_limit(root, policy.row_limit)
    rendered = limited.sql(dialect=policy.dialect, comments=False)
    # Second pass over what will really be sent: parse it back and check it again.
    again = _parse_single(rendered, policy)
    if _check(again, policy, qualify=False) != tables:
        raise UnsafeQueryError("internal error: rendered query differs from the validated query")
    return ValidatedQuery(original_sql=sql, sql=rendered, tables=tables, limit_applied=applied)


def _reject_non_decimal_numbers(sql: str, policy: SqlPolicy) -> None:
    """Postgres 16 reads 0x1F, 0o17, 0b11 and 1_000 as integers; sqlglot does not.

    It turns them into bit strings or `0 AS o17`, so the rendered query would mean something
    else than what the agent wrote. Rejecting them keeps the text and its meaning aligned.
    """
    try:
        tokens = sqlglot.tokenize(sql, dialect=policy.dialect)
    except SqlglotError as exc:
        raise UnsafeQueryError(f"could not parse SQL: {_short(exc)}") from exc
    for i, tok in enumerate(tokens):
        prefixed = (
            tok.token_type in (TokenType.HEX_STRING, TokenType.BIT_STRING)
            and sql[tok.start : tok.start + 1] == "0"
        )
        glued = (
            tok.token_type == TokenType.NUMBER
            and i + 1 < len(tokens)
            and tokens[i + 1].token_type == TokenType.VAR
            and tokens[i + 1].start == tok.end + 1
        )
        if prefixed or glued:
            raise UnsafeQueryError(
                "hex, octal, binary and underscore integer literals are not supported; "
                "write the number in decimal"
            )


def _parse_single(sql: str, policy: SqlPolicy) -> exp.Query:
    try:
        trees = sqlglot.parse(sql, dialect=policy.dialect)
    except SqlglotError as exc:
        raise UnsafeQueryError(f"could not parse SQL: {_short(exc)}") from exc
    if len(trees) != 1 or trees[0] is None:
        raise UnsafeQueryError("exactly one statement is allowed")
    root = trees[0]
    while isinstance(root, exp.Subquery):
        # "(SELECT ...)" is fine, also nested; parentheses that carry their own clauses are
        # not unwrapped, at any level, or those clauses would be dropped silently.
        if any(root.args.get(k) for k in ("limit", "offset", "order", "locks", "with_")):
            raise UnsafeQueryError("remove the parentheses around the whole query")
        root = root.this
    if not isinstance(root, (exp.Select, exp.SetOperation)):
        raise UnsafeQueryError(f"only SELECT queries are allowed (got {root.key.upper()})")
    return root


def _check(root: exp.Query, policy: SqlPolicy, *, qualify: bool) -> list[str]:
    """Reject anything that is not a plain read; returns the qualified tables referenced.

    With `qualify`, unqualified table references are rewritten in place to the default schema.
    """
    for node in root.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise UnsafeQueryError(f"{node.key.upper()} is not allowed; queries must be read-only")
        if isinstance(node, exp.CTE) and not isinstance(node.this, exp.Query):
            raise UnsafeQueryError("only SELECT is allowed inside WITH")
        if isinstance(node, exp.DataType) and node.this == exp.DType.USERDEFINED:
            kind = node.args.get("kind")
            if not (
                isinstance(kind, exp.Identifier)
                and not kind.quoted
                and kind.name.lower() in BUILTIN_TYPE_NAMES
            ):
                raise UnsafeQueryError(
                    "only builtin types are allowed; this type is user-defined, "
                    "schema-qualified or not supported"
                )
        if isinstance(node, exp.DateBin) and isinstance(node.args.get("unit"), exp.Var):
            raise UnsafeQueryError(
                "date_bin origin must be typed, e.g. TIMESTAMP '2000-01-01', not a bare string"
            )
    _check_functions(root)
    return _check_tables(root, policy, qualify=qualify)


def _check_functions(root: exp.Query) -> None:
    for node in root.walk():
        if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
            raise UnsafeQueryError("schema-qualified function calls are not allowed")
        if isinstance(node, exp.Table) and isinstance(node.this, exp.Func) and node.db:
            raise UnsafeQueryError("schema-qualified function calls are not allowed")
        if not isinstance(node, exp.Func):
            continue
        if isinstance(node, exp.Anonymous):
            if isinstance(node.this, exp.Identifier):
                raise UnsafeQueryError("quoted function names are not allowed")
            name = str(node.this).lower()
            if name not in ALLOWED_FUNCTIONS:
                raise UnsafeQueryError(f"function {name}() is not allowed")
        else:
            name = node.sql_name().lower()
        if name in DENIED_FUNCTIONS or name.startswith(DENIED_FUNCTION_PREFIXES):
            raise UnsafeQueryError(f"function {name}() is not allowed")


def _ident_key(ident: Expression | None) -> str:
    """Postgres' name resolution: unquoted names fold to lower case, quoted ones are exact."""
    if not isinstance(ident, exp.Identifier):
        return ""
    return ident.name if ident.quoted else ident.name.lower()


def _cte_key(cte: exp.CTE) -> str:
    alias = cte.args.get("alias")
    return _ident_key(alias.this) if isinstance(alias, exp.TableAlias) else ""


def _is_cte_reference(table: exp.Table, key: str) -> bool:
    """True if a CTE named `key` is in scope at `table` (Postgres scoping rules).

    A WITH clause is visible in the query it is attached to; inside its own list a CTE sees
    the ones before it (and itself only for WITH RECURSIVE). A same-named CTE in a sibling
    or inner query does not shadow the table.
    """
    child: exp.Expr = table
    parent: exp.Expr | None = table.parent
    while parent is not None:
        if isinstance(parent, exp.With):
            siblings = parent.expressions
            pos = next(i for i, c in enumerate(siblings) if c is child)
            visible = siblings[: pos + 1] if parent.args.get("recursive") else siblings[:pos]
        else:
            with_ = parent.args.get("with_")
            visible = with_.expressions if with_ is not None and child is not with_ else []
        if any(_cte_key(c) == key for c in visible if isinstance(c, exp.CTE)):
            return True
        child, parent = parent, parent.parent
    return False


def _check_tables(root: exp.Query, policy: SqlPolicy, *, qualify: bool) -> list[str]:
    for cte in root.find_all(exp.CTE):
        if _cte_key(cte).lower().startswith("pg_"):
            raise UnsafeQueryError("names starting with pg_ are reserved for system catalogs")
    found: list[str] = []
    for table in root.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue  # table-valued function or ROWS FROM; functions are checked separately
        name = _ident_key(table.this)
        schema = _ident_key(table.args.get("db"))
        if (
            name.lower().startswith("pg_")
            or schema.lower().startswith("pg_")
            or schema.lower() == "information_schema"
        ):
            raise UnsafeQueryError("system catalogs and information_schema are not allowed")
        if not schema and _is_cte_reference(table, name):
            continue
        if table.catalog:
            raise UnsafeQueryError("cross-database references are not allowed")
        if not schema:
            schema = policy.default_schema
            if qualify:
                table.set("db", exp.to_identifier(schema))
        if schema not in policy.allowed_schemas:
            allowed = ", ".join(sorted(policy.allowed_schemas))
            raise UnsafeQueryError(
                f"table {schema}.{name} is outside the allowed schemas ({allowed})"
            )
        qualified = f"{schema}.{name}"
        if qualified not in found:
            found.append(qualified)
    return found


def _apply_row_limit(root: exp.Query, row_limit: int) -> tuple[exp.Query, bool]:
    """Bound the result to `row_limit` rows; ask for one extra row to detect truncation."""
    cap = exp.Literal.number(row_limit + 1)
    lim = root.args.get("limit")
    if lim is None or _is_unbounded(lim):
        return root.limit(cap, copy=False), True
    count = _literal_count(lim)
    if count is not None and not _ties_or_percent(lim):
        if count <= row_limit:
            return root, False
        return root.limit(cap, copy=False), True
    # LIMIT (subquery), FETCH ... WITH TIES, expressions: keep their meaning, bound outside.
    wrapped = exp.select("*").from_(root.subquery("_bounded"), copy=False)
    return wrapped.limit(cap, copy=False), True


def _is_unbounded(lim: Expression) -> bool:
    """LIMIT ALL and LIMIT NULL both mean no limit."""
    inner = lim.expression if isinstance(lim, exp.Limit) else None
    return isinstance(inner, exp.Null) or (
        isinstance(inner, exp.Var) and inner.name.upper() == "ALL"
    )


def _literal_count(lim: Expression) -> int | None:
    """The literal row count of a LIMIT or FETCH clause, or None if it is not a literal."""
    if isinstance(lim, exp.Limit):
        node = lim.expression
    else:
        node = lim.args.get("count")
        if node is None:
            return 1  # FETCH FIRST ROW ONLY
    if isinstance(node, exp.Literal) and not node.is_string and node.name.isdigit():
        return int(node.name)
    return None


def _ties_or_percent(lim: Expression) -> bool:
    opts = lim.args.get("limit_options") if isinstance(lim, exp.Fetch) else None
    return opts is not None and bool(opts.args.get("with_ties") or opts.args.get("percent"))


def _short(exc: Exception) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:300] if text else exc.__class__.__name__
