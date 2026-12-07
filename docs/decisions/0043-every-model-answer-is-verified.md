# 0043 - Every model-written answer goes through one verified path

Status: accepted (2026-12-07)

## Context
ADR 0006 delivers answers after the numeric check. The text-only fallback (model answers
without calling `submit_answer`) built its own `Answer` and skipped the single rejection
round, and the rejection applied to status `answered` only.

## Decision
`ToolRunner.build_answer` is the only constructor of model-written answers. It verifies the
prose against this run's successful queries, links only known query and chart ids, adds a
chart's query to the answer, and defaults `primary_query_id` to the last successful query for
`answered`. `submit_answer` rejects once for any status when numbers are unverified; the
second submission is delivered with `Verification.unverified` set (the UI warns). The
text-only fallback is nudged once, then delivered through `build_answer`. Answers composed by
our own code (refusal, blocker, budget, model failure) contain no model figures and are not
verified. `submit_answer` accepts only `answered | cannot_answer | refused`.

## Consequences
No path delivers a model-written answer without a verification result.
