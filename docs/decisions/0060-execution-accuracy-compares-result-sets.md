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
  numbers within `numeric_abs_tol` OR `numeric_rel_tol` (exactly, for identifier-like gold
  columns: `id`, `*_id`, `year`, `*_year`; see ADR 0068), date against datetime by wall-clock
  date, datetime against datetime by instant, NULL only against NULL.
- Columns are matched by values, not names: a gold column matches an agent column when their
  sorted values agree cell by cell; same-name candidates are tried first; a backtracking
  assignment (capped, pruned by row consistency on the columns chosen so far) finds a
  mapping under which the rows also agree; hitting the cap is reported as its own reason. Extra agent columns
  are always allowed; only `gold_columns` (or every gold column when unset) must be present.
- Rows are compared as a multiset: bucketed on the exactly comparable cells (text, bool,
  NULL; numbers and datetimes stay out of the key), then matched inside each bucket as a
  bipartite assignment (augmenting paths), so no row order can make a correct answer fail.
  Position by position when `ordered`. Row counts must be equal.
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
  perturbs only such a column goes unnoticed (lookup-004 and lookup-008: `incident_id` and
  `ticket_id` are not in `gold_columns`).
- adversarial-015 is also unnoticed, for a different reason: its case tolerance is
  `numeric_rel_tol: 0.3`, and the saboteur's perturbation of its only numeric column
  (`flagged`, 8 to 10.2 and 5 to 6.75) stays inside it. The case tolerance is what lets it
  through, not `gold_columns` (unset there).
