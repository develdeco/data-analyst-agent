# 0042 - The router's unsafe verdict is enforced in the graph, not left to the analyst

Status: accepted (2026-12-07)

## Context
Refusing writes and access-control bypass must be reliable. A model that reaches the
analyst node may still be talked into trying a tool, and one that mixes a refusal with a
read-only answer may label the result `answered`.

## Decision
- Classifier intent `unsafe_request` without a read-only part goes to a `refuse` node: a
  fixed reply with status `refused`, no analyst model call, no tool, no SQL.
- With `has_read_only_part` the request goes to the analyst with an explicit note to refuse
  the write and answer only the read-only part. The finalize node turns any `answered`
  status into `refused` for runs the router flagged, so the status is reliable while the
  read-only content stays in the answer.
- The validator and database role still stop writes if the model tries anyway.
- A reply to our own clarifying question that the classifier calls `out_of_scope` is
  treated as a data question: it is a continuation by construction.

## Consequences
A classifier miss (an unsafe request typed as `data_question`) is still caught by the
system prompt and the three SQL safety layers, not by this node.
