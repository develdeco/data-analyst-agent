# 0051 - Runs interrupted at the HTTP edge are recorded as errors

Status: accepted (2026-12-07)

## Context
`AnalystService` saves a run as `running` when it starts and writes the final summary only
after the graph finishes. When the browser cancels a question (fetch abort) or the
connection drops, the SSE generator is cancelled, the service cancels its task and the
summary is never written: the run stays `running` in the history forever.

## Decision
`/api/ask` and `/api/reports` relay events through one helper. If the stream ends without a
`run_finished` event, the helper (shielded from the cancellation, in a thread) closes the
service generator and, when the stored run is still `running`, saves it with status
`error` and the answer text "The run was cancelled before it finished." A run the service
already completed is left alone. A cancelled run has status `error`; there is no separate
cancelled status.

## Consequences
A cancelled run shows as an error in the Review history, with its queries missing (the
service only records them at the end). Recording partial queries would need a service
change.
