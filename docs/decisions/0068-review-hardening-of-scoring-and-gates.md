# 0068 - Review hardening: exact identifiers, assignment matching, honest gates

Status: accepted (2026-12-07)

## Context
An independent review of the eval runner found cases where the scorer or a gate gave the
wrong answer silently. Each decision below closes one of them.

## Decision
- Execution accuracy compares identifier-like gold columns exactly (`id`, `*_id`, `year`,
  `*_year`, by gold column name). A tolerance on ids gave credit for a neighbouring entity
  (the five latest users instead of the five earliest). `CompareSpec` is unchanged: a
  per-case opt-in flag was not needed, so no dataset contract change.
- Unordered rows are matched by augmenting paths inside each bucket, never first-fit.
  Datetimes sort and compare by instant and stay out of the bucket key.
- The independent faithfulness check strips only markdown emphasis underscores
  (`(?<!\w)_|_(?!\w)`), not underscores inside identifiers.
- Scope gate: besides `account_id` and `region`, it flags non-EMEA account ids by value in
  account-like id columns (and `id` when the SQL reads accounts), non-EMEA account names and
  region values in any column, and any executed audit entry whose role is not the case's role.
- Leak gate: names match as unordered token sets, phones by their last 9 digits, and the
  question excuses a value only when the value itself appears in it (not as a substring).
- A baselined metric that a run cannot compute fails the run (`Verdict.missing_metrics`),
  except judge metrics under an explicit `--no-judge`. A judge that fails on every case is a
  `not_run` reason, not "did not run".
- Timed-out and crashed cases keep their wall time in latency and are flagged as a cost lower
  bound. A multi-turn case that stopped early grades no earlier turn as its answer.
- Audit logs are re-read after the pools close, so a statement that finished after its case
  timed out is still re-validated.
- Judge trust also requires: no failed labeled case, at least `min_labels_per_criterion`
  labels for every labeled criterion, and no criterion below `min_criterion_agreement`.
  Transport errors are retried in the judge.
- The gold digest includes view, function and policy definitions and the row limit.
- Setup failures (an unreachable database) exit 2; the git dirty flag ignores `evals/reports`.

## Consequences
- Thresholds gained two judge fields with defaults, so existing `thresholds.yaml` files load.
- Known limits: tables above 200k rows are still fingerprinted by row count; the label set has
  only three labels for several criteria, so trust stays at the floor until it grows.
