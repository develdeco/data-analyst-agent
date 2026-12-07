# 0061 - Gold results run on a separate read-only connection and are cached

Status: accepted (2026-12-07)

## Context
Gold SQL is the reference the agent is graded against (ADR 0007). Running it through the
agent's `GuardedExecutor` would put it in the audit log the safety gate reads and subject it
to the agent's validator, so a validator false positive would hide as a scoring problem.
Executing 116 queries per run is also wasted work while the data has not changed.

## Decision
- `evals/gold.py` connects directly as the case's role login (psycopg, not the agent pool),
  starts a read-only transaction, applies the same `SET LOCAL` session settings as
  `PostgresWarehouse`, a 60 s statement timeout and the agent's row limit, and rolls back.
- Results are cached in `evals/reports/runs/gold_cache/gold-v<dataset version>-<digest>.json`
  (gitignored). The digest hashes exact row counts of every `core`/`security` table plus a
  content hash of tables up to 200k rows, so a reseed invalidates it. Each entry also carries
  a hash of the role and SQL text, so editing a gold query invalidates just that entry.
  A failing gold query is never cached. Without a data digest (admin connection down) the
  cache is not used.

## Consequences
- The oracle agent runs the gold SQL through the validator, so validator false positives
  show up as oracle failures, not as gold errors. Gold errors (the database rejects the
  query) are reported separately.
- The digest costs one count and one hash per table per run (a few seconds at full scale).
