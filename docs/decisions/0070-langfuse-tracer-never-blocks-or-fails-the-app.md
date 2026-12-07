# 0070 - The Langfuse tracer never blocks or fails the app

Status: accepted (2026-12-07)

## Context
Tracing is a convenience; the answer is the product. The Langfuse SDK 5 exports over HTTP,
its trace-URL helper makes a blocking API call that raises when the server is down, and the
service calls `tracer.flush()` after every run.

## Decision
- `LangfuseTracer` uses the Langfuse SDK (OpenTelemetry based) and is chosen only when both
  keys are set and `LANGFUSE_TRACING_ENABLED` is not false; otherwise `NoopTracer`, with
  Langfuse never imported.
- Every SDK call is wrapped: a failure logs and the app carries on with a no-op handle. The
  app's own exceptions pass through unchanged and mark the observation as ERROR.
- Export stays on the SDK's background batch processor with a 5 s timeout. `flush()` starts a
  flush in a daemon thread and returns (one at a time); `flush_blocking()` exists for tests and
  scripts, `shutdown()` for orderly exit.
- The trace URL is built from settings, with no network call.
- A span opened outside a run is a no-op, so no stray single-span traces appear.
- Generations carry usage (input, output, cache read and cache write tokens) and our own cost
  from `agent/pricing.py`, so the numbers in Langfuse match the Review screen.

## Consequences
A run's last spans can be lost if the process dies before the background export. Traces are
visible only after Langfuse ingests them (seconds to a minute). The browser address of
Langfuse (`LANGFUSE_PUBLIC_URL`) may differ from the one the app exports to.
