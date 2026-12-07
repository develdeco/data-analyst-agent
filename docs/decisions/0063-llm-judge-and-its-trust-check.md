# 0063 - The LLM judge is versioned, structured and spot-checked against labeled cases

Status: accepted (2026-12-07)

## Context
Execution accuracy cannot grade clarifications, refusals, stated assumptions, scope
statements or reports. An LLM judge can, but its scores are only as good as its agreement
with a human, and a changed prompt or model silently changes every score.

## Decision
- The prompt lives in `evals/judge/prompt_v1.md`; the version is part of every report and of
  the judge-check record. The judge model comes from `settings.judge_model`; the call goes
  through `ChatModel.parse` with the `JudgeVerdict` model, rationale first, then one boolean
  per criterion: `addresses_question`, `states_assumptions`, `handles_expected_behaviour`,
  `no_unsupported_claims` and, for reports, `covers_must_cover`, `matches_reference`,
  `well_structured`. The harness decides which criteria apply to a case (reports add three);
  the model always returns all of them and the rest are ignored. A case passes when every
  applicable criterion passes. A refusal or error from the judge is "no verdict", not a fail.
- Prompt-injection text inside the answer or results is declared material to grade, not
  instructions.
- `evals/judge/labeled_v1.yaml` holds 15 question and answer pairs written to pass or fail
  specific criteria by construction; each labels only the criteria it was built for, and
  every criterion has both a pass and a fail example. `judge-check` reports agreement and
  Cohen's kappa per criterion and pooled, and writes `evals/reports/judge_check.json`.
- Trust threshold (in `evals/thresholds.yaml`): pooled agreement >= 0.80 and kappa >= 0.40
  (moderate agreement; with 40 or so labels a stricter kappa is noise). The report marks the
  judge columns "untrusted" when no check is on record, when it used another prompt version
  or judge model, or when it is below the thresholds. Untrusted scores are still shown.

## Consequences
- The check needs the real judge model: it cannot run in CI without a key. Tests script the
  verdicts with `FakeChatModel`.
- Per-criterion kappa on 3 to 11 labels (3 for four of the seven criteria) is indicative only;
  the pooled figure gates trust.
- The 15 labeled cases are not reviewed by a person, so agreement with them is not agreement
  with a human.
