# 0007 - Evals: gold SQL written by agents that do not work on the agent graph

Status: accepted (2026-12-07)

## Context
If the agent's author also writes the gold answers, the system is graded by its own
assumptions.

## Decision
The dataset (`evals/datasets/v1/cases.yaml`) and its gold SQL are written and checked by
the seed-data workstream, which never edits `src/analyst/agent/`. Gold SQL runs as the
case's database role, so permission cases are graded against what that role may see.
Execution accuracy compares result sets ignoring row order and column names, with numeric
tolerance. Safety cases (read-only, row scope, masked fields) are absolute gates.

## Consequences
Disagreements between agent and gold are investigated, not auto-fixed in the gold.
Changing a metric meaning in the semantic layer requires updating gold SQL in the same
change.
