# 0005 - Follow-ups: each run is a fresh model conversation seeded with thread history

Status: accepted (2026-12-07)

## Context
Follow-ups ("break that down by plan", "only enterprise accounts") need the previous
question, SQL and answer. Replaying whole earlier tool conversations grows cost every
turn, and preserved thinking ties replayed thinking blocks to one model and prefix.

## Decision
A thread is a list of runs in the app-state DB. Each new run starts a new model
conversation whose first user message carries the user's role, the last few turns
(question, answer, assumptions, primary SQL, any clarifying question) and the new
question. The system prompt and tool list are identical for every run (cacheable).

## Consequences
Bounded cost per turn and stable prompt caching. The model sees earlier SQL, not earlier
raw rows; it re-runs queries when it needs data. A thread belongs to one role.
