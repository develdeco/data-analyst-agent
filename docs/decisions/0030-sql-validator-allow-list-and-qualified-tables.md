# 0030 - SQL validator: allow-listed functions, qualified tables, validate what is rendered

Status: accepted (2026-12-07)

## Context
ADR 0003 gave the validator a function deny-list and a schema allow-list. Review found a
hole: an unqualified table name was assumed to live in `analytics`, but Postgres resolves
it through `search_path` with `pg_catalog` implicitly first, so `SELECT * FROM pg_roles`
passed validation and ran against the system catalog. A deny-list of functions has the same
shape of weakness: any dangerous function nobody listed (`ts_stat`, `query_to_xml`
variants, extension functions, user-defined functions) is allowed.

## Decision
- Tables: every unqualified, non-CTE table reference is rewritten to the policy's default
  schema in the executed SQL (`FROM accounts` becomes `FROM analytics.accounts`), so
  resolution no longer depends on `search_path`. Any relation named `pg_*`, a schema named
  `pg_*` or `information_schema`, a cross-database name, or a CTE named `pg_*` is rejected
  (all `pg_catalog` relations start with `pg_`, which also closes shadowing tricks such as
  an out-of-scope CTE name).
- Functions: allow-list, not deny-list. sqlglot types a closed set of builtin functions
  (aggregates, `date_trunc`, `extract`, `percentile_cont`, `coalesce`, ...); those are
  allowed, minus a short name deny-list and the prefixes `pg_`, `lo_`, `txid_`, `dblink`,
  `xact_`, `pgp_`. A function sqlglot does not know (`Anonymous` node) must be named in
  `ALLOWED_FUNCTIONS` (generate_series, to_char, regexp_*, jsonb_*, ...); everything else
  is rejected, so new Postgres or extension functions are denied by default. Quoted
  function names and schema-qualified calls (`pg_catalog.pg_sleep`, `public.dblink`) are
  rejected outright, which makes the check independent of casing, quoting and qualification.
- Also rejected: `::regclass`-style casts (any `ObjectIdentifier`), user-defined or
  schema-qualified types, placeholders and parameters, `E'..'` strings (backslash escapes
  are the one place our tokenizer could disagree with Postgres), locking clauses,
  `SELECT INTO`, and CTE bodies that are not queries (data-modifying CTEs).
- Only what was validated is executed: the query is rendered from the AST (comments
  dropped, tables qualified, limit applied), parsed again, and the second AST must pass the
  same checks and reference the same tables. Hidden statements in comments, dollar quotes
  or unicode escapes therefore cannot survive to the database.
- Row limit: a literal `LIMIT`/`FETCH` within the cap is kept; larger literals,
  `LIMIT ALL`, `LIMIT NULL` and no limit become `LIMIT row_limit + 1`. Limits whose value is
  not a literal (`LIMIT (SELECT ..)`, `FETCH .. WITH TIES`) keep their meaning and are bounded
  by an outer `SELECT * FROM (...) AS _bounded LIMIT row_limit + 1`. Set operations get the
  limit on the whole operation. A parenthesised root with its own LIMIT/ORDER BY is rejected.

## Consequences
- The agent sees a clear error for catalog access and for unlisted functions; adding a
  function means one line in `ALLOWED_FUNCTIONS` plus a test.
- sqlglot upgrades can add typed functions; the deny prefixes and the second validation pass
  keep dangerous names out, and layers 2 and 3 of ADR 0003 still hold on their own.
- The allow-list is a usability trade-off: an exotic but harmless builtin is rejected until
  added. We accept that for a read-only analyst POC.
