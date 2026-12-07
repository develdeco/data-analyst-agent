# 0021 - The semantic layer is tested against the views and the database

Status: accepted (2026-12-07)

## Context
Metric templates and verified queries are the contract eval gold SQL follows. A column renamed
in a view, a typo in a template, or a placeholder without a value would only surface when the
agent happens to use that metric.

## Decision
- `analyst.semantic.templates` renders `{placeholders}` with `SAMPLE_PARAMS`; a missing value
  raises `KeyError` naming the placeholder.
- Unit tests (no Docker): every template and verified query parses with sqlglot (postgres);
  sqlglot's column qualifier resolves every column against the layer's tables and rejects
  unknown ones; every referenced table is a layer table; the layer's tables and columns equal
  the views in `030_views.sql` exactly and in order; joins, dimension expressions, metric
  breakdown dimensions and ambiguous-term candidates point at real columns, metrics or
  dimensions; the sensitive flags are exactly the masked contact fields.
- An integration test executes every rendered metric template, series template and verified
  query as the finance role through `GuardedExecutor` against the Testcontainers warehouse.
- `SemanticLayer.table_details(name)` returns columns (type, description, synonyms, sensitive),
  primary key, grain and joins for the `get_table_details` tool (additive).

## Consequences
- No metric template needed fixing: all 16 metrics (and the MRR series), plus both verified
  queries, parsed, resolved and executed unchanged. Only descriptions and synonyms were edited,
  so no metric's meaning moved.
- Changing a view or the layer without the other fails a unit test immediately.
- The tiny seed may return NULL for some metrics; the integration test asserts execution, and
  non-NULL results only for mrr, arr, active_accounts and billings.
