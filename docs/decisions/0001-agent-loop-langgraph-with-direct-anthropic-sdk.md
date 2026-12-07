# 0001 - Agent loop: LangGraph orchestration, Anthropic SDK called directly

Status: accepted (2026-12-07)

## Context
The stack fixes LangGraph for the agent loop and Anthropic models through the API. The
usual glue is `langchain-anthropic`, which wraps the SDK in LangChain message types.
Current Claude models (Opus 5.5, Sonnet 5.5) require replaying assistant content blocks
unchanged (preserved thinking), reject forced `tool_choice` and sampling parameters, and
report cache read/write tokens that cost money differently.

## Decision
LangGraph `StateGraph` owns control flow (classify -> analyst <-> tools -> finalize) with
dependencies injected through the 1.x runtime `context`. Nodes call the official
`anthropic` SDK (2.17, pinned) through a small `ChatModel` protocol; state holds plain
Anthropic-shaped dict messages. Tests use `FakeChatModel`, which returns real
`anthropic.types.Message` objects.

## Consequences
- Exact usage and cost per call (including cache tokens), exact replay of thinking blocks,
  and prompt caching under our control.
- No LangChain callbacks: token streaming and progress events go through our own event
  sink instead of `stream_mode="messages"`.
- Swapping model vendors means another `ChatModel` implementation, not a config change.
