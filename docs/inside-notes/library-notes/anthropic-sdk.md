# anthropic Python SDK - digest (verified 2026-12-07)

Installed: `anthropic==2.17.0` (Python 3.12). HTTP layer: `httpx2 2.18.0` (NOT `httpx`; both are installed, but the SDK only accepts `httpx2` objects). pydantic 2.14.4.
Verified by running snippets against the installed package (using `httpx2.MockTransport`, no network, no API key).

## 1. 2.x vs 1.x / 0.x - what is different

- Default API version header is `anthropic-version: 2026-10-21` (1.x sent `2023-06-01`). Do not override it.
- `temperature`, `top_p`, `top_k` are NOT parameters of `messages.create/stream/parse` any more (absent from the signatures; 400 on the API for every model). Do NOT pass them, not even via `extra_body`.
- `max_tokens` is required everywhere. `DEFAULT_MAX_RETRIES=2`, default timeout `Timeout(connect=5, read=600, write=600, pool=600)`.
- `anthropic.Timeout` is `httpx2.Timeout`. If you hand a custom client in, use `anthropic.DefaultHttpxClient(...)` / `DefaultAsyncHttpxClient`, or `import httpx2`. A plain `httpx.Client` is rejected. Libraries that patch `httpx` (respx, pytest-httpx, OTel httpx instrumentor) do NOT see SDK traffic unless `httpx2.alias_httpx()` is called first. For tests, inject `httpx2.MockTransport` (section 9) or fake at our own model interface (preferred).
- `output_format=<PydanticModel>` is only a helper arg of `messages.parse()` / `messages.stream()`; raw requests use `output_config={"format": {...}}`.
- `client.messages.parse(..., stream=...)` is gone; use `messages.stream(..., output_format=Model)` + `get_final_message().parsed_output`.
- `isinstance(x, anthropic.Stream)` no longer matches `messages.stream()` objects (they are `anthropic.lib.streaming.MessageStream` / `AsyncMessageStream`).
- `with_raw_response` on async clients returns objects whose `parse()/text()/read()` are awaited.
- `stop_reason` literals (verified): `end_turn max_tokens stop_sequence tool_use pause_turn refusal model_context_window_exceeded`.
- `fallbacks` exists ONLY on `client.beta.messages.create` (not on stable `messages.create`). Stable `messages.create` has `cache_control` (top-level auto caching), `output_config`, `thinking`, `speed`, `inference_geo`, `service_tier`, `diagnostics`.

## 2. Model table (USD per MTok; from bundled reference docs, 2026-12)

| Model ID | Input | Output | Cache write 5m | Cache write 1h | Cache read | Ctx / max out |
|---|---|---|---|---|---|---|
| `claude-opus-5-5` | 4.00 | 20.00 | 5.00 | 8.00 | 0.20 | 1M / 128K |
| `claude-sonnet-5-5` | 2.00 | 10.00 | 2.50 | 4.00 | 0.10 | 1M / 128K |
| `claude-haiku-5-5` (prompt <= 100K tokens) | 0.10 | 0.50 | 0.125 | 0.20 | 0.01 | 1M / 128K |
| `claude-haiku-5-5` (prompt > 100K tokens) | 0.50 | 2.50 | 0.625 | 1.00 | 0.05 | same |

- Haiku 5.5 has two rate cards chosen by prompt length (input + cache tokens of that request); write 1.25x/2x, read 0.1x of the input rate. Haiku derived rows above are computed from those multipliers, not copied from a table - re-check before billing-grade use.
- Batch = 50% off (Opus 2/10, Sonnet 1/5). Fast mode (`speed="fast"`) on Opus 5.5 = 2x price. Ignore both unless used.
- The three IDs are valid in the SDK's `Message.model` literal (verified). IDs are bare aliases, no date suffix.
- Tokenizer is new: ~30% more tokens than pre-4.7 models for the same text.
- Prompt-cache minimum cacheable prefix: 512 tokens for all three (shorter prefix silently does not cache: `cache_creation_input_tokens == 0`).

## 3. Thinking / effort per model (all 3 are adaptive-thinking-only)

`thinking` accepts: `{"type":"adaptive"[, "display":"summarized"|"omitted"]}` | `{"type":"between_tools"}` (Sonnet 5.5 only) | `disabled` | `enabled`+`budget_tokens` (do NOT use `enabled`; 400). `output_config={"effort": "low"|"medium"|"high"|"xhigh"|"max"}`.

| | opus-5-5 | sonnet-5-5 | haiku-5-5 |
|---|---|---|---|
| default if `thinking` omitted | adaptive (always on) | adaptive | adaptive |
| `{"type":"disabled"}` | 400 at every effort | 400 (use `between_tools`, effort <= high, no `display`) | docs conflict; avoid. Use `effort="low"` |
| `budget_tokens` | 400 | 400 | 400 |
| default effort | `medium` | `high` | `medium` |
| forced `tool_choice` (`any`/`tool`) | 400 | 400 | not documented as rejected; do not rely on it |
| prefill (last assistant turn) | 400 | 400 | 400 |

Rules that apply to our code:
- Simplest valid config for all three: omit `thinking`, set `output_config={"effort": ...}`. Suggested: classifier haiku `low`; SQL-writing agent sonnet `medium`/`high`; opus `medium`.
- `display` defaults to omitted: `ThinkingBlock.thinking == ""` but `.signature` is set. To show reasoning use `thinking={"type":"adaptive","display":"summarized"}`.
- Thinking tokens count toward `max_tokens` even when text is omitted; size `max_tokens` for thinking + answer (use >= 4096 for agent turns, 16000+ for hard ones; classifier with effort low: >= 1024). `stop_reason == "max_tokens"` may arrive after a thinking block with no text.
- ALWAYS read content blocks by `block.type`, never `content[0]`. Blocks seen: `thinking`, `redacted_thinking`, `text`, `tool_use`.
- Opus 5.5: short between-tool notes come back as `thinking` blocks (empty under default display). `display: "updates"` needs a beta header; skip.
- Preserved thinking: thinking blocks are bound to the model and to an unchanged prefix. Replay the assistant `content` exactly as returned (including empty-text thinking blocks, with signature). Never edit/reorder/drop earlier turns, system prompt or tools mid-conversation (400 for accounts created after 2026-08-31). Switching model mid-conversation drops other models' blocks silently (Opus reads Sonnet/Haiku 5.5 blocks; Sonnet reads Haiku 5.5; not vice versa for Opus -> Sonnet). Practical rule: pick one model per conversation, keep `system` and `tools` byte-identical every turn (also required for caching).
- Changing top-level `effort` between requests invalidates the prompt cache. Keep it constant within a conversation.

## 4. Manual tool loop (client tools, strict schemas, parallel calls, is_error)

Tool def (verified `ToolParam` keys: `name`, `description`, `input_schema`, `strict`, `cache_control`, `eager_input_streaming`, `input_examples`, ...). `strict: True` requires `additionalProperties: False` in the schema and every object level.

```python
import anthropic
from anthropic.types import Message

client = anthropic.Anthropic(max_retries=2, timeout=anthropic.Timeout(120, connect=5))
TOOLS = [
    {
        "name": "run_sql",
        "strict": True,
        "description": "Run a read-only SQL query against the warehouse.",
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
            "additionalProperties": False,
        },
    }
]
# last tool gets the cache breakpoint only if you cache tools without system; normally put it on system (section 7)


def step(messages: list[dict], system) -> Message:
    return client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=16000,
        system=system,
        tools=TOOLS,
        tool_choice={"type": "auto"},
        messages=messages,
        output_config={"effort": "medium"},
    )


def run_turn(messages: list[dict], system) -> Message:
    while True:
        resp = step(messages, system)
        if resp.stop_reason == "refusal":  # check FIRST, content may be empty/partial
            return resp
        if resp.stop_reason == "pause_turn":  # only with server tools; resend as-is
            messages.append({"role": "assistant", "content": resp.content})
            continue
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("truncated; raise max_tokens (tool input may be partial)")
        messages.append(
            {"role": "assistant", "content": resp.content}
        )  # pass blocks back UNCHANGED
        uses = [b for b in resp.content if b.type == "tool_use"]
        if resp.stop_reason != "tool_use" or not uses:
            return resp
        results = []
        for b in uses:  # parallel calls: one tool_result per tool_use
            try:
                out, err = execute(b.name, b.input), False
            except Exception as e:
                out, err = f"Error: {e}", True
            results.append(
                {"type": "tool_result", "tool_use_id": b.id, "content": out, "is_error": err}
            )
        messages.append({"role": "user", "content": results})  # ALL results in ONE user message
```

Verified facts / gotchas:
- `{"role":"assistant","content": resp.content}` accepts the pydantic block objects directly; the serialized body keeps `{"signature","thinking":"","type":"thinking"}` and drops None fields. No manual `model_dump` needed (but `block.model_dump(exclude_none=True)` works if you persist history as JSON/state).
- `tool_result` blocks must come first in the user message content and must cover every `tool_use` id of the preceding assistant turn; extra user text goes AFTER the results in the same list.
- `tool_result.content` is a string or a list of content blocks (`[{"type":"text","text":...}]`). Always set `is_error: True` for failures and put an actionable message (e.g. the sqlglot validation error) so the model can self-correct.
- `ToolUseBlock.input` is already a dict (`Dict[str, object]`); no `json.loads`. With `strict: True` it matches the schema; still validate semantics yourself.
- Forced tool_choice (`any`/`tool`) 400s on opus-5-5 and sonnet-5-5: keep `{"type":"auto"}` (default), steer in the prompt, and check a `tool_use` block exists. `{"type":"none"}` ok. `disable_parallel_tool_use: True` (inside tool_choice auto) means at most one call.
- Do NOT use `client.beta.messages.tool_runner` / `@beta_tool`: it is beta and hides the loop from LangGraph nodes.
- Keep a hard cap on loop iterations in the graph (state counter), the model can loop forever.

## 5. Streaming text while getting the final Message

```python
with client.messages.stream(
    model="claude-sonnet-5-5", max_tokens=16000, system=system, tools=TOOLS, messages=messages
) as stream:
    for event in stream:  # high-level events from MessageStream
        if event.type == "text":  # TextEvent: .text (delta), .snapshot (accumulated)
            emit_sse("token", event.text)
        elif event.type == "input_json":  # tool input fragments (.partial_json); usually ignore
            pass
    final: Message = stream.get_final_message()  # same Message type as create(); includes usage
```
- Async (FastAPI): `async with aclient.messages.stream(...) as stream: async for event in stream: ...; final = await stream.get_final_message()`. `AsyncAnthropic` is the async client.
- Shortcuts: `for t in stream.text_stream` yields only text deltas; `stream.get_final_text()`. Do not mix `text_stream` and `for event in stream` on the same stream.
- Raw events are also yielded (`content_block_start`, `content_block_delta` with `delta.type` in `text_delta|thinking_delta|input_json_delta|signature_delta`, `message_delta`, `message_stop`); SDK adds `text`, `input_json`, `content_block_stop`, `message_stop` helper events.
- Streaming is the right default for agent turns: required when `max_tokens` is large (non-streaming calls with big `max_tokens` raise a client-side error about expected duration >10 min).
- Errors mid-stream are NOT retried and surface as a generic `anthropic.APIStatusError` (status 200/unset); inspect `.type`/`.body`. A `refusal` mid-stream keeps partial content; check `final.stop_reason`.
- Thinking text with `display` omitted yields no thinking deltas, so first visible token may come late; send a "thinking" SSE heartbeat yourself on `content_block_start` where `event.content_block.type == "thinking"`.
- `stream.get_final_message()` stop_reason/usage is merged from `message_start` + `message_delta` (verified: cache_read from start, output_tokens from delta).

## 6. Usage accounting -> USD

`Message.usage` fields (verified): `input_tokens` (uncached tail only), `output_tokens` (includes thinking), `cache_creation_input_tokens`, `cache_read_input_tokens` (both `Optional[int]`, None when no caching -> coerce with `or 0`), `cache_creation` (`ephemeral_5m_input_tokens`, `ephemeral_1h_input_tokens`), `service_tier`, `speed`, `server_tool_use`. Total prompt size = input + cache_creation + cache_read. Sum usage over EVERY API call in a turn (each loop iteration re-bills the whole prefix).

```python
from dataclasses import dataclass

# USD per 1M tokens: (input, output, write_5m, write_1h, read)
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 5.00, 8.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 4.00, 0.10),
}
HAIKU_LO = (0.10, 0.50, 0.125, 0.20, 0.01)  # prompt <= 100K tokens
HAIKU_HI = (0.50, 2.50, 0.625, 1.00, 0.05)  # prompt > 100K tokens


def cost_usd(model: str, u) -> float:
    inp, out = u.input_tokens, u.output_tokens
    w_all = u.cache_creation_input_tokens or 0
    rd = u.cache_read_input_tokens or 0
    cc = u.cache_creation
    w1h = (cc.ephemeral_1h_input_tokens if cc else 0) or 0
    w5m = w_all - w1h
    if model == "claude-haiku-5-5":
        p = HAIKU_HI if (inp + w_all + rd) > 100_000 else HAIKU_LO
    else:
        p = PRICES[model]
    return (inp * p[0] + out * p[1] + w5m * p[2] + w1h * p[3] + rd * p[4]) / 1_000_000
```
- Use `resp.model` (served model) for the price lookup when fallbacks are in play.
- Put the figures in config, not hard-coded across the codebase; pricing changes.
- Langfuse/OTel: record `input_tokens`, `output_tokens`, `cache_read`, `cache_creation` as separate usage keys plus the computed cost.
- `client.messages.count_tokens(model=..., messages=..., system=..., tools=...)` exists for pre-flight counts (no thinking/cache accounting).

## 7. Prompt caching placement

- Render order is `tools -> system -> messages`; the cache is a byte-exact prefix match. A breakpoint on the LAST system block caches tools + system together. Max 4 breakpoints per request.
- Stable system prompt + tool list (our case):
```python
system = [
    {"type": "text", "text": STABLE_SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
]  # optional "ttl": "5m" | "1h"
```
- Tools must be deterministic: same order, same JSON, every request (sort keys, no timestamps/UUIDs/per-user data in `system` or `tools`). Put volatile content (current date, schema snippets retrieved per question, user info) in the `messages`, after the breakpoint. Do not change `tools` mid-conversation.
- Growing conversation tail: also pass top-level `cache_control={"type": "ephemeral"}` to `messages.create/stream` (auto-places on last cacheable block, verified in signature). Robust agent combo: explicit marker on the static system block + top-level auto marker. If using `ttl: "1h"` anywhere, longer TTLs must come before shorter ones.
- Default TTL 5 min; each cache hit refreshes it. 1h costs 2x write. Writes cost 1.25x input; reads 0.1x (opus read 0.05x).
- Verify: `usage.cache_creation_input_tokens` on first call, `cache_read_input_tokens` on the next. Zero reads on repeated identical prefixes = a silent invalidator (changed bytes, changed effort/thinking config, tools reorder, prefix < 512 tokens).
- Parallel first-calls race: the second request may not see the first's write; warm the cache once before fanning out.

## 8. Refusal handling and fallbacks

```python
if resp.stop_reason == "refusal":
    cat = (
        resp.stop_details.category if resp.stop_details else None
    )  # cyber|bio|frontier_llm|reasoning_extraction|general_harms|None
    ...  # HTTP 200, content may be empty or partial; do NOT replay this message into history and retry the same prompt
```
- Branch on `stop_reason`, treat `stop_details` (`RefusalStopDetails`: `category`, `explanation`, `type="refusal"`) as informational; `category` can be None.
- Surface a clear user-facing message and end the graph run (or ask the user to rephrase). For `reasoning_extraction` never retry (do not ask the model to dump its reasoning in text).
- Server-side fallback (beta only): `client.beta.messages.create(..., betas=["server-side-fallback-2026-07-01"], fallbacks="default")` or `fallbacks=[{"model": "claude-opus-5-5"}]` (array form, 1-3 entries; each may override `max_tokens/thinking/output_config/speed`). `BetaFallbacksParam` verified in `client.beta.messages.create` signature. Response gets `fallback` content blocks and `usage.iterations` (`fallback_message` entries); bill via `resp.model` / iterations. Also on the SDK: `anthropic.BetaRefusalFallbackMiddleware([...])`, `anthropic.BetaFallbackState` (client-side, `client.beta.messages` only).
- Documented limits (not verified against a live API): `fallbacks="default"` retries only `cyber` and `frontier_llm` declines for Sonnet 5.5 (not bio/reasoning_extraction); Opus 5.5 does not retry `reasoning_extraction`; **Haiku 5.5 has NO server-side fallback - never send `fallbacks` on haiku calls**; fallback model cannot read the primary's thinking blocks (conversation continues without them); sticky routing ~1h; rejected on the Batches API.
- Recommendation for this project: keep the main loop on the stable `messages.stream` API with plain refusal handling (our own UX), and only opt into the beta `fallbacks` if explicitly required. Mixing beta and stable calls in one conversation is fine, but the thinking-binding rules in section 3 apply.

## 9. Cheap classifier on haiku (structured JSON)

Preferred: `messages.parse` with a pydantic model (verified: returns `ParsedMessage`, `.parsed_output` is the model instance; the SDK sends `output_config.format = {"type":"json_schema","schema":{..., "additionalProperties": false}}` automatically).
```python
from pydantic import BaseModel
from typing import Literal


class Route(BaseModel):
    intent: Literal["sql", "chart", "chitchat", "unsafe"]
    needs_clarification: bool


r = client.messages.parse(
    model="claude-haiku-5-5",
    max_tokens=1024,  # room for adaptive thinking
    output_config={"effort": "low"},
    system="Classify the user's request.",
    messages=[{"role": "user", "content": question}],
    output_format=Route,
)
if r.stop_reason == "refusal":
    ...
route: Route = r.parsed_output
```
Raw alternative: `client.messages.create(..., output_config={"effort":"low","format":{"type":"json_schema","schema": Route.model_json_schema()|with additionalProperties False}})` then `json.loads(next(b.text for b in r.content if b.type=="text"))`. With `parse()`, use `output_format=Model` for the schema and put only `effort` in `output_config` (do not also set `output_config["format"]`).
- Keep schemas simple (string/number/bool/enum/arrays/nested objects; avoid unsupported JSON-schema keywords such as numeric/length bounds - they may 400 or be ignored; pydantic constraint fields are the usual trigger).
- Do NOT use forced `tool_choice` or assistant prefill for JSON; both 400 on 5.5 models. Do NOT send `thinking: disabled`.
- Structured outputs can combine with `strict` tools in the same request.

## 10. Errors, retries, timeouts

```python
try:
    ...
except anthropic.RateLimitError as e:
    ...  # 429, after SDK retries; e.response.headers.get("retry-after")
except anthropic.APITimeoutError:
    ...  # subclass of APIConnectionError
except anthropic.APIConnectionError:
    ...  # network
except (
    anthropic.APIStatusError
) as e:  # any other non-2xx; e.status_code, e.type, e.request_id, e.body, e.message
    ...
```
Hierarchy (verified): `AnthropicError > APIError > APIStatusError > {BadRequestError 400, AuthenticationError 401, PermissionDeniedError 403, NotFoundError 404, ConflictError 409, ContentTooLargeError/RequestTooLargeError 413, UnprocessableEntityError 422, RateLimitError 429, InternalServerError >=500 (OverloadedError 529, GatewayTimeoutError 504 are subclasses/siblings)}`; `APIConnectionError > APITimeoutError`; `APIResponseValidationError`. Catch `APIConnectionError` before `APIError`. Newer code-specific classes exist (e.g. `EnforcedSpendLimitReachedError`).
- SDK auto-retries 408/409/429/5xx/connection errors with exponential backoff, `max_retries=2` default; honors `retry-after`. Set on client (`Anthropic(max_retries=3)`) or per call: `client.with_options(max_retries=0, timeout=20.0).messages.create(...)`. Do NOT wrap in another retry loop (multiplies requests). 400/401/403/404 are never retried.
- Timeout: float or `anthropic.Timeout(total, connect=, read=, write=)`. For streaming, `read` is the max gap between chunks. For classifier calls use a short total (e.g. 15-20s, `max_retries=1`).
- Every response has `._request_id` (public); errors have `.request_id`. Log it. `ANTHROPIC_LOG=debug|info` enables SDK logging. API key from `ANTHROPIC_API_KEY`; never log it.

## 11. Fake model for offline tests (real SDK types)

All of these construct fine and validate (verified):
```python
from anthropic.types import Message, TextBlock, ToolUseBlock, ThinkingBlock, Usage


def fake_message(content, stop_reason="end_turn", model="claude-sonnet-5-5", **usage):
    return Message(
        id="msg_fake",
        type="message",
        role="assistant",
        model=model,
        content=content,
        stop_reason=stop_reason,
        stop_sequence=None,
        usage=Usage(
            input_tokens=usage.get("input", 10),
            output_tokens=usage.get("output", 5),
            cache_creation_input_tokens=usage.get("write", 0),
            cache_read_input_tokens=usage.get("read", 0),
        ),
    )


tool_turn = fake_message(
    [
        ThinkingBlock(type="thinking", thinking="", signature="sig"),
        TextBlock(type="text", text="Let me query."),
        ToolUseBlock(type="tool_use", id="toolu_1", name="run_sql", input={"sql": "select 1"}),
    ],
    stop_reason="tool_use",
)
final_turn = fake_message([TextBlock(type="text", text="Done.")])
```
- `Usage(input_tokens=.., output_tokens=..)` is enough; other fields default to None (so coerce `or 0`).
- Refusal fake: `Message(..., stop_reason="refusal", stop_details={"type":"refusal","category":"cyber","explanation":None})` (pydantic coerces the dict; or build `anthropic.types.RefusalStopDetails`).
- Best seam: our own `ChatModel` Protocol with `async def complete(messages, system, tools) -> Message` and `async def stream(...)` yielding text deltas then the final `Message`; the fake pops scripted `Message`s from a list and records the `messages` it received (assert tool_result shape, ordering, `is_error`). No SDK mocking needed.
- If the real client must run (integration of request building): `anthropic.Anthropic(api_key="test", max_retries=0, http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))`, where `handler(request: httpx2.Request) -> httpx2.Response` returns `httpx2.Response(200, json=<message dict>)`; for streaming return `content=<SSE text>` with `headers={"content-type": "text/event-stream"}` and events `message_start`, `content_block_start`, `content_block_delta` (`text_delta`), `content_block_stop`, `message_delta`, `message_stop` (verified: `stream.text_stream` and `get_final_message()` work). Inspect `json.loads(request.content)` to assert the outgoing body (e.g. `cache_control` on system, `strict` tools). Always import `httpx2`, never `httpx`, for this.
- `Message.to_dict(exclude_none=True)`/`.model_dump(exclude_none=True)` round-trips to plain JSON for state persistence and replay.

## 12. Quick DO / DO NOT list

- DO use `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` exactly; omit `thinking`, set `output_config.effort`.
- DO read blocks by `.type`; DO replay assistant `content` unchanged; DO send all `tool_result`s in one user message; DO check `stop_reason == "refusal"` before anything else.
- DO keep `system`/`tools` byte-stable and use `cache_control` on the last system block; DO sum usage over all calls.
- DO NOT pass `temperature/top_p/top_k`, `budget_tokens`, `thinking: disabled|enabled`, assistant prefill, or forced `tool_choice` (any/tool).
- DO NOT use `langchain-anthropic`, `client.beta.messages.tool_runner`, `@beta_tool`, or the `completions` API (removed).
- DO NOT import `httpx` for anything handed to the SDK; use `httpx2`.
- DO NOT wrap SDK calls in your own retry loops; configure `max_retries`/`timeout`.
- DO NOT send `fallbacks` to haiku-5-5; `fallbacks` is beta-only (`client.beta.messages`).
- DO NOT change model, effort, tools, or earlier messages mid-conversation (cache + preserved thinking invalidation).
