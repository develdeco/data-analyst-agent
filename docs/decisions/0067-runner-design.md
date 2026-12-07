# 0067 - Runner: in-memory store, bounded concurrency, transport-only retries, write snapshot

Status: accepted (2026-12-07)

## Context
The eval drives the same service the API uses. It must not change what it measures, must not
pollute the app, and must survive a flaky network without hiding wrong answers.

## Decision
- The container is built from settings with an `InMemoryStore`: runs and threads of an eval
  never reach the app's Review history. The real agent uses the normal hybrid retriever.
- Cases run under a semaphore (default 4); multi-turn cases are consecutive `run_ask` calls on
  one thread and the last turn is graded; report cases go through `run_report`. Each case has
  a timeout (default 900 s); a timeout is a recorded result, not a crash.
- Retries only follow transport errors (connection, timeout, 5xx, rate limit). The agent
  catches model exceptions and ends the run with status `error`, so a `TransportProbe` wrapper
  around the model notes transport errors per attempt through a context variable; a case
  that ended in error after one is rerun from its first turn, up to twice, with backoff. Wrong
  answers and agent bugs are never retried. All attempts feed the audit log.
- Each case has its own `AuditLog`. After all cases the container is closed (which closes the
  warehouse pools) before the second write-activity snapshot, as `warehouse/stats.py`
  requires.
- Outputs: `evals/reports/runs/<run id>/results.json` (rows capped at 50 per query) and
  `report.md`; `latest.md` and `latest.json` for a full real-agent run, `latest-<agent>.*`
  for offline agents, nothing for partial runs. `report <dir>` re-renders from results.json.
- A cost estimate is printed before every real-agent run: the baseline's mean cost times the
  case count when a baseline exists, otherwise a heuristic from the price table.

## Consequences
- Eval runs against the shared compose stack are read-only apart from the optional retriever
  index in the app-state database (real agent only).
