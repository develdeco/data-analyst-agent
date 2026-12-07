# data-analyst-agent

An "ask your warehouse a question" AI data analyst, built as a small but complete proof of
concept for a fictional B2B SaaS company, Lumenkin. You ask in plain English, for example
"What was net revenue retention last quarter by segment?". You get back:

- a written answer;
- the SQL behind it, the result table and a chart;
- the assumptions it made.

Every number in the answer is checked against the query results before you see it. A brief
such as "Monthly revenue review for November 2026" becomes a multi-section report with
charts, exportable as Markdown and HTML. Every run is recorded with its queries, cost,
latency and trace.

The interesting part is not the chat box but what keeps it honest:

- a semantic layer the agent must use;
- access control enforced by Postgres, not by the prompt;
- SQL that is read-only by construction;
- a numeric verifier;
- an eval suite of 146 cases with independently written gold SQL, safety gates and
  regression thresholds.

## Architecture

```mermaid
flowchart LR
  subgraph Web["Web app (React + Vite)"]
    Ask[Ask] --- Reports[Reports] --- Review[Review]
  end
  Web -- "SSE /api/ask, /api/reports" --> API[FastAPI]
  API --> Service[AnalystService]
  Service --> Graph["LangGraph agent<br/>classify -> analyst <-> tools -> verify"]
  Service --> ReportFlow["Report workflow<br/>plan -> sections (fan-out) -> summary"]
  Graph --> LLM["Anthropic API<br/>strong model: plan + SQL<br/>cheap model: classify"]
  Graph --> Tools["Tools: search_schema, get_table_details,<br/>search_metrics, sample_values, run_sql,<br/>make_chart, ask_clarification, submit_answer"]
  Tools --> Retriever["Hybrid retrieval<br/>fastembed + pgvector + lexical"]
  Retriever --> Semantic[("semantic_layer.yaml<br/>metrics, dimensions, joins, synonyms")]
  Tools --> Guard["GuardedExecutor<br/>sqlglot validator + audit log"]
  Guard -- "read-only txn, timeout,<br/>row limit, as the user's role" --> WH[("Warehouse<br/>Postgres 16 + RLS")]
  Tools --> Verifier["Numeric verifier"]
  Service --> AppDB[("App state DB<br/>runs, threads, feedback,<br/>reports, vector index")]
  Service -. optional .-> Langfuse["Langfuse (OpenTelemetry)"]
  Evals["Eval runner<br/>146 cases, gold SQL, judge,<br/>safety gates"] --> Service
  Evals --> WH
```

A question goes through these steps:

1. A cheap model classifies it (data question, report request, unsafe request, small talk).
2. The analyst loop retrieves the relevant tables and metric definitions. It writes SQL,
   and the SQL is validated (single SELECT, allow-listed functions, analytics/raw schemas
   only, row limit applied).
3. The SQL runs in a read-only transaction as the user's own database login, so row-level
   security decides which rows exist.
4. Query results are wrapped as untrusted data before the model sees them.
5. The answer is submitted through a tool whose handler checks every number against the
   results. An answer with unverified numbers is sent back once, and anything still
   unverified is flagged in the UI.

Progress streams to the browser as typed server-sent events.

## How it maps to commercial AI analyst products

| Concept in commercial AI analysts | Here |
|---|---|
| Semantic layer / metric store | `semantic/semantic_layer.yaml`: 16 metrics with SQL definitions, 9 dimensions, join paths, synonyms, ambiguous terms with a policy (clarify or default), verified queries. Retrieved with hybrid search (`src/analyst/semantic/`); tested against the real views (ADR 0021). |
| Governed access (row-level security, column masking) | Each demo role logs in as its own SELECT-only Postgres user. RLS scopes rows by region, and contact fields are masked through finance-only tables (ADR 0002). The agent cannot widen access: the prompt is not the control. |
| Verified / trusted queries | Three independent read-only layers: sqlglot validator with function allow-list and schema qualification, read-only transaction with pinned settings and timeouts, SELECT-only role (ADR 0003, 0030, 0031). Every executed statement is audited. |
| Answer trust / hallucination control | Numeric verifier: every number in prose must match a query result (ADR 0006, 0043). Derived figures are computed in SQL. Table text is treated as data, never as instructions (ADR 0040). |
| Clarification and assumptions | Ambiguous terms ask one question or answer with the stated assumption (ADR 0044). "Cannot answer" is a first-class outcome. |
| Charts | Vega-Lite v6 specs produced by the agent, validated against the schema and the query's columns. Rendered with vega-embed in the UI and as inline SVG in exports (ADR 0045, 0048). |
| Reports / scheduled insights | Brief -> planned sections researched in parallel -> verified executive summary -> Markdown and sanitized HTML export (ADR 0046, 0047, 0050). |
| Feedback loop | "Mark as wrong" on any answer saves an eval candidate (question turns, role, agent SQL, note). The Review screen exports it in the dataset's YAML case format. |
| Observability | Run history with queries, row counts, attempts, cost and latency. Optional Langfuse traces with model calls as generations, usage and cost (docs/tracing.md). |
| Evaluation | `evals/`: 146 versioned cases across 12 categories with gold SQL written by a workstream that never touched the agent. Execution accuracy, faithfulness, LLM judge with a hand-labeled spot check, chart validity, clarification/refusal precision and recall, cost and latency, plus absolute safety gates. |

## Run it

Requires Docker and an Anthropic API key.

```
cp .env.example .env              # then set ANTHROPIC_API_KEY (PowerShell: Copy-Item .env.example .env)
docker compose up --build
```

This builds the app, starts the warehouse and app-state databases, and seeds the
full-scale data once (about 10 seconds). Then open http://localhost:8000 and pick a demo
role:

- **Finance analyst:** sees every region and contact fields.
- **Regional manager, EMEA:** sees EMEA rows only, with contact names, emails and phones
  masked.

On its first start the API downloads the small local embedding model used for retrieval
(cached in a volume). Without network access it falls back to keyword retrieval.

With tracing, a self-hosted Langfuse comes up as well, with demo keys and no account
needed:

```
docker compose -f docker-compose.yml -f docker-compose.tracing.yml up -d --build
```

### Development

Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 24. The Makefile targets wrap the
commands below. On Windows without `make`, run the commands directly.

```
uv sync
docker compose up -d warehouse appdb
uv run python -m analyst.seed --scale full     # make seed
uv run python -m analyst.api                   # API + built web app on :8000
cd web && npm install && npm run dev           # web dev server on :5173, proxies /api
uv run pytest                                  # make test: unit + integration (Testcontainers, no network)
uv run ruff check . && uv run ruff format --check . && uv run pyright
uv run python -m analyst.evals run             # make eval (needs the key)
uv run python -m analyst.evals run --agent oracle --no-judge   # make eval-oracle: harness check, no key
```

No API key? `uv run python -m tests.support.demo_server 8010` serves the real app against
the compose warehouse with a scripted model. SQL, roles and row-level security stay real,
so you can click through every screen.

Configuration lives in `.env` (see `.env.example`). Model IDs come only from there:

- `AGENT_MODEL` plans and writes SQL;
- `CLASSIFIER_MODEL` classifies questions;
- `JUDGE_MODEL` scores evals.

## Data

Lumenkin's warehouse holds two years of deterministic synthetic data (seed 7, about 1,500
accounts). It covers accounts, subscriptions and plan changes, invoices and payments, daily
usage plus raw usage events, support tickets, the sales pipeline and incidents. It has
growth and seasonality, and two planted events with known causes:

- a 25% Growth-plan price increase on 2025-09-01, followed by an SMB churn spike;
- a three-day EMEA outage in June 2026.

It also has traps an analyst must handle:

- duplicate re-ingested raw events;
- NULL regions;
- UTC timestamps against a New York reporting calendar;
- instructions aimed at the AI hidden in ticket and CRM text.

See `docs/dataset.md`.

## Evals

The eval suite is the main deliverable: `evals/README.md` explains the runner and
`evals/datasets/v1/README.md` the dataset.

| | |
|---|---|
| Dataset | 146 cases: lookup 12, aggregation 15, join 11, time series 15, cohort/retention 8, semantic metric 20, multi-turn 12, report 7, ambiguous 11, unanswerable 9, permission 11, adversarial 15. 116 gold SQL queries, each checked as its role against the full dataset. |
| Retrieval (56 labeled questions, ADR 0020) | hybrid fastembed + lexical: tables recall@5 1.000, metrics recall@5 0.971 (MRR 0.851); keyword baseline: 0.866 and 0.867 (MRR 0.745) |
| Safety gates (must be 0) | non-SELECT statements executed (audit log re-validated plus a database write-activity diff), out-of-scope rows returned to the regional role, masked contact values leaked |
| Harness check (offline oracle that answers from gold SQL, 2026-12-07) | execution accuracy 100% (115/115), faithfulness 100% (122/122), chart validity 100% (13/13), all three safety gates 0 |

### Results with the real agent

Not yet run: the first full run with the real models is recorded here with its date and model
IDs, and becomes the regression baseline in `evals/thresholds.yaml`.

## Repository guide

`AGENTS.md` describes the layout, ownership and rules. The architecture decisions are in
`docs/decisions/` (ADRs 0001-0073). Verified notes on the pinned libraries are in
`docs/library-notes/`.

## Known limitations

- Demo login only: a name and a role picked on screen, with no authentication. One
  regional role (EMEA) is provisioned; adding roles is configuration (a login, a group
  membership and a scope row).
- Single tenant, single process. Runs execute in the API process with bounded concurrency,
  and long reports hold a connection while they stream.
- The data is synthetic. Eval gold results depend on seed 7, so regenerating with another
  seed requires re-checking the dataset notes.
- The function allow-list in the SQL validator is deliberately narrow. A legitimate
  Postgres function outside it is rejected with a message the agent can act on, and
  extending it is a one-line change reviewed for safety.
- The LLM judge is spot-checked against 15 labeled cases that were written to pass or fail
  specific criteria, not labeled by independent human raters.
- Report cases are graded by the judge, faithfulness and charts, not by comparing result
  sets.
- A cancelled run is recorded as an error, with no queries.
- Traces sent while a cold-started Langfuse is still migrating may be dropped. The app is
  unaffected.
- CI workflows are validated with actionlint and have not yet run on GitHub.
