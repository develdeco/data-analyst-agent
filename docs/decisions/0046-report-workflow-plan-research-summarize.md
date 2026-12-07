# 0046 - Report workflow: plan, parallel section research, summary, assembly

Status: accepted (2026-12-07)

## Context
`AnalystService.report` must turn a brief into a multi-section document, stream
progress, survive a failing section and keep every number traceable to a query.

## Decision
A LangGraph graph `plan -> research (Send per section) -> summarize -> assemble`:
- **Plan**: one structured `llm.parse` call (`agent_model`) returns a `ReportPlan`
  (title, sections with goal, questions and semantic-layer metric names). The planner
  prompt carries the metric list, tables and calendar, and is byte-stable. Size is
  checked in code, not in the JSON schema: outside 3-6 sections the model gets one
  corrective retry that replays the model's previous turn exactly as returned; still more
  than 6 is cut to 6, fewer than 3 is a planning failure. If the retry itself fails or is
  refused, the first plan is used when it has at least 3 sections (trimmed to 6). Unknown metric names are dropped. If
  no plan can be made (refusal, model failure, no sections) there is no report: the run
  ends with status `error`, an `AnswerReady(error)` carrying the reason, and `RunFinished`.
- **Research**: each section runs the ask flow's analyst loop (same system prompt, tools,
  step and failed-SQL budgets, verified `submit_answer`) with its own `ToolRunner`.
  Only the first message differs (report brief, section goal and questions, other section
  titles, ambiguity defaults). `ask_clarification` answers with an error, since nobody can
  reply. Query and chart ids carry a per-section prefix (`s2_q1`, `s2_c1`) so they are
  unique across the report. Sections fan out with `Send`; `max_concurrency=3` on the graph
  config bounds how many run at once.
- **Streaming**: a `SectionSequencer` buffers finished sections and emits `ReportSection`
  events strictly in index order (0-based); events of sections still running (status,
  tool calls, SQL, charts) interleave freely.
- **Failure**: a section ends `error` (blocker, step budget, model failure, crash),
  `refused` or `cannot_answer`; its text says what happened and the report completes. The
  report lists such sections under the summary. The report's run status is `answered` when
  any section answered, else `error`, `refused` or `cannot_answer`; a report is still stored
  when every section failed.
- **Cost**: usage entries are tagged `report_plan`, `section_N` and `report_summary`; the
  run's cost is their sum.

## Consequences
Sections cost one analyst run each (plan for up to six). Sections cannot use each other's
findings; the planner is told to make them independent. Index 0 is the first section; the
UI numbers from 1.
