# 0003 - Read-only by construction: validator, read-only transaction, SELECT-only role

Status: accepted (2026-12-07)

## Context
The agent writes arbitrary SQL. "No statement other than SELECT ever executes" must hold
even if one layer has a bug.

## Decision
Three independent layers, each sufficient alone for writes:
1. `sqlsafety.validate_sql` (sqlglot, postgres dialect): exactly one statement; root must
   be SELECT or a set operation; no DML/DDL/Command/SET/COPY/INTO/locking anywhere in the
   tree (catches data-modifying CTEs); deny-listed functions (pg_sleep, file access,
   set_config, dblink...); only `analytics` and `raw` schemas; the canonical re-rendered
   SQL (not the model's text) is executed, with a row limit applied (`LIMIT n+1` to detect
   truncation).
2. The warehouse runs every statement in `SET TRANSACTION READ ONLY` with
   `SET LOCAL statement_timeout`.
3. The login roles only hold SELECT grants (ADR 0002).
`GuardedExecutor` is the only path from agent code to the warehouse and appends every
executed statement to an audit log that the safety evals inspect.

## Consequences
- `EXPLAIN` and other utility statements are rejected (sqlglot parses them as Command).
- Deny-listing functions is incomplete by nature; layers 2 and 3 cover what it misses.
