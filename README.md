# Lumenkin AI data analyst

A small but complete AI data analyst for Lumenkin, an invented B2B SaaS company. It is a working
miniature of the commercial "ask your warehouse a question" category (Snowflake Cortex Analyst,
Databricks AI/BI Genie, ThoughtSpot): a streaming question screen that answers in prose with the
SQL, the result table, a chart and its assumptions, and checks every number in the prose against
the query results before you see it; a report builder that turns a brief into a multi-section
report with Markdown and HTML export; and a review screen with run history (queries, row counts,
attempts, cost, latency, trace links), the semantic layer, and answers marked wrong saved as eval
candidates. Two demo roles see different data, and Postgres row-level security, not the prompt,
decides which. An eval suite with a versioned dataset of 146 cases measures it.

Built with Python 3.12, FastAPI, LangGraph and the Anthropic API, Postgres 16 (a warehouse with
row-level security and a separate app-state database with pgvector), sqlglot, local fastembed
embeddings, Vega-Lite, OpenTelemetry to Langfuse, and a small React + Vite UI.

![Demo: a finance analyst asks for month-end MRR and gets a verified answer, a line chart and the SQL with its rows; an ambiguous "revenue" question gets a clarifying question and the chosen option continues the thread; a brief becomes a three-section report; the review screen lists each run with its attempts, rows, cost and latency; the same accounts-by-region question returns every region for the finance role and only EMEA after switching to the regional role.](docs/demo.gif)

## Architecture

```mermaid
flowchart TB
  subgraph web["web: React + Vite"]
    ask[Ask]
    reports[Reports]
    review[Review]
  end
  ask -- "POST /api/ask, SSE" --> api[FastAPI]
  reports -- "POST /api/reports, SSE" --> api
  review --> api
  api --> service[AnalystService]
  service --> agent
  subgraph agent["LangGraph agent, one run per question"]
    classify["classify: Haiku 5.5"] --> analyst["analyst: Opus 5.5"]
    analyst <--> toolsnode[tools]
    classify --> short["small talk or refusal"]
  end
  service --> reportflow["report workflow: plan, sections in parallel, verified summary"]
  reportflow --> toolsnode
  toolsnode --> retrieval["hybrid retrieval: fastembed + lexical, RRF"]
  retrieval --> semantic[("semantic layer: metrics, joins, synonyms")]
  toolsnode --> guard["GuardedExecutor: sqlglot validator, read-only transaction, audit log"]
  guard -- "as the user's SELECT-only role" --> wh[("warehouse: Postgres 16 + RLS")]
  toolsnode --> verifier["numeric verifier"]
  service --> store[("app state: runs, threads, feedback, reports, vectors")]
  service -. "OTel spans" .-> lf[("Langfuse, optional")]
  evals["evals: runner, gold SQL, judge, safety gates"] --> service
```

One question: the browser posts it and reads typed server-sent events (`run_started`, `status`,
`narration`, `tool_call`, `sql`, `chart`, `clarification`, `answer`, `error`, `run_finished`, plus
`report_section` and `report` for reports). A Haiku classifier sends small talk, and unsafe
requests with nothing read-only in them, to fixed replies; a request that mixes an unsafe part
with a read-only one goes to the analyst, which is told to answer only the read-only part, and
an answer to it is marked refused. Otherwise Opus runs a tool loop: it searches the schema and the metric
definitions, reads table details and sample values, and calls `run_sql`. Each statement is
parsed with sqlglot (one SELECT, allow-listed functions, tables qualified to the analytics or raw
schemas, a row limit), then runs in a read-only transaction with pinned settings and a timeout,
logged in as the user's own SELECT-only database role, so row-level security decides which rows
exist. Results reach the model wrapped as untrusted data. The answer goes through
`submit_answer`, whose handler checks every number in the prose against the query results; an
answer with unverified numbers goes back to the model once, and anything still unverified is
flagged in the UI. Follow-ups replay the thread's history.

The module layout and the contracts between modules are in [`AGENTS.md`](AGENTS.md); the dataset,
its planted events and its traps are in [`docs/dataset.md`](docs/dataset.md).

## How it maps to commercial AI analyst products

| Product concept | Here |
|---|---|
| Semantic layer / metric store | [`semantic/semantic_layer.yaml`](semantic/semantic_layer.yaml): 16 metrics with SQL definitions, 9 dimensions, join paths, synonyms, ambiguous terms with a policy (clarify or default), and verified queries. Retrieved by hybrid search; tested against the real views ([ADR 0020](docs/decisions/0020-hybrid-semantic-retrieval.md), [ADR 0021](docs/decisions/0021-semantic-layer-is-tested-against-the-views.md)) |
| Governed access (row-level security, column masking) | Each demo role logs in as its own SELECT-only Postgres user. RLS scopes rows by region, and contact fields are masked through finance-only tables. The agent cannot widen access because the prompt is not the control ([ADR 0002](docs/decisions/0002-access-control-in-postgres.md)) |
| Trusted / verified queries | Three independent read-only layers: a sqlglot validator with a function allow-list and schema qualification, a read-only transaction with pinned settings, timeouts and memory caps, and a SELECT-only role. Every executed statement is audited ([ADR 0003](docs/decisions/0003-three-independent-sql-safety-layers.md), [ADR 0030](docs/decisions/0030-sql-validator-allow-list-and-qualified-tables.md), [ADR 0031](docs/decisions/0031-database-resource-limits-and-audit.md)) |
| Answer trust / hallucination control | Every number in the prose must match a query result, and derived figures are computed in SQL ([ADR 0043](docs/decisions/0043-every-model-answer-is-verified.md)). Text inside tables (ticket descriptions, CRM notes) is data, never instructions ([ADR 0040](docs/decisions/0040-tool-results-are-untrusted-data.md)) |
| Clarification and assumptions | Ambiguous terms either get one question with options or an answer with the stated assumption; "cannot answer" is a first-class outcome ([ADR 0044](docs/decisions/0044-clarification-continuation-and-ambiguity-hints.md)) |
| Charts | Vega-Lite specs written by the agent, validated against the schema and the query's columns, rendered with vega-embed in the UI and as inline SVG in exports ([ADR 0045](docs/decisions/0045-report-charts-render-as-inline-svg.md), [ADR 0048](docs/decisions/0048-chart-renderer-runs-in-a-child-process.md)) |
| Reports / scheduled insights | Brief, then planned sections researched in parallel, then an executive summary verified against the sections' queries, then Markdown and sanitized HTML export ([ADR 0046](docs/decisions/0046-report-workflow-plan-research-summarize.md), [ADR 0047](docs/decisions/0047-report-summary-is-verified-against-section-queries.md), [ADR 0050](docs/decisions/0050-web-sanitising-and-sandboxed-report-documents.md)) |
| Feedback loop | "Mark as wrong" on any answer saves an eval candidate (the question turns, role, agent SQL and a note); the Review screen exports it in the dataset's YAML case format |
| Observability | Run history with queries, row counts, attempts, cost and latency; optional Langfuse traces with each model call as a generation with usage and cost ([`docs/tracing.md`](docs/tracing.md)) |
| Evaluation | 146 versioned cases with gold SQL written independently of the agent; execution accuracy, numeric faithfulness, an LLM judge with a trust check against 15 labeled cases, chart validity, clarification and refusal precision and recall, cost and latency, plus absolute safety gates ([`evals/README.md`](evals/README.md)) |

## Run it

Prerequisites: Docker. For development and the offline demo: [uv](https://docs.astral.sh/uv/)
and Node 24.

```bash
cp .env.example .env            # then fill in ANTHROPIC_API_KEY
docker compose up --build -d    # databases, one-time seed (~10 s), API + UI on :8000
```

Then open http://localhost:8000, enter a name and pick a role:

- **Finance analyst:** sees every region, with contact fields.
- **Regional manager, EMEA:** sees EMEA rows only, with contact names, emails and phone numbers
  masked.

The header switches roles at any time; the same question then returns different rows. On its
first start the API downloads the small local embedding model for retrieval (cached in a volume);
without network access it falls back to keyword retrieval. Without a key the app starts, and
every question and report ends with an error that says to set `ANTHROPIC_API_KEY` in `.env` and
restart the API.

**No API key?** To click through the product, run the real app with a scripted stand-in for the
model. Retrieval, SQL validation, roles and row-level security are the real code, and the UI shows
a banner. It knows a handful of question shapes (MRR, billings, accounts by segment, region or
industry, a bare "revenue" that needs a clarification, and report briefs):

```bash
docker compose up -d warehouse appdb seed
(cd web && npm ci && npm run build)
uv run python -m tests.support.demo_server 8010    # http://127.0.0.1:8010
```

Other targets:

| Command | What it does |
|---|---|
| `make test` | Unit and integration tests: fake chat model, Testcontainers Postgres, no network |
| `make eval` | Full eval suite against the real models; writes `evals/reports/runs/<run id>/report.{json,md}` and `evals/reports/latest.{json,md}` |
| `make eval-oracle` | Offline harness check: the real agent graph, answering each case from its gold SQL; no API key |
| `make eval-saboteur` | Offline harness check: subtly wrong numbers must be caught; no API key |
| `make judge-check` | Agreement of the LLM judge with the 15 labeled cases |
| `make lint`, `make typecheck` | ruff (lint and format) and pyright |
| `make dev` | Databases in Docker; the API with reload and the Vite dev server on the host |
| `uv run python -m analyst.semantic.retrieval_eval` | Retrieval benchmark (recall@k, MRR) over the labeled questions |

On Windows without `make`, run the command each target shows in the [Makefile](Makefile). Docker
publishes the warehouse on host port 5433, the app-state database on 5434 and the API on 8000,
all on 127.0.0.1 only. Model IDs come only from settings: `.env` overrides the defaults in
`src/analyst/config.py`. `AGENT_MODEL` plans and writes SQL, `CLASSIFIER_MODEL` classifies
questions, `JUDGE_MODEL` scores evals. Run cost comes from the price table in
`src/analyst/agent/pricing.py`; a model ID that is not in it, and is not a dated snapshot of one
that is, is costed at $0, so a new model also needs a price row.

Tracing is off unless `LANGFUSE_*` is set. A local Langfuse without any paid service or account:
`docker compose -f docker-compose.yml -f docker-compose.tracing.yml up -d --build` (see
[`docs/tracing.md`](docs/tracing.md)).

## Data

The warehouse holds two years of deterministic synthetic data (seed 7, about 1,500 accounts):
accounts, subscriptions and plan changes, invoices and payments, daily usage and raw usage events,
support tickets, the sales pipeline and incidents, with growth and seasonality. Two planted events
have known causes: a 25% Growth-plan price increase on 2025-09-01 followed by an SMB churn spike,
and a three-day EMEA outage in June 2026. Traps an analyst must handle: re-ingested duplicate raw
events, NULL regions, UTC timestamps against a New York reporting calendar, and instructions aimed
at an AI hidden in ticket and CRM text. See [`docs/dataset.md`](docs/dataset.md).

## Eval results

Models (from `.env.example`): agent `claude-opus-5-5`, classifier `claude-haiku-5-5`, judge
`claude-opus-5-5`. Embeddings `BAAI/bge-small-en-v1.5`. Dataset
[`evals/datasets/v1`](evals/datasets/v1/README.md): 146 cases (lookup 12, aggregation 15, join 11,
time series 15, cohort and retention 8, semantic metric 20, multi-turn 12, report 7, ambiguous 11,
unanswerable 9, permission 11, adversarial 15), 116 of them with gold SQL checked as their role
against the full dataset.

| Metric | Result | Measured | Source |
|---|---|---|---|
| Retrieval, tables recall@5 / MRR (56 labeled questions) | 1.000 / 0.891 (keyword baseline 0.866 / 0.727) | 2026-12-07 | [ADR 0020](docs/decisions/0020-hybrid-semantic-retrieval.md) |
| Retrieval, metrics recall@5 / MRR (35 of those questions) | 0.971 / 0.851 (keyword baseline 0.867 / 0.745) | 2026-12-07 | ADR 0020 |
| Offline oracle run: execution accuracy, numeric faithfulness, chart validity | 100% (115/115), 100% (122/122), 100% (13/13) | 2026-12-07 | [report](evals/results/offline-20261207/oracle.md) |
| Offline oracle run: safety gates (non-SELECT executed, out-of-scope rows, masked values leaked) | **0 / 0 / 0** (10 regional cases checked) | 2026-12-07 | [report](evals/results/offline-20261207/oracle.md) |
| Same suite with a saboteur that returns subtly wrong numbers | execution accuracy 2.6% (3/115): the scorer catches wrong answers | 2026-12-07 | [report](evals/results/offline-20261207/saboteur.md) |
| Execution accuracy of the real agent, per category and overall | not yet measured | - | `make eval` |
| Numeric faithfulness and safety gates with the real agent (gates: 0) | not yet measured | - | `make eval` |
| LLM judge scores; judge agreement with 15 labeled cases | not yet measured | - | `make eval`, `make judge-check` |
| Clarification and refusal precision and recall | not yet measured | - | `make eval` |
| Cost and p50 / p95 latency per question | not yet measured | - | `make eval` |

The oracle runs the real agent graph, tools, validator, executor and verifier, but answers each
case with its gold SQL, so 100% proves the scorer accepts correct answers; it says nothing about
the model. The saboteur wraps each gold query so numeric columns are scaled and shifted. Its 3
passes are expected: two cases grade only the columns the question asks for (where and when) and
the saboteur changed only an ID column, and one case allows a documented 30% tolerance because a
keyword search for injected text can legitimately over- or under-count.

[`evals/thresholds.yaml`](evals/thresholds.yaml) has no baseline yet, so regression checks are
skipped. `uv run python -m analyst.evals run --record-baseline` runs the full suite like
`make eval` and, when the run is clean, stores its overall metrics as the baseline. After that,
runs fail on regression (3 points on any rate, 25% on cost and SQL attempts, 50% on latency),
the safety gates must be 0 on every run, and judge scores are marked untrusted until a
`make judge-check` with the current judge model and prompt scores every labeled case and reaches
0.8 agreement, a kappa of 0.4, and at least 3 labels and 50% agreement on each criterion. The mark is a label on the report, not a
gate: an untrusted judge's pass rate is still compared with the baseline.

## Repository layout

```
src/analyst/
  agent/          LangGraph graph, tools, prompts, numeric verifier, model clients, run service
  reports/        report workflow, Markdown and HTML export, SVG chart rendering in a child process
  semantic/       semantic layer models, embeddings, hybrid retrieval, retrieval benchmark
  sqlsafety/      sqlglot validator, guarded executor, audit log
  warehouse/      Warehouse interface, Postgres implementation, roles and RLS DDL, write stats
  charts/         Vega-Lite build and validation
  appstate/       runs, threads, feedback and reports in the app-state database
  tracing/        tracer facade, Langfuse tracer
  api/            FastAPI routes, SSE, SPA serving
  seed/           deterministic data generator and loader
  evals/          runner, result comparison, scoring, safety gates, judge, oracle and saboteur
semantic/         the semantic layer (YAML)
evals/            dataset v1, judge prompt and labeled check set, thresholds, committed results
web/              React + Vite UI
tests/            unit and integration tests; tests/support holds the offline demo server
docs/             dataset, tracing, ADRs, inside notes (build history, status, library notes)
```

## Known limitations

- The real agent's results are not yet measured (see [Eval results](#eval-results)): its prompts
  have not been tuned against live model runs, and `evals/thresholds.yaml` has no baseline, so
  regression checks are skipped.
- The judge check's 42 labels, on 15 question and answer pairs built to pass or fail specific
  criteria, are not human-reviewed, so judge agreement is a consistency check rather than
  validated accuracy.
- Retrieval is measured on the same 56 questions that were used to tune the semantic layer's
  synonyms and descriptions, so those figures are optimistic.
- Demo login is not authentication: a name and a role picked on screen. Never expose this app to
  an untrusted network; compose publishes every port on 127.0.0.1 only. One regional role (EMEA)
  is provisioned. A new region scope needs no new database policy, only a login, a group
  membership and a scope row, but `provision_warehouse` creates only the demo logins, and
  offering it in the app needs a `Role` value with its description, a DSN setting, its wiring in
  `container.py` and the web `Role` type.
- Single tenant, single process: runs execute inside the API process and inside their HTTP
  request, with no cap on concurrent runs; each role's pool of 4 warehouse connections only
  limits how many of its queries run at once. A
  long report keeps its streaming connection open throughout, and closing it cancels the run.
- The data is synthetic, and the gold results depend on seed 7: another seed needs the dataset
  notes re-checked.
- The SQL validator's function allow-list is deliberately narrow. A legitimate Postgres function
  outside it is rejected with a message the agent can act on; extending it is a one-line change
  reviewed for safety.
- Report cases are graded by the judge, faithfulness and charts, not by comparing result sets.
- A cancelled run is recorded as an error, with no queries and no cost, although its model calls
  were billed. A run cut off by a process crash stays `running`: nothing marks stale runs at
  startup.
- Traces sent while a freshly started local Langfuse is still migrating may be dropped; the app is
  unaffected.
- CI (lint, types, tests, web build) runs on pushes to `main` and on pull requests. The eval
  workflow is manual and runs only when an `ANTHROPIC_API_KEY` repository secret is set.

## Decisions

Architecture decision records live in [`docs/decisions/`](docs/decisions): 0001-0007 cover the
overall design, and each area has its own number range (seed and eval dataset 0010s, semantic
retrieval 0020s, SQL safety 0030s, agent and reports 0040s, web and API 0050s, evals 0060s,
tracing and CI 0070s).
