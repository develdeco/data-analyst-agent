# 0004 - Sync psycopg called through threads from async code

Status: accepted (2026-12-07)

## Context
FastAPI and LangGraph nodes are async. Async psycopg 3 cannot run on the Windows default
Proactor event loop, and this project is developed on Windows and deployed on Linux.

## Decision
Database access (warehouse, app state, retrieval) uses sync psycopg with
`psycopg_pool.ConnectionPool`; async callers use `asyncio.to_thread`. Model calls use the
async Anthropic client.

## Consequences
Works identically on Windows and Linux. Thread-pool size bounds concurrent queries, which
is fine for a single-tenant POC.
