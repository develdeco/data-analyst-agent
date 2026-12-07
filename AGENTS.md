# AGENTS.md - working in this repo

AI data analyst POC: a business question goes through a LangGraph agent that retrieves
schema and metric definitions, writes and validates read-only SQL, runs it on Postgres as
the user's database role, verifies every number in its prose, and streams the result.

## Layout and contracts

| Path | What | Contract files |
|---|---|---|
| `src/analyst/domain.py`, `events.py`, `config.py` | Shared types, SSE events, settings | the whole files |
| `src/analyst/warehouse/` + `sql/` | `Warehouse` interface, Postgres impl, roles/RLS DDL, write-activity stats | `base.py`, `sql/020_tables.sql` columns |
| `src/analyst/sqlsafety/` | sqlglot validator, guarded executor, audit log | `validate_sql`, `GuardedExecutor.run` |
| `src/analyst/semantic/` + `semantic/semantic_layer.yaml` | Semantic layer models, retrieval | `SemanticRetriever`, metric meanings |
| `src/analyst/agent/` | Graph, tools, prompts, verifier, LLM seam, run service | `ChatModel`, `AnalystService.ask` |
| `src/analyst/reports/` | Report workflow (plan, sections, summary), Markdown/HTML export, SVG chart child process | `AnalystService.report` |
| `src/analyst/charts/` | Vega-Lite build and validation | `build_chart` |
| `src/analyst/appstate/` | Runs, threads, feedback, reports (separate DB) | `AppStore` |
| `src/analyst/tracing/` | Tracer facade (no-op unless Langfuse env set) | `Tracer` |
| `src/analyst/api/` | FastAPI routes, SSE, SPA serving | routes under `/api` |
| `src/analyst/seed/` + `docs/dataset.md` | Deterministic data generator and loader; planted events and traps | invariants in `generator.py` docstring |
| `src/analyst/evals/` + `evals/` | Eval runner, scoring; dataset, thresholds, reports | `evals/dataset.py` schema |
| `web/` | React + Vite UI | `web/src/api/types.ts` mirrors `events.py`/`domain.py` |
| `docs/decisions/` | ADRs | - |
| `docs/inside-notes/` | How the project was built, its status and open work; `library-notes/` holds verified API digests of pinned libraries: read these before coding against anthropic, langgraph, langfuse, sqlglot, fastembed, pgvector, altair, testcontainers, FastAPI SSE | - |

Other modules depend on the contract files, so change one as a step of its own: update every
caller and its tests in the same change, and `web/src/api/types.ts` when `events.py` or
`domain.py` changes.

## Rules

- Read-only by construction: never add a code path to the warehouse that bypasses
  `GuardedExecutor` (validator + read-only transaction + SELECT-only role).
- Access control lives in Postgres (roles + RLS), never in prompts or API filters.
- Every number in an answer comes from a query result; derived figures are computed in SQL.
- Model IDs come from settings/env; never hard-code them outside `config.py` defaults and
  the price table in `agent/pricing.py`.
- Anthropic SDK 2.x: no `temperature`, no forced `tool_choice`, no assistant prefill; replay
  assistant content unchanged. See `docs/inside-notes/library-notes/anthropic-sdk.md`.
- Async code calls psycopg (sync) through `asyncio.to_thread`; async psycopg breaks on the
  Windows Proactor loop.
- Tests never touch the network: use `FakeChatModel` and Testcontainers (`tests/conftest.py`).
  Live-API tests are marked `live` and are not part of `pytest`'s default run.
- Never print, log or commit `.env` or any key. Worktrees without `.env` set
  `ENV_FILE=<path to the main checkout's .env>`.
- No em dashes in any file; use "-".
- Commit identity is set repo-locally; commits are small and descriptive, no co-author lines.

## Commands (PowerShell or bash)

```
uv sync                                   # install
docker compose up -d warehouse appdb      # databases (ports 5433, 5434)
uv run python -m analyst.seed             # rebuild warehouse (full scale) + app-state DB
uv run python -m analyst.api              # API + built web app on :8000
cd web; npm install; npm run dev          # web dev server on :5173 (proxies /api)
uv run pytest                             # unit + integration (needs Docker)
uv run pytest -m "not integration"        # unit only
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run python -m analyst.evals run        # eval suite (needs ANTHROPIC_API_KEY)
```
