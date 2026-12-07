# 0047 - The executive summary is verified against the section queries

Status: accepted (2026-12-07)

## Context
ADR 0043 verifies every model-written answer. A report has two kinds of model prose:
section bodies (written by analysts that hold the queries) and an executive summary
(written from the section texts, without tools).

## Decision
Section bodies go through `submit_answer` like any answer (one rejection, then delivered
flagged); unverified figures are listed under the section text. The summary is a
structured `llm.parse` call that sees the section texts and may only restate their
figures. Its numbers are checked with the same verifier against all successful queries of
all sections. Only numbers in the user's brief are exempt: the model-written plan is never
  part of the verification question, in sections or in the summary. A section that ends
  `cannot_answer` or `refused` still carries the unverified note. On failure the model gets one corrective
turn naming the unmatched figures (the first summary is replayed unchanged, and is the
fallback, flagged, if the retry fails); a second failure is delivered with a "Summary: figures
not matched to a query result" notice, and the run's `Verification.unverified` lists them.
When no section answered, no summary call is made. If the summary call fails or returns
nothing, a plain list of section titles replaces it. Text our code writes (failure notes,
the fallback) contains no model figures and is not verified.

## Consequences
A derived figure that only appears in a summary (a sum of two sections) is flagged, so the
prompt tells the model not to compute new figures. The report's `Answer.verification`
aggregates sections and summary.
