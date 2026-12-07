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
  timeout and work_mem. An integration test tampers with the role defaults and shows the
  warehouse still times out, still refuses writes and still caps work_mem. The tampering
  statement itself is unreachable through the validator (ALTER and SET are rejected).
- The warehouse sends the SQL with psycopg `binary=True`. That forces the extended query
  protocol, which the server restricts to one statement, so "SELECT 1; DELETE ..." fails at
  the server even if the validator were bypassed. Results use binary format; the loaders
  psycopg has for common analytics types return the same Python values as text format
  (covered by a type test).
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
