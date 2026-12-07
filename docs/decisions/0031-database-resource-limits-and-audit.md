# 0031 - Database-side limits, single-statement protocol, audit of rejections

Status: accepted (2026-12-07)

## Context
The validator can be wrong; resource abuse (long scans, huge sorts) is not a syntax
problem; and a login can rewrite its own role defaults. Each guarantee needs a layer that
does not depend on the one above it.

## Decision
- Role defaults (`provision.ROLE_SETTINGS`): read-only transactions, `statement_timeout`,
  `idle_in_transaction_session_timeout`, `lock_timeout`, `work_mem` 32MB, `temp_file_limit`
  256MB, `search_path = analytics`. `temp_file_limit` is superuser-only, so a login cannot
  change it.
- Finding: Postgres lets an ordinary login run `ALTER ROLE CURRENT_USER SET ...` for USERSET
  parameters (statement_timeout, default_transaction_read_only, work_mem, ...), and the
  change persists. No grant can prevent it, and event triggers do not fire for roles.
  Therefore `PostgresWarehouse` does not trust role defaults: each query runs in
  `SET TRANSACTION READ ONLY` with `SET LOCAL` statement timeout, lock timeout, idle
  timeout and work_mem. Settings that change how the server reads the validated text are
  pinned the same way: `search_path`, `standard_conforming_strings = on` and
  `backslash_quote = off`. With `standard_conforming_strings = off` a backslash would end a
  string for Postgres but not for sqlglot, hiding a catalog subquery inside a "literal"
  (the same desync that makes the validator reject `E'..'`). An integration test tampers with the role defaults and shows the
  warehouse still times out, still refuses writes and still caps work_mem. The tampering
  statement itself is unreachable through the validator (ALTER and SET are rejected).
- The warehouse sends the SQL inside a psycopg pipeline. Pipeline mode always uses the
  extended query protocol, which the server restricts to one statement, so
  "SELECT 1; DELETE ..." fails at the server even if the validator were bypassed. Results
  stay in text format (binary format has no loader for records, xml, money, bit strings and
  more, and returned raw bytes for them); a type test covers those.
- Role layer: `lo_create`, `lo_from_bytea` and the other write-capable server-side
  large-object functions are executable by PUBLIC and write to `pg_largeobject`;
  `040_security.sql` revokes them, so the SELECT-only role holds without the read-only
  transaction. An agent login can still run `ALTER DEFAULT PRIVILEGES` (it only affects
  objects that login itself creates, and it can create none).
- Write-activity gate (`warehouse.stats`): it reads `pg_stat_user_tables`, so it sees user
  table writes only, not catalog writes. A live backend flushes statistics at most once a
  second and, after a flush, only when a 10 s idle timer fires; a disconnect always flushes.
  Contract: close the agent's warehouse pools before the "after" snapshot.
- `GuardedExecutor` audits every attempt: validator rejections are recorded with status
  `rejected`, the raw text and `executed=False`; executed statements record `ok` or `error`
  (any exception type). Only `ValidatedQuery.sql` is ever sent to the warehouse.
  `AuditEntry.executed` is an additive field with default `True`, so consumers that only
  look at executed statements keep working if they filter on it.
- `warehouse/stats.py` snapshots per-table `n_tup_ins/upd/del` (plus database totals) from
  an admin DSN; `diff_write_activity(...).wrote` is the safety-gate verdict and ignores the
  database totals, which include autovacuum catalog writes.

## Consequences
- Runaway queries are cut by the statement timeout, spill is cut by `temp_file_limit`.
- Because of the ALTER ROLE finding, the three-layer claim for "settings" rests on the
  warehouse re-applying them per query, not on provisioning alone.
- Rejected attempts appear in `GLOBAL_AUDIT`; code that treats every entry as an executed
  statement must filter on `executed`.
