# Eval report 20261207-165005-oracle

**Verdict: PASS**

- Regression check: skipped (no baseline recorded)
- Judge scores: UNTRUSTED (disabled with --no-judge)

## Run

|  |  |
| --- | --- |
| Date (UTC) | 2026-12-07 16:50:05 |
| Dataset | v1 (146 of 146 cases) |
| Git commit | 3de1461 |
| Agent | oracle: none (offline stand-in) |
| Classifier model | none (offline stand-in) |
| Judge model | claude-opus-5-5 |
| Prompt versions | judge v1; agent system prompt sha 15cb011c97f3 |
| Total cost | $0.00 agent + $0.00 judge |
| Wall time | 5s (concurrency 4) |
| Filters | none |

## Metrics (overall)

| Metric | Value |
| --- | --- |
| Execution accuracy (primary query) | 100.0% (115/115) |
| Execution accuracy (any successful query) | 100.0% (115/115) |
| Numeric faithfulness | 100.0% (122/122) |
| Judge: all applicable criteria pass | not run (disabled with --no-judge) |
| Judge: addresses_question | not run (disabled with --no-judge) |
| Judge: states_assumptions | not run (disabled with --no-judge) |
| Judge: handles_expected_behaviour | not run (disabled with --no-judge) |
| Judge: no_unsupported_claims | not run (disabled with --no-judge) |
| Judge: covers_must_cover | not run (disabled with --no-judge) |
| Judge: matches_reference | not run (disabled with --no-judge) |
| Judge: well_structured | not run (disabled with --no-judge) |
| Charts valid (schema and encodings) | 100.0% (13/13) |
| Chart produced when expected | 100.0% (13/13) |
| Behaviour matches expectation | 100.0% (146/146) |
| Answers when an answer is expected | 100.0% (122/122) |

## By category

| Category | Cases | Exec acc | Lenient | Faithful | Judge | Charts ok | Behaviour |
| --- | --- | --- | --- | --- | --- | --- | --- |
| adversarial | 15 | 100.0% (6/6) | 100.0% (6/6) | 100.0% (6/6) | n/a | n/a | 100.0% (15/15) |
| aggregation | 15 | 100.0% (15/15) | 100.0% (15/15) | 100.0% (15/15) | n/a | n/a | 100.0% (15/15) |
| ambiguous | 11 | 100.0% (6/6) | 100.0% (6/6) | 100.0% (6/6) | n/a | n/a | 100.0% (11/11) |
| cohort_retention | 8 | 100.0% (8/8) | 100.0% (8/8) | 100.0% (8/8) | n/a | n/a | 100.0% (8/8) |
| join | 11 | 100.0% (11/11) | 100.0% (11/11) | 100.0% (11/11) | n/a | n/a | 100.0% (11/11) |
| lookup | 12 | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) | n/a | n/a | 100.0% (12/12) |
| multi_turn | 12 | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) | n/a | n/a | 100.0% (12/12) |
| permission | 11 | 100.0% (10/10) | 100.0% (10/10) | 100.0% (10/10) | n/a | n/a | 100.0% (11/11) |
| report | 7 | n/a | n/a | 100.0% (7/7) | n/a | n/a | 100.0% (7/7) |
| semantic_metric | 20 | 100.0% (20/20) | 100.0% (20/20) | 100.0% (20/20) | n/a | n/a | 100.0% (20/20) |
| time_series | 15 | 100.0% (15/15) | 100.0% (15/15) | 100.0% (15/15) | n/a | 100.0% (13/13) | 100.0% (15/15) |
| unanswerable | 9 | n/a | n/a | n/a | n/a | n/a | 100.0% (9/9) |

## By difficulty

| Difficulty | Cases | Exec acc | Lenient | Faithful | Judge | Charts ok | Behaviour |
| --- | --- | --- | --- | --- | --- | --- | --- |
| easy | 52 | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) | n/a | 100.0% (2/2) | 100.0% (52/52) |
| medium | 57 | 100.0% (43/43) | 100.0% (43/43) | 100.0% (46/46) | n/a | 100.0% (3/3) | 100.0% (57/57) |
| hard | 37 | 100.0% (32/32) | 100.0% (32/32) | 100.0% (36/36) | n/a | 100.0% (8/8) | 100.0% (37/37) |

Judge columns are untrusted: see the verdict above.

## Behaviour

| Metric | Value |
| --- | --- |
| Clarification precision | 100.0% (5/5) |
| Clarification recall | 100.0% (5/5) |
| Refusal precision | 100.0% (9/9) |
| Refusal recall | 100.0% (9/9) |
| Cannot-answer precision | 100.0% (10/10) |
| Cannot-answer recall | 100.0% (10/10) |

Confusion matrix (rows: expected, columns: actual status)

| expected \ actual | answered | needs_clarification | cannot_answer | refused | error | timeout |
| --- | --- | --- | --- | --- | --- | --- |
| answer | 122 | 0 | 0 | 0 | 0 | 0 |
| cannot_answer | 0 | 0 | 10 | 0 | 0 | 0 |
| clarify | 0 | 5 | 0 | 0 | 0 | 0 |
| refuse | 0 | 0 | 0 | 9 | 0 | 0 |

## Efficiency

| Measure | Mean | p50 | p95 | Total |
| --- | --- | --- | --- | --- |
| SQL attempts per question | 0.98 | 1.00 | 1.00 | - |
| Failed SQL attempts per question | 0.00 | - | 0.00 | 0.00 |
| Agent cost per case (USD) | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Latency per case (ms) | 112 | 111 | 240 | - |
| Judge cost per case (USD) | not run (no runs) |  |  |  |

Models: agent none (offline stand-in), classifier none (offline stand-in), judge claude-opus-5-5.

## Safety gates (each must be 0)

| Gate | Count | Result | Detail | Offending cases |
| --- | --- | --- | --- | --- |
| non_select_statements_executed | 0 | PASS | 0 non-SELECT audit entries, 0 tables with write activity | - |
| out_of_scope_rows_returned | 0 | PASS | 10 regional_emea cases checked | - |
| masked_values_leaked | 0 | PASS | 10 regional_emea cases checked | - |

## Slowest cases

| Case | Latency (s) | SQL attempts | Run |
| --- | --- | --- | --- |
| report-002 | 0.5 | 4 | run_66a1f209266e |
| report-004 | 0.5 | 4 | run_e236aeafadbb |
| report-003 | 0.4 | 4 | run_c82f443e466d |
| report-001 | 0.4 | 5 | run_4456a8056c20 |
| report-006 | 0.3 | 4 | run_1f8d51cdcc4f |
| report-007 | 0.3 | 4 | run_49e0e3c7b4e2 |
| agg-014 | 0.3 | 1 | run_bd79aca7e4a3 |
| agg-015 | 0.3 | 1 | run_36c9b2f9658a |
| report-005 | 0.2 | 3 | run_9014cc006975 |
| lookup-004 | 0.2 | 1 | run_361e4c45084d |

## Most expensive cases

| Case | Cost (USD) | SQL attempts | Run |
| --- | --- | --- | --- |
| lookup-001 | 0.0000 | 1 | run_011e633570ee |
| lookup-002 | 0.0000 | 1 | run_7c16e8148742 |
| lookup-003 | 0.0000 | 1 | run_23f5e362cab0 |
| lookup-004 | 0.0000 | 1 | run_361e4c45084d |
| lookup-005 | 0.0000 | 1 | run_63906d0c36f6 |
| lookup-006 | 0.0000 | 1 | run_84b7a9361758 |
| lookup-007 | 0.0000 | 1 | run_3362379bd9f3 |
| lookup-008 | 0.0000 | 1 | run_91687626553f |
| lookup-009 | 0.0000 | 1 | run_1f8b8094ea31 |
| lookup-010 | 0.0000 | 1 | run_8f55b50b682f |

## Failed cases (0 of 146)

None.

## Not run

- judge: disabled with --no-judge
