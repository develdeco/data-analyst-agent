# 0065 - A metric that could not run says so; it is never a zero

Status: accepted (2026-12-07)

## Context
`--no-judge`, an unavailable judge, a category with no chart cases or a run where the agent
never clarified all leave a metric without observations. Printing 0% reads as a regression
and 100% as a pass; both are wrong.

## Decision
- Every metric is a rate cell (value, successes, applicable cases) or a numeric cell (mean,
  p50, p95, total) computed from per-case observations; a case contributes only when the
  metric applies to it. With no observations the value is `None` with a note, and the report
  prints "not run (<reason>)" (or "n/a" in the compact group tables). Run-level reasons
  (`--no-judge`, no judge model for an offline agent) come from the runner.
- Precision of a behaviour counts the cases the agent predicted it for; recall counts the
  cases that expected it. A clarification on an `accept_clarification` case is neutral.
- Baselines and regression checks skip metrics without a value.
- Efficiency counts only cases that ran; SQL attempts are those of the graded (last) turn,
  cost and latency are summed over all turns of the case. Judge cost is reported apart.

## Consequences
- Group tables are wide; the reasons live in the overall tables and the "Not run" section.
