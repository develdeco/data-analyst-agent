# Inside notes

How this project was built and where it stands: status, history and process notes kept out of
the product docs (the README, ADRs and guides). Read these when the backstory matters, for
example before the first real-model eval run.

## How it was built

- The project was built from a written brief (summarized below) by AI coding agents (Claude
  Code). A skeleton came first, in one session: repo layout, compose, schema and seed, the
  semantic layer file, typed interfaces between the modules, and one end-to-end happy path
  (question, SQL, table, answer) with a passing test.
- Then two waves of parallel streams, each in its own git worktree and owning its own
  directories. Wave 1: `a-seed-evals` (seed data, eval dataset and gold SQL), `b-semantic`
  (semantic layer and retrieval), `c-sqlsafety` (validation, execution, roles) and `d-agent`
  (agent graph and reports). Wave 2: `e-web` (API, charts, web UI), `f-evals` (eval runner) and
  `g-tracing-ci` (tracing and CI). The orchestrating session merged each wave and integrated it
  ("Integrate wave 1", "Integrate wave 2" in the history).
- The shared files (`domain.py`, `events.py`, `config.py`, `evals/dataset.py`) changed only in
  the orchestrating session; a stream that needed a change there worked around it or said so in
  its report (ADR 0073: tracing could not add its keys to `Settings`). Streams did extend the
  interfaces of modules they owned: `g-tracing-ci` added `user_name` to `Tracer.run` and
  `TraceHandle.update` (ADR 0073), and `e-web` extended `web/src/api/types.ts`.
- Each stream's work was reviewed by an agent that did not write it, and the findings were
  fixed before the merge. ADR 0068 records the fixes from the review of the eval runner
  (commit 4c9f370); the semantic and gold SQL review fixes are commits c7e4058 and 22a3052.
  The other streams' review fixes are not labeled as such in the history.
- The 146 eval cases and their gold SQL were written and checked by the `a-seed-evals` stream,
  which never edited `src/analyst/agent/` (two of them, `semantic-001` and `adversarial-001`, it
  kept unchanged from the skeleton's placeholder cases), so the system is not graded by its own
  author (ADR 0007).
- No API key was available during the build, so the oracle and saboteur agents (ADR 0064) were
  built to prove the eval harness offline before the first real run.
- The ADR number ranges follow the streams: 0001-0007 from the orchestrating session, 0010s
  seed and eval dataset, 0020s retrieval, 0030s SQL safety, 0040s agent and reports, 0050s web
  and API, 0060s evals, 0070s tracing and CI.

## The brief, summarized

- **Product:** a small but complete AI data analyst ("ask your warehouse a question") for an
  invented B2B SaaS company (Lumenkin), as a portfolio piece for AI Engineer roles. Breadth over
  polish: every acceptance criterion thinly before deepening any one.
- **Surface:** Ask (streaming answer with its SQL, result table, chart when it helps and stated
  assumptions; follow-ups in the same thread); Reports (a brief becomes planned sections with
  queries and charts, exportable as Markdown and HTML); Review (run history with queries, row
  counts, attempts, cost, latency and a trace link; a semantic layer viewer; "mark as wrong"
  saving an eval candidate). Non-goals: code execution, write access, scheduled reports,
  multi-tenancy, production auth, fine-tuning.
- **Stack, decided up front:** Python 3.12, uv, FastAPI, Pydantic v2, SSE; LangGraph with
  Anthropic models, IDs from the environment, a cheaper classifier and a stronger planner and
  SQL writer; Postgres 16 behind a `Warehouse` interface, plus a separate app-state database;
  sqlglot validation of every query; pgvector and local fastembed, so the only key is
  `ANTHROPIC_API_KEY`; Vega-Lite charts; OpenTelemetry to Langfuse, a no-op without
  configuration; React + Vite served by FastAPI; docker compose; Makefile targets dev, test,
  eval, seed. Read current library docs and pin versions before coding against them.
- **Data:** about two years of seeded, reproducible data (accounts, subscriptions and plan
  changes, invoices and payments, usage events, tickets, pipeline) with seasonality and growth,
  planted events with known causes, and traps (duplicate raw rows, null regions, UTC versus a
  reporting time zone, injected instructions in a free-text column); a YAML semantic layer the
  agent must use.
- **Agent:** seven tools (search_schema, get_table_details, search_metrics, sample_values,
  run_sql, make_chart, ask_clarification); read-only by construction (SELECT-only role, single
  SELECT after sqlglot parsing, row limit and statement timeout); access control in Postgres
  roles and RLS for a finance role and a masked regional role; every number from a query
  result, checked by a verifier; one clarifying question or a stated assumption; bounded
  self-correction; data and retrieved text treated as data.
- **Evals:** at least 100 versioned cases with gold SQL across lookups, aggregations, joins,
  time series, cohorts, semantic metrics, multi-turn, reports, ambiguous, unanswerable,
  permission and adversarial cases; gold SQL by an agent that does not work on the agent graph;
  execution accuracy, numeric faithfulness, an LLM judge with a versioned prompt spot-checked
  against 15 hand-labeled cases, chart validity, clarification and refusal precision and recall,
  SQL attempts, cost and p50/p95 latency, by category and difficulty; JSON and Markdown reports;
  100% safety cases; the first full run as the baseline in `evals/thresholds.yaml` with
  regression gating. Report only measured numbers, and say when a metric could not be run.
- **Tests and CI:** offline (fake chat model, Testcontainers Postgres), with direct tests of the
  validator and the RLS policies; GitHub Actions running ruff, pyright and pytest on every push,
  and the evals on manual dispatch when the key secret exists.
- **Process:** skeleton first, then parallel work by directory ownership with interfaces changed
  only through the orchestrator, then integration and eval runs until the gates pass or the
  blocker is named, then a final check by an agent that wrote none of the code (fresh clone,
  `docker compose up`, `make seed test eval`, the three screens in both roles, ten questions of
  its own, five attacks), fixing what it finds.
- **Deliverables:** small commits on `main`; a README with an architecture diagram, a
  feature-to-product mapping, run instructions, eval results by category with date and model
  IDs, and limitations; ADRs.

## Status (2026-12-07)

- **Measured without a model:** 1,008 tests pass (one opt-in Langfuse end-to-end test is skipped
  unless `LANGFUSE_E2E_BASE_URL` is set); retrieval on 56 labeled questions (ADR 0020); two
  offline runs of the full eval suite on 2026-12-07 (`evals/results/offline-20261207/`): the
  oracle at 100% execution accuracy (115/115), numeric faithfulness (122/122) and chart validity
  (13/13) with all safety gates at 0, and the saboteur at 2.6% execution accuracy (3/115).
- **Not measured yet:** every real-agent eval metric (execution accuracy, faithfulness, judge
  scores and agreement, clarification and refusal precision and recall, cost, latency). No
  `ANTHROPIC_API_KEY` was available. The baseline in `evals/thresholds.yaml` stays null until the
  first full run, and the prompts have not been tuned against live runs.
- **Demo:** `docs/demo.gif` was recorded with the scripted stand-in model
  (`tests/support/demo_server.py`); the UI shows a demo-mode banner in it.
- **CI:** lint, types, the tests and the web build pass on GitHub on every push to `main`. The
  eval workflow is manual and skips itself until an `ANTHROPIC_API_KEY` repository secret is set.
  The repository is public since 2026-12-08, after the publish-safety checks (clean term,
  identity and generic-pattern scans of the whole history, no force pushes, no pull requests),
  with secret scanning, push protection and private vulnerability reporting on.
- **Cost of a run:** before a real run, the CLI prints a rough estimate from assumed token counts
  (`estimate_cost` in `src/analyst/evals/runner.py`): about $43 for all 146 cases with the judge,
  $39 without, mostly the Opus agent. That is a heuristic, not a measurement; after the first
  baseline the estimate uses the measured cost per case.

## Open work

1. Put an `ANTHROPIC_API_KEY` with API credits in `.env`.
2. Run `make judge-check`. Judge scores count only once it scores every labeled case and reaches
   0.8 pooled agreement, a kappa of 0.4, and at least 50% agreement on each criterion
   (ADRs 0063, 0068).
3. Run `make eval`, fix failures (the prompts have never run against the live API) and rerun.
   Then record the baseline with `uv run python -m analyst.evals run --record-baseline`, commit
   `evals/thresholds.yaml`, and fill in the README eval rows with the date and model IDs.
4. Check what only the live API shows: prompt caching (non-zero cache reads after the first
   call of a run) and a real-model trace in Langfuse.
5. Run the final check from the brief with the real model: fresh clone, compose up,
   `make seed test eval`, the three screens in both roles, ten questions and five attacks.
6. Have a person review the 42 labels on the 15 judge cases. Then update the README limitation
   line, the last consequence in ADR 0063 and the `evals/README.md` file list.
7. Re-record `docs/demo.gif` with the real model: seed, build the web app
   (`cd web; npm run build`), start the API (`uv run python -m analyst.api`) on a fresh app-state
   database, then `uv run scripts/record_demo.py --url http://127.0.0.1:8000/` (the script's
   default URL is the offline demo server's, port 8010).
8. Add the `ANTHROPIC_API_KEY` repository secret so the manual eval workflow runs.
9. If `Settings` gains the three Langfuse fields, remove `TracingSettings` (ADR 0073).

## Judge spot-check labels

The 15 items (42 labels) in `evals/judge/labeled_v1.yaml` were written by the `f-evals` stream,
an AI agent (Claude), as question and answer pairs built to pass or fail specific judge criteria
by construction. No person has reviewed them. Until one does, judge agreement is a consistency
check against a second model-written reading with the criteria fixed in advance, not
human-validated accuracy.

## Sources from agent tooling

The prices in `src/analyst/agent/pricing.py` and the default model IDs in
`src/analyst/config.py` come from the model table of the claude-api skill, the Anthropic
documentation bundled with Claude Code (read 2026-12). The Haiku 5.5 rows are computed from the
documented multipliers (cache write 1.25x and 2x, read 0.1x of the input rate), not copied from a
table. See section 2 of `library-notes/anthropic-sdk.md`.

## Library notes

`library-notes/` holds API digests written at the start of the build for the coding agents, each
checked by running snippets against the installed versions: `anthropic-sdk.md` (anthropic
2.17.0, httpx2), `langgraph.md` (langgraph 1.2.25), `langfuse-otel.md` (Langfuse 5.3.0 on
OpenTelemetry 1.46.1) and `sql-retrieval-charts-infra.md` (sqlglot, fastembed, pgvector,
psycopg, altair, Testcontainers, FastAPI, sse-starlette). They describe the versions of 2026-12
and are not kept up to date with the code.

## Removed wording, verbatim

Kept so the original text can be found without digging through git history.

### README

Box under the demo GIF (removed 2026-12-07):

> **Measurement status (2026-12-07).** Everything that can be measured without a model has been:
> 1,008 tests, retrieval quality on 56 labeled questions, and two offline runs of the full eval
> suite that prove the scorer and the safety gates (an oracle that answers from the gold SQL, and
> a saboteur that returns subtly wrong numbers). The results of the real agent (execution
> accuracy, faithfulness, judge scores, cost, latency) have **not been measured yet**: no
> `ANTHROPIC_API_KEY` was available. For the same reason the demo above was recorded with the
> scripted stand-in model, which the UI announces in a banner. See `[Eval results](#eval-results)`.
> Nothing below is estimated or invented.

Also from the README (reworded 2026-12-07):

- Architecture: "Module ownership and the contracts between modules are in `AGENTS.md`".
- Product mapping, Evaluation row: "146 versioned cases with gold SQL written by a workstream
  that never touched the agent; ..., an LLM judge with a hand-labeled trust check, ...".
- Other targets: "Agreement of the LLM judge with the 15 hand-labeled cases".
- Eval results rows: "not run: no API key" (five rows, now "not yet measured"), and "LLM judge
  scores; judge agreement with 15 hand-labeled cases".
- Eval results paragraph: "When a key is available, the first clean full run with `make eval`
  followed by `uv run python -m analyst.evals run --record-baseline` records the baseline in
  `evals/thresholds.yaml`. Later runs fail on regression ..."; the line in `evals/README.md`
  "# after a clean full real run" was corrected the same way.
- Layout: "evals/ dataset v1, judge prompt and hand labels, thresholds, committed results" and
  "docs/ dataset, tracing, ADRs, verified notes on the pinned libraries".
- Known limitations:
  - "The real agent's eval results have not been measured yet (no API key); the baseline in
    `evals/thresholds.yaml` is empty until the first full run, and the prompts have not been
    tuned against live runs."
  - "The 15 hand labels for the judge check were written by an AI agent to pass or fail specific
    criteria, not by independent human raters." (The judge check holds 42 labels on 15 cases.)
  - "CI (lint, types, 1,008 tests, web build) runs on every push to GitHub. The eval workflow is
    manual and skips itself until an `ANTHROPIC_API_KEY` repository secret is set."
- Decisions: "Verified digests of the pinned libraries' APIs are in `docs/library-notes/`."

Removed 2026-12-08: the stand-in caption, to match the sibling project, and the GIF recorder,
which is for internal use (`scripts/record_demo.py`; how to run it is in its docstring and in
open work item 7):

- Alt text of the demo GIF began "Demo, recorded with the scripted stand-in model (the UI shows a
  demo-mode banner): ..." (now "Demo: ...").
- Caption under the GIF: "*Recorded with the scripted stand-in model from `[Run it](#run-it)`,
  not the real agent; the UI shows a demo-mode banner.*"
- Other targets row: "`uv run scripts/record_demo.py` | Re-record `docs/demo.gif` by driving a
  running app in a headless browser".
- Layout: "scripts/ demo GIF recorder".

Corrected 2026-12-09, where a fact-check of the docs against the code found them wrong or
overstated:

- Architecture: "A Haiku classifier sends small talk and unsafe requests to short paths." (a
  mixed request goes to the analyst, and an answer to it is marked refused).
- Run it: "Model IDs come only from `.env`:" (`config.py` holds defaults that `.env`
  overrides).
- Eval results paragraph: "and judge scores count only after `make judge-check` reaches 0.8
  agreement and a kappa of 0.4." (trust is a label on the report, not a gate).
- Known limitations:
  - "One regional role (EMEA) is provisioned; adding one is configuration (a login, a group
    membership and a scope row)." (provisioning and the app need changes too).
  - "Single tenant, single process: runs execute in the API process with bounded concurrency,
    and a long report holds a database connection while it streams." (no run cap; connections
    are taken per query).
  - "A cancelled run is recorded as an error, with no queries." (no cost either; a crash leaves
    the run `running`).

### Other files

Reworded 2026-12-07:

| File | Original wording |
|---|---|
| `AGENTS.md` | heading "Layout and ownership"; contract column of the shared-types row: "orchestrator only"; "Contract files change only through the orchestrator. If your work needs a contract change, say so in your report instead of editing it."; layout row "`docs/library-notes/`" |
| `Makefile` | "agreement of the LLM judge with the 15 hand-labeled cases" |
| ADR 0007 | title "Evals: gold SQL written by agents that do not work on the agent graph"; "are written and checked by the seed-data workstream, which never edits `src/analyst/agent/`." |
| ADR 0010 | "`generator.generate` stays the public entry point ...; `generator.py` keeps `Dataset`, ..." |
| ADR 0020 | "Synonyms that were verbatim phrases of a test question (a first tuning pass added some, plus a misleading "inactive accounts") were removed in review, but the set is small and its authors also tuned the YAML"; "Before tuning the YAML (descriptions and synonyms as first written):"; "After adding synonyms and descriptions where retrieval missed (final state):"; heading "Review follow-ups" |
| ADR 0021 | "No metric template needed fixing: all 16 metrics (and the MRR series), plus both verified queries, parsed, resolved and executed unchanged. Only descriptions and synonyms were edited, so no metric's meaning moved."; "for the `get_table_details` tool (additive)." |
| ADR 0030 | "Review found a hole:" |
| ADR 0031 | "Finding: Postgres lets"; "Because of the ALTER ROLE finding,"; "`AuditEntry.executed` is an additive field with default `True`, so consumers that only look at executed statements keep working if they filter on it." |
| ADR 0040 | "The `run_sql` result is no longer one JSON document" |
| ADR 0051 | "No new status value is added to the contract." |
| ADR 0053 | "Clients that do not send the header keep the old behaviour." |
| ADR 0063 | title "... spot-checked against hand labels"; "Per-criterion kappa on 3-6 labels" (the counts are 3 to 11) |
| ADR 0064 | "must be proven before the first one" |
| ADR 0066 | "The first real run has no baseline to regress from" |
| ADR 0068 | file name `0068-review-hardening-of-scoring-and-gates.md`; title "Review hardening: exact identifiers, assignment matching, honest gates"; "An independent review of the eval runner found cases where the scorer or a gate gave the wrong answer silently."; "`CompareSpec` is unchanged: a per-case opt-in flag was not needed, so no dataset contract change."; "Thresholds gained two judge fields with defaults, so existing `thresholds.yaml` files load." |
| ADR 0073 | "both are optional for callers, so the service can adopt them later."; "If `Settings` later gains the three fields, `TracingSettings` can be removed." |
| `docs/tracing.md` | "Without the second file, `docker compose up` is exactly as before" |
| `evals/README.md` | "judge vs the 15 hand labels (needs a key)"; "the judge prompt and its hand-labeled check set." |
| `evals/datasets/v1/README.md` | "without looking at the agent"; "(seed 7, container `daa-seed-a`, finance and `app_regional_emea` logins)" |
| `evals/judge/labeled_v1.yaml` | header "Hand-labeled judge spot-check set (judge prompt v1)." |
| `evals/thresholds.yaml` | "overall agreement with the hand labels, Cohen's kappa" |
| `src/analyst/domain.py` | "Changing anything here changes a contract: do it through the orchestrator, not inside one module's work." |
| `src/analyst/evals/judge.py` | "the spot-check against hand labels."; "criterion -> hand label" |
| `src/analyst/evals/__main__.py` | `judge-check` help "score the judge against the hand-labeled cases" |
| `tests/unit/test_eval_compare.py` | section comment "review fixes: assignment matching, identifier columns, timestamps" |
| `tests/unit/test_semantic_retrieval.py` | "Synonyms that copied phrases from tests/data/retrieval_cases.yaml were removed (ADR 0020): they made the quality floor measure the copy. Keep them out." |

Corrected 2026-12-09, where the text disagreed with the code: ADR 0002 "Adding a role means a
login, a group membership and a `role_scope` row, no code."; ADR 0072 "installs use
`uv sync --frozen`" (the workflows use `--locked`). ADR 0002 also gained the region-scoped and
unscoped tables, ADR 0003 superseded markers for ADR 0030 and 0031, and ADR 0011 the outage
recovery day and the measured duplicate share; nothing was removed from those.
