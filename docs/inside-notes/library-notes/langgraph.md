# langgraph digest

Installed (verified): langgraph 1.2.25, langgraph-checkpoint 4.3.2, langgraph-prebuilt 1.1.3, langchain-core 1.9.2, anthropic 2.17.0.
Every snippet below was executed against these versions (Python 3.12). Do NOT use langchain-anthropic / langchain message types; the loop below uses plain Anthropic-SDK dicts.

## Imports (all verified)
```python
import operator
from dataclasses import dataclass
from typing import Annotated, TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.types import Send, Command, interrupt, RetryPolicy, TimeoutPolicy
from langgraph.runtime import Runtime, get_runtime
from langgraph.config import get_stream_writer, get_config
from langgraph.checkpoint.memory import InMemorySaver  # NOT MemorySaver (old name)
from langgraph.errors import GraphRecursionError, GraphInterrupt
from langchain_core.runnables import RunnableConfig  # only if a node wants `config`
```

## State, nodes, edges
- State = TypedDict. A key with `Annotated[list, operator.add]` appends; a key without reducer is overwritten (last write wins; two parallel nodes writing the same plain key in one step raises InvalidUpdateError).
- Node = `def f(state) -> dict` (partial update). Optional extra params injected by name/type: `runtime: Runtime[Ctx]`, `config: RunnableConfig`.
- Edges: `g.add_edge(START, "a")`, `g.add_conditional_edges("a", router, ["tools", END])` (router returns node name or END; the 3rd arg list is only for graph drawing/validation but pass it). Terminate with END.
- Nodes can be sync or async, BUT: an async-only node called via sync `invoke/stream` raises `TypeError: No synchronous function provided`. Backend (FastAPI) should use only `ainvoke/astream` with async nodes (sync nodes also work under astream, run in a thread executor).
- `compile(checkpointer=InMemorySaver())`; signature: `compile(checkpointer=None, *, cache, store, interrupt_before, interrupt_after, debug, name, transformers)`.
- `add_node(name, fn, *, retry_policy=, cache_policy=, defer=, metadata=, input_schema=, error_handler=, destinations=, timeout=)` (1.2 adds `error_handler`, `timeout=TimeoutPolicy|float`; timeouts rely on asyncio cancellation, useless for blocking sync code).

## Runtime context (dependency injection) - verified
```python
@dataclass
class Ctx:
    db: object  # any object: pool, tool registry, anthropic.AsyncAnthropic ...
    llm: object


def llm_node(state, runtime: Runtime[Ctx]):
    client = runtime.context.llm


g = StateGraph(State, context_schema=Ctx)
app = g.compile(checkpointer=InMemorySaver())
app.invoke(
    inp, {"configurable": {"thread_id": "t1"}}, context=Ctx(db=obj, llm=obj)
)  # also ainvoke/stream/astream(context=...)
```
- `context=` is a per-call kwarg on invoke/ainvoke/stream/astream (NOT inside config["configurable"], that is the legacy way).
- Non-serializable objects in context are FINE even with a checkpointer: context is not checkpointed, never serialized. Verified with `object()` and a lambda. Never put such objects in state.
- `get_runtime(Ctx)` works inside a node/helper (same object as the param); `runtime.stream_writer`, `.store`, `.execution_info` also exist. Runtime has no `config`; take `config: RunnableConfig` as a node param or `get_config()`.
- On resume (Command(resume=...)) pass `context=` again; it is not restored from the checkpoint.

## Invoke / stream
`stream(input, config, *, context, stream_mode, subgraphs=False, durability, version='v1'|'v2', ...)`; astream/ainvoke same.
- stream_mode values: "values" (full state after each step, first chunk is the input state), "updates" (`{node: partial_update}`), "custom" (what get_stream_writer emits), "messages" (LLM token chunks, only from LangChain chat model callbacks), "checkpoints", "tasks", "debug", "tools".
- Single mode -> raw chunks. List of modes -> tuples `(mode, chunk)`; verified e.g. `("custom", {"stage": "llm", "n": 0})`, `("updates", {"llm": {...}})`.
- `version="v2"` (new in 1.2): stream chunks become dicts `{"type": "custom", "ns": (), "data": ...}` and `invoke` returns `GraphOutput(value=..., interrupts=())`. Default v1 is fine and used in all verified snippets; pick ONE and be consistent.
- "messages" mode with plain-dict state and an Anthropic-SDK call inside a node emits NOTHING (verified: `[]`). For token streaming from the anthropic SDK, forward deltas yourself with `get_stream_writer()` and stream_mode "custom".
- Final result of `invoke` = full state dict. If a node called `interrupt()` the dict additionally contains `"__interrupt__": [Interrupt(value=..., id=...)]` (v1).

## get_stream_writer() - verified
```python
def node(state):
    w = get_stream_writer()
    w({"type": "progress", "step": "sql_run"})  # any object; dict recommended
    return {...}
```
- Works in sync nodes and async nodes (verified with astream; called inside the node body, async Python >= 3.11 contextvars propagate - this project is 3.12).
- Called under plain `invoke`/`ainvoke` (no "custom" in stream_mode) it is a silent no-op: no error, no output. So nodes can always emit; tests need not guard.
- Only works inside a running node (uses context var). Calling from a spawned `threading.Thread` or `run_in_executor` without copying context fails; get the writer first and pass it in.
- Emission is only surfaced if "custom" is in stream_mode. Map to SSE in FastAPI: `async for mode, chunk in app.astream(..., stream_mode=["custom","updates"], context=ctx)`.

## Config keys
```python
cfg = {
    "configurable": {"thread_id": "abc"},
    "recursion_limit": 25,
}  # recursion_limit is TOP-LEVEL, not in configurable
```
- thread_id required whenever a checkpointer is set (state persisted per thread, `app.get_state(cfg).values`, `.next`).
- recursion_limit counts supersteps (one llm->tools round trip = 2). Exceeding raises `langgraph.errors.GraphRecursionError` (subclass of `RecursionError`), message "Recursion limit of N reached without hitting a stop condition". Verified. Do not rely on it as the attempt budget; keep an explicit counter in state, and set recursion_limit as safety net (>= 2*budget + overhead).

## interrupt / Command(resume)
```python
def ask(state):
    answer = interrupt({"q": "ok?"})  # first run: pauses; resumed run: returns the resume value
    return {"n": answer}


app = g.compile(checkpointer=InMemorySaver())
r = app.invoke(inp, cfg)  # r["__interrupt__"][0].value == {"q": "ok?"}
app.invoke(
    Command(resume=7), cfg
)  # same thread_id; node re-executes from its start, interrupt() returns 7
```
- Requires a checkpointer to resume. Without one, invoke does not raise: it returns the state with `__interrupt__` and there is nothing to resume (verified). So: pass checkpointer for any HITL.
- The node containing interrupt() restarts from the top on resume: keep side effects before interrupt() idempotent or put them after it.
- `Command(update={...}, goto="node")` can also be returned from nodes for combined update+routing.

## RetryPolicy and errors - verified
```python
g.add_node(
    "f",
    flaky,
    retry_policy=RetryPolicy(
        max_attempts=3,
        initial_interval=0.5,
        backoff_factor=2.0,
        max_interval=128.0,
        jitter=True,
        retry_on=ConnectionError,
    ),
)
```
- Fields: initial_interval, backoff_factor, max_interval, max_attempts (default 3, includes first try), jitter, retry_on (exception class/tuple/callable). Verified: node failing twice then succeeding ran 3 times and returned. Default `retry_on` retries ConnectionError and HTTP 5xx (httpx/requests) and skips ValueError/TypeError/RuntimeError/OSError/LookupError etc.; other exception classes are retried too, so pin it; set `retry_on` explicitly for anthropic errors (e.g. `(anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError)`).
- Without retry, an exception raised in a node propagates unchanged out of invoke/ainvoke/astream (verified: `ValueError("boom")` arrives as ValueError). In astream the exception raises from the async iterator after earlier chunks were yielded; the SSE layer must catch it and send an error event.
- State updates from the failed node are discarded; earlier completed steps stay in the checkpoint.

## ReAct loop, plain dict Anthropic messages (pattern, structure verified by execution)
Plain dict messages in state are fine (checkpointer InMemorySaver round-tripped them; no LangChain types, no add_messages needed). Use `Annotated[list[dict], operator.add]`; content blocks are the Anthropic dicts (convert SDK blocks with `block.model_dump()` before returning them from the node so state stays JSON-serializable).
```python
class AgentState(TypedDict):
    messages: Annotated[list[dict], operator.add]
    attempts: int  # LLM calls or failed tool runs used (plain key, overwritten)
    final: str | None


MAX_ATTEMPTS = 8


async def call_llm(state, runtime: Runtime[Ctx]):
    resp = await runtime.context.llm.messages.create(
        model=...,
        max_tokens=...,
        system=...,
        tools=runtime.context.tool_schemas,
        messages=state["messages"],
    )
    content = [b.model_dump() for b in resp.content]  # list of text/tool_use dicts
    return {
        "messages": [{"role": "assistant", "content": content}],
        "attempts": state["attempts"] + 1,
    }


async def run_tools(state, runtime: Runtime[Ctx]):
    results = []
    for b in state["messages"][-1]["content"]:
        if b["type"] == "tool_use":
            out = await runtime.context.tools.run(
                b["name"], b["input"]
            )  # catch errors -> is_error result
            results.append({"type": "tool_result", "tool_use_id": b["id"], "content": out})
    return {"messages": [{"role": "user", "content": results}]}  # ONE user message with all results


def route(state) -> str:
    has_tools = any(b["type"] == "tool_use" for b in state["messages"][-1]["content"])
    if has_tools and state["attempts"] < MAX_ATTEMPTS:
        return "run_tools"
    return END  # budget hit with pending tool_use: end (or route to a "finalize" node that asks for a summary without tools)


g = StateGraph(AgentState, context_schema=Ctx)
g.add_node("call_llm", call_llm)
g.add_node("run_tools", run_tools)
g.add_edge(START, "call_llm")
g.add_conditional_edges("call_llm", route, ["run_tools", END])
g.add_edge("run_tools", "call_llm")
app = g.compile(checkpointer=checkpointer)
```
Gotchas: every tool_use must get a tool_result in the very next user message (Anthropic 400 otherwise); if budget ends the loop on a pending tool_use, do not resume that thread without appending tool_results. Tool failures: return `{"type":"tool_result",..., "is_error": True}` instead of raising so the model can self-correct. Initial input must include all keys without defaults: `{"messages": [...], "attempts": 0, "final": None}` (missing TypedDict keys are just absent; read with `.get` or always seed them).

## Planner -> sections -> writer with Send fan-out (verified)
```python
class Report(TypedDict):
    sections: list[str]
    done: Annotated[list, operator.add]  # reducer REQUIRED so parallel branches merge


def plan(s):
    return {"sections": ["a", "b", "c"]}


def fan(s):
    return [
        Send("section", {"title": t}) for t in s["sections"]
    ]  # conditional-edge fn returns list[Send]


def section(s: dict):
    return {"done": [s["title"].upper()]}  # receives ONLY the Send payload, not full state


def writer(s):
    return {
        "done": ["W:" + ",".join(sorted(s["done"]))]
    }  # runs once after all section branches finish


g = StateGraph(Report)
g.add_node("plan", plan)
g.add_node("section", section)
g.add_node("writer", writer)
g.add_edge(START, "plan")
g.add_conditional_edges("plan", fan, ["section"])
g.add_edge("section", "writer")
g.add_edge("writer", END)
# invoke -> {'sections': [...], 'done': ['A','B','C','W:A,B,C']}
```
- Import: `from langgraph.types import Send` (not langgraph.constants). Branch order is not guaranteed; sort or carry an index in the payload. Parallel branches run concurrently under ainvoke (async nodes) - cap with your own semaphore for LLM rate limits. The sub-agent per section can be a compiled ReAct subgraph added as a node (map the Send payload to its input).

## Checkpointer for Postgres
- `langgraph-checkpoint-postgres` exists on PyPI; latest 3.2.1 (checked 2026-12-07; requires langgraph-checkpoint >=4.3.0,<5, psycopg>=3.2, psycopg-pool>=3.2, orjson). It matches installed checkpoint 4.3.2. Not installed. Usage: `from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver`; `async with AsyncPostgresSaver.from_conn_string(dsn) as cp: await cp.setup()` (needs autocommit connections). Verify after install; this section is from package metadata only. For tests use InMemorySaver.

## Do NOT
- Do not use `MemorySaver`, `config["configurable"]` for dependency injection, `MessageGraph`, `set_entry_point`-style legacy where `START` edges work, or `add_messages` with dicts you don't need.
- Do not put clients/DB handles in state; use `context_schema` + `Runtime`.
- Do not mix sync `invoke` with async-only nodes.
- Do not expect stream_mode="messages" to carry anthropic-SDK tokens; use custom events.
- Do not forget thread_id when a checkpointer is set (raises ValueError "Checkpointer requires one or more of the following 'configurable' keys").
