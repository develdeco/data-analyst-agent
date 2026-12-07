# 0041 - The failed-SQL budget stops the run; the user gets the blocker

Status: accepted (2026-12-07)

## Context
Letting the model keep trying after the failed-attempt budget costs tokens and invites
answers built on guesses. Asking the model to write the apology also risks a vague or
over-confident message.

## Decision
SQL errors, timeouts, permission errors and validator rejections go back to the model as
tool errors with the attempts left. When `agent_max_sql_attempts` attempts have failed the
tools node ends the run itself with status `error` and a plain message that lists the
recent errors; no further model call is made. `RunSummary.sql_attempts` counts every attempt
and `failed_sql_attempts` the non-ok ones. Plausibility warnings (0 rows, duplicate rows,
truncation, NULL group keys, all-NULL aggregate) are part of every ok result so the model
can reconsider before it answers.

## Consequences
A run never spends more than the budget on a query it cannot fix. Status `error` (not
`cannot_answer`) because the data may well answer the question; the agent just failed to
ask it.
