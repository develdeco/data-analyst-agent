# Tracing

Every question and report run can be traced to Langfuse: one trace per run, with the graph
nodes, tool calls and model calls as nested observations. Tracing is off unless both Langfuse
keys are set, and it never makes a run fail or wait.

## What a trace contains

| Langfuse field | Value |
|---|---|
| Trace name, root observation | `ask` or `report` (type agent) |
| Session | the thread id (a conversation's questions share a session) |
| User | the user name when the caller passes `user_name` to `Tracer.run`, else the role (`finance`, `regional_emea`) |
| Tags | role and kind |
| Metadata | `run_id` |
| Input | the question, or the report brief |
| Output | set by the run when the service reports it (see Known gaps) |
| `classify`, `analyst_step`, `report.plan`, `report.summary` | generations: model, prompt messages, response, usage (input, output, cache read, cache write tokens), cost in USD from `agent/pricing.py` |
| `tool.<name>` | tool observations: input, result, WARNING level when the tool reported an error |
| `report.section.<n>` | agent observations, one per report section, parents of that section's steps |
| Any failure | level ERROR with the exception as status message |

`RunSummary.trace_id` and `trace_url` carry the link into the UI. The URL is built without a
network call: `LANGFUSE_PUBLIC_URL` (or the base URL) plus `/project/<LANGFUSE_PROJECT_ID>/traces/<id>`,
or Langfuse's `/trace/<id>` redirect when no project id is set.

## Configuration

| Variable | Meaning |
|---|---|
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | both required; either one missing or blank means no tracing |
| `LANGFUSE_BASE_URL` | where the app sends traces (default is Langfuse cloud EU, so set it for self-hosting) |
| `LANGFUSE_PUBLIC_URL` | address of Langfuse in the browser, used for trace links; defaults to the base URL |
| `LANGFUSE_PROJECT_ID` | makes trace links go straight to the project |
| `LANGFUSE_TRACING_ENABLED=false` | switch tracing off while keeping the keys |

Behavior with Langfuse down or slow: spans are exported by the SDK's background batch
processor (5 s request timeout), `Tracer.flush()` only starts a background flush, and every
Langfuse call in the tracer is guarded, so a request neither fails nor waits. Exports that cannot
be delivered are dropped and logged by the SDK. At process exit the tracer flushes once, waiting at
most 2 s (the SDK's own unbounded exit hook is replaced), so a down Langfuse delays exit by 2 s at most.
Traces carry the OpenTelemetry service name `data-analyst-agent` unless `OTEL_SERVICE_NAME` is set.

`LANGFUSE_TRACING_ENABLED`, `LANGFUSE_PUBLIC_URL` and `LANGFUSE_PROJECT_ID` are read from the
environment and from the same env files as the other settings (`.env`, `ENV_FILE`).

## Local Langfuse with no account

`docker-compose.tracing.yml` adds a self-hosted Langfuse v3 (web, worker, ClickHouse, MinIO,
Redis, Postgres, all pinned) and gives the `api` service the keys. It is a second compose file
rather than a profile because a profile can add services but cannot add environment variables to
the existing `api` service.

```
docker compose -f docker-compose.yml -f docker-compose.tracing.yml up -d --build
```

Then:

1. Wait 2-3 minutes on the first start (Langfuse runs its ClickHouse migrations); `docker compose
   ps` shows `langfuse-web` as healthy.
2. Ask a question at http://localhost:8000.
3. Open http://localhost:3000 and sign in with `demo@example.com` / `demo-password-1`. The
   project is "Data Analyst Demo"; the run's `trace_url` links straight to it.

The organization, project, user and the key pair `pk-lf-demo` / `sk-lf-demo` are created by the
`LANGFUSE_INIT_*` variables on first start. Everything in that file is a public demo value for
local use only; do not expose these services to a network. To use another host port for the UI:
`LANGFUSE_PORT=3100 docker compose -f ... up -d`. Without the second file, `docker compose up` is
exactly as before and the app runs with the no-op tracer.

To run only Langfuse while the app runs on the host, start its two entry points and export the
keys: `docker compose -f docker-compose.yml -f docker-compose.tracing.yml up -d langfuse-web
langfuse-worker`, then set `LANGFUSE_PUBLIC_KEY=pk-lf-demo`, `LANGFUSE_SECRET_KEY=sk-lf-demo`,
`LANGFUSE_BASE_URL=http://localhost:3000`, `LANGFUSE_PROJECT_ID=daa-demo` in `.env`.

## Verifying against a real Langfuse

`tests/integration/test_tracing_langfuse.py` runs one traced question (fake chat model, fake
warehouse) and reads the trace back through the Langfuse public API. It is skipped unless
`LANGFUSE_E2E_BASE_URL` is set:

```
LANGFUSE_E2E_BASE_URL=http://localhost:3000 LANGFUSE_E2E_PROJECT_ID=daa-demo \
  uv run pytest tests/integration/test_tracing_langfuse.py
```

Ingestion is asynchronous; the test waits up to two minutes. To avoid touching a running stack,
use another project name and port: `LANGFUSE_PORT=3100 docker compose -p daa-tracing-test -f
docker-compose.yml -f docker-compose.tracing.yml up -d langfuse-web langfuse-worker`, and remove
it with `docker compose -p daa-tracing-test -f ... down -v`.

## Tests

`tests/unit/test_tracing.py` uses an in-memory OpenTelemetry exporter (no network): span tree
and attributes for a question run and a report run through `AnalystService` with a fake model,
usage and cost on generations, error marking, the no-op selection rules, a broken client, a slow
exporter and an unreachable Langfuse.

## Known gaps

- The service never hands the final answer to the trace, so the root observation has no output.
  `TraceHandle.update(output=...)` exists; `AnalystService` must call it (contract change).
- `AnalystService` does not yet pass `user_name` to `Tracer.run`, so the trace user is still the role.
  The parameter is in place (contract change in the service).
- LangGraph node boundaries are not spans of their own: the existing call sites open spans for
  the model calls, tools and report phases, which is where the time goes.
