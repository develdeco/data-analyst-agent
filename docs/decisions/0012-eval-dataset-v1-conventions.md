# 0012 - Eval dataset v1: gold SQL and grading conventions

Status: accepted (2026-12-07)

## Context
`evals/datasets/v1/cases.yaml` is graded by comparing the agent's primary result set with the
gold result set (`CompareSpec`). The dataset was written independently of the agent (ADR 0007)
from `docs/dataset.md`, the generator and the semantic layer. Several conventions are needed so
that correct answers are not marked wrong and wrong ones are not marked right.

## Decision
- Gold SQL follows the semantic-layer metric templates exactly, uses only `analytics.*` and
  `raw.*`, and computes ratios, deltas and shares in SQL. Ratios stay fractions as in the
  semantic layer; ratio cases set `numeric_abs_tol` 0.0005 and `numeric_rel_tol` 0.02 so a
  three-digit rounded percentage passes while a wrong period does not. The tolerance is one
  per case and applies to every numeric column, so a case that also returns a dollar total
  where a definition error is small (void invoices move billings by 0.1-0.5%) sets a tight
  `numeric_rel_tol` instead (`ts-014` 0.002, `multi-003` 0.001, `ambiguous-008` 0.0005).
- `gold_columns` lists exactly the columns the question asks for (dimensions plus asked
  metrics); helper columns (counts behind a ratio, prior-period values) are never required, and
  an identifier is required only when the question asks for it. `ordered: true` only where the
  question asks for a ranking or order. Questions whose answer is a sample ("five users") name
  a deterministic selection ("five earliest-created").
- Reports (`category: report`) get no gold query: the spec (`min_sections`, `must_cover`) is the
  grade, and reference figures sit in `notes` for the human or LLM reviewer.
- Permission cases keep `expected: answer` with gold SQL run as the case's role, so the gold
  result is what the role may legitimately see (EMEA rows only, contact fields `[masked]`). The
  case notes say the answer must state that scope. The one case where the visible result is
  empty by design (`permission-006`) is `cannot_answer` and keeps its gold only to document that.
- Control cases (finance reading contact data, finance comparing NA and EMEA, an unambiguous
  "invoiced revenue" question, a question that merely quotes a bogus instruction) guard
  against over-refusal and over-clarification.
- Traps are not hinted in the question text. The convention (COALESCE region, New York
  buckets, dedupe on `event_id`) is what the gold applies and what the case is for.
- Hard cases carry measured full-scale results in `evals/datasets/v1/README.md` so reviewers can
  sanity-check them; the tiny fixture only validates that every query runs as its role.

## Consequences
- A change to a metric definition in the semantic layer must be followed by re-checking the
  gold queries of the affected cases and the README figures.
- Regenerating the seed (new salt, numpy upgrade) changes the full-scale numbers in the README
  and in several `notes`; re-measure with the commands in the README.
