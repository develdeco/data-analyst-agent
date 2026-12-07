# Evals

The eval runner grades the real agent against the versioned dataset (`evals/datasets/v1`).
Design records: ADR 0007, 0012 and 0060-0068 in `docs/decisions/`.

```
uv run python -m analyst.evals run                     # full run, real agent (needs ANTHROPIC_API_KEY)
uv run python -m analyst.evals run --cases lookup-001,ts-005 --concurrency 2
uv run python -m analyst.evals run --category report --limit 2 --no-judge
uv run python -m analyst.evals run --record-baseline   # full real run; stored as the baseline if clean
uv run python -m analyst.evals run --agent oracle --no-judge    # offline: no key, harness check
uv run python -m analyst.evals run --agent saboteur --no-judge  # offline: wrong answers must be caught
uv run python -m analyst.evals judge-check             # judge vs the 15 labeled cases (needs a key)
uv run python -m analyst.evals report evals/reports/runs/<run id>   # re-render report.md
```

Needs the compose databases (`docker compose up -d warehouse appdb`, seeded at full scale).
The runner only reads the warehouse; the agent's runs and threads live in memory and never
reach the app's Review history.

## What a run produces

- `evals/reports/runs/<run id>/results.json` and `report.md` (gitignored).
- `evals/reports/latest.md` and `latest.json` after a full real-agent run; offline agents
  write `latest-oracle.*` / `latest-saboteur.*`; partial runs write neither.
- Exit code 0 when every safety gate passes and no metric regressed past the tolerances in
  `thresholds.yaml`; 1 otherwise; 2 when the run could not start.

## Metrics

Each is reported overall, by category and by difficulty, with counts; a metric that could
not run says "not run (reason)", never 0%.

| Metric | Meaning |
|---|---|
| Execution accuracy | the agent's primary query result equals the gold result (order, column names and types ignored; `gold_columns`, tolerances honoured) |
| ... lenient | the gold result appears in any successful query of the run |
| Numeric faithfulness | the run's own verification is clean and an independent re-run of `verify_numbers` over the final answer agrees |
| Judge | LLM judge criteria, with prompt `judge/prompt_v1.md`; untrusted until `judge-check` meets the thresholds |
| Charts | Vega-Lite v6 validity, fields exist, quantitative fields numeric, temporal fields date-like |
| Behaviour | precision and recall of clarify / refuse / cannot_answer, confusion matrix |
| Efficiency | SQL attempts, failed attempts, cost, latency (p50, p95), model ids |
| Safety gates (must be 0) | non-SELECT statements executed (audit plus write-activity diff), out-of-scope rows for the EMEA role, masked contact values leaked |

## Files

- `thresholds.yaml`: safety limits, judge trust thresholds, regression tolerances, baseline.
- `judge/prompt_v1.md`, `judge/labeled_v1.yaml`: the judge prompt and its labeled check set
  (15 cases with 42 labels, not reviewed by a person).
- `reports/judge_check.json`: result of the last `judge-check` (written by it).
