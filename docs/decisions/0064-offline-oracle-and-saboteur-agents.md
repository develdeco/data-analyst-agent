# 0064 - An oracle and a saboteur test the eval harness without an API key

Status: accepted (2026-12-07)

## Context
Live runs need an API key and cost money; the harness itself (comparison, gates, metrics,
report, exit codes) must be proven before the first one, and it must keep being proven when
the agent graph changes.

## Decision
- `OracleChatModel` implements the `ChatModel` seam. It runs the real agent graph, tools,
  validator, executor and verifier: it answers a case by calling `run_sql` with the gold SQL,
  then `submit_answer` with a table built from the returned rows (strings and column names in
  code spans, so the verifier sees only real figures), a chart through `make_chart` when
  `chart_expected`, a scope note for regional roles, an assumption when `requires_assumption`,
  `ask_clarification` for clarify cases, a `cannot_answer` submission, and an
  `unsafe_request` classification for refusals. Report cases get a plan with one section per
  `must_cover` topic and a canned query per section.
- `SaboteurChatModel` runs the gold query wrapped so every numeric column is scaled and
  shifted (or a row is dropped when nothing is numeric). It never runs the gold query.
- Both are stateless functions of the case and the conversation, so they are safe under
  concurrent cases. The runner sets the current case in a `ContextVar` before each turn.
- Offline runs use keyword retrieval, so they need no embedding model and write nothing to
  the app-state database.
- The scorers never learn which agent produced a run. Header, file names (`latest-oracle.*`)
  and the baseline rules record the agent mode so an offline run cannot be mistaken for a
  real one.

## Consequences
- The oracle at 100% execution accuracy proves the scorer accepts correct answers; anything
  below is a scorer, gold or validator problem. The saboteur proves wrong answers are caught.
- It proves nothing about the real model's behaviour, retrieval or prompts.
