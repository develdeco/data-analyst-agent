# 0060 - Execution accuracy compares result sets by values, with a lenient companion

Status: accepted (2026-12-07)

## Context
A correct answer can be written many ways: other column names, other column order, other
row order, helper columns, `4534942.5` as `Decimal`, float or text, a month as `date`,
timestamp or ISO string. The dataset conventions (ADR 0012) already say what must be
present (`gold_columns`), what is ordered, and what tolerance applies. The scorer must
implement them exactly and must not give credit for a wrong figure or take it away for a
formatting difference.

## Decision
- `evals/compare.py` normalises every cell (NULL, bool, number from int/float/Decimal/numeric
  text, date and datetime from objects or ISO text, case-folded text) and matches cells:
  numbers within `numeric_abs_tol` OR `numeric_rel_tol`, date against datetime by wall-clock
  date, datetime against datetime by instant, NULL only against NULL.
- Columns are matched by values, not names: a gold column matches an agent column when their
  sorted values agree cell by cell; same-name candidates are tried first; a backtracking
  assignment (capped) finds a mapping under which the rows also agree. Extra agent columns
  are always allowed; only `gold_columns` (or every gold column when unset) must be present.
- Rows are compared as a multiset through a bucket on the non-numeric cells, or position by
  position when `ordered`. Row counts must be equal.
- Strict accuracy compares `Answer.primary_query_id` with gold. A lenient variant accepts
  the gold result in any successful query of the run, to separate "wrong final query" from
  "never computed".
- A case with `accept_clarification` where the agent asked is not applicable (neither right
  nor wrong). A case whose gold query fails is not applicable and is listed under "Gold SQL
  problems" in the report; it is never scored as an agent failure.

## Consequences
- The ratio convention is strict: 1.36 against gold 0.0136 fails.
- A tolerance in the case spec applies to every numeric column, as ADR 0012 says.
- A numeric helper column excluded from `gold_columns` is not graded, so a saboteur that
  perturbs only such a column goes unnoticed (3 of 115 cases on v1).
