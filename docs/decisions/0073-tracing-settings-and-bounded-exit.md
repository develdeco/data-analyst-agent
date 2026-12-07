# 0073 - Tracing reads its own env keys and bounds its exit flush

Status: accepted (2026-12-07)

## Context
`Settings` is a contract file and ignores unknown keys, so `LANGFUSE_TRACING_ENABLED`,
`LANGFUSE_PUBLIC_URL` and `LANGFUSE_PROJECT_ID` set in `.env` were silently ignored when read
with `os.environ`. The SDK's exit hook flushes with no time bound: with Langfuse down, process
exit (and `docker stop`) waited 9 to 12 s.

## Decision
- `tracing/settings.py` holds `TracingSettings`, a pydantic settings class over the same sources
  as `Settings` (process environment, then `.env` and `ENV_FILE`). `create_tracer` reads the
  three keys from it; `env_file` can be overridden for tests.
- `LangfuseTracer.create` unregisters the SDK's atexit hook and registers `shutdown`, which runs
  the SDK shutdown in a daemon thread and waits at most 2 s.
- `Tracer.run` takes an optional `user_name` (trace user, role as fallback) and `TraceHandle`
  has `update(output=...)`; both are optional for callers, so the service can adopt them later.
- The OTel service name defaults to `data-analyst-agent`.

## Consequences
Up to 2 s of unflushed spans can be dropped at exit when Langfuse is down. If `Settings` later
gains the three fields, `TracingSettings` can be removed.
