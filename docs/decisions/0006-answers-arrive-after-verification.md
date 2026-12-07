# 0006 - Stream progress live; deliver the answer after verification

Status: accepted (2026-12-07)

## Context
The Ask screen streams. Streaming the final prose token by token would show numbers
before the faithfulness check has run.

## Decision
SSE streams typed events as they happen: status, narration (model text between tool
calls), tool calls, each SQL attempt with its rows, charts, clarification, then the
answer. The answer is produced through the `submit_answer` tool; its handler runs the
numeric verifier and sends the answer back once if it contains numbers that no result
set holds. Only an accepted (or finally flagged) answer is streamed.

## Consequences
Users never see unverified numbers presented as final. The answer appears as one event
rather than token by token; the run is still visibly progressing throughout.
