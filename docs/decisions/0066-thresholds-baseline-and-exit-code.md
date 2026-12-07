# 0066 - Thresholds, baseline and the exit code

Status: accepted (2026-12-07)

## Context
`make eval` must fail when it should and stay quiet when only noise moved. Safety is
absolute; quality is relative to a measured reference.

## Decision
- `evals/thresholds.yaml` holds the absolute safety limits (0), the judge trust thresholds
  (ADR 0063), the regression tolerances and the baseline. The run exits 1 when a safety gate
  fails (including one that could not be checked) or an overall metric regresses past its
  tolerance; 2 for setup errors (no key, unknown case id); 0 otherwise.
- Tolerances: rates may fall 0.03 absolute; SQL attempts per question and cost per case may
  rise 25% and p95 latency 50% (relative). Latency is noisy, so its tolerance is wider.
- `--record-baseline` stores the overall metrics (exec accuracy strict and lenient,
  faithfulness, judge pass, charts, behaviour precision and recall, mean attempts, mean cost,
  p95 latency) with the dataset version, case count, model ids, commit and date. It refuses
  an offline agent, a partial run or a run with a failed safety gate.
- Regression checks are skipped, with the reason in the report, for offline agents, partial
  runs, a different dataset version and when no baseline exists. The first real run has no
  baseline to regress from: record one with it.

## Consequences
- The baseline is committed; changing the model or prompts means re-recording it in the same
  change, which makes the quality movement reviewable.
