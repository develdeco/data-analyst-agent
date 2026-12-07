# Langfuse 5.3.0 + OpenTelemetry 1.46.1 digest

Installed: langfuse 5.3.0, opentelemetry-api/sdk/exporter-otlp-proto-http 1.46.1 (semconv 0.67b1).
Verified against installed source and by running snippets (keys unset, in-memory exporter). Dated 2026-12-07.

## 1. Env vars (langfuse/_client/environment_variables.py)
- `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` - both required, else client is disabled.
- `LANGFUSE_BASE_URL` (preferred) ; `LANGFUSE_HOST` deprecated but still read. Precedence: ctor base_url > BASE_URL > ctor host > HOST > `https://cloud.langfuse.com`. Trailing "/" stripped. Set BASE_URL explicitly for self-host (default is the EU cloud!).
- `LANGFUSE_TRACING_ENABLED=false` disables (no-op tracer, no export). Default true.
- Others: `LANGFUSE_TRACING_ENVIRONMENT`, `LANGFUSE_RELEASE`, `LANGFUSE_SAMPLE_RATE` (0..1, else ValueError), `LANGFUSE_FLUSH_AT`, `LANGFUSE_FLUSH_INTERVAL` (seconds), `LANGFUSE_TIMEOUT` (default 5s), `LANGFUSE_DEBUG`, `LANGFUSE_OBSERVE_DECORATOR_IO_CAPTURE_ENABLED`, `LANGFUSE_OTEL_TRACES_EXPORT_PATH` (default path `api/public/otel/v1/traces`), `OTEL_SDK_DISABLED=true` (only logs a warning in Langfuse; but the OTel SDK itself makes spans non-recording).

## 2. Keys ABSENT: no exception, no-op (verified)
Running with all LANGFUSE_* unset: `get_client()` logs one WARNING ("initialized without public_key. Client will be disabled"), returns a `Langfuse` whose tracer is `NoOpTracer`. Then:
- `start_as_current_observation(...)` works and yields a real wrapper object (`LangfuseAgent` etc.); `.update()` is safe.
- `@observe` functions run and return normally.
- `get_current_trace_id()` -> `None`, `get_trace_url()` -> `None`, `flush()`/`shutdown()` fine.
- Extra WARNINGs "No active span in current context" appear when calling context-dependent methods outside a span. Silence with `logging.getLogger("langfuse").setLevel(logging.ERROR)` in our no-op path.
- It does NOT create a TracerProvider or set a global provider in this case (returns before the resource manager).
Design rule: our tracing module should still check env itself (`bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))`) and skip importing/initializing langfuse entirely when absent, to be a TRUE no-op with zero log noise.

## 3. Init and client
```python
from langfuse import Langfuse, get_client, observe, propagate_attributes

lf = Langfuse()  # reads env; registers singleton keyed by public key
lf = get_client()  # same singleton (creates from env if missing)
```
Ctor kwargs (all keyword-only): public_key, secret_key, base_url, host, timeout, httpx_client, debug, tracing_enabled, flush_at, flush_interval, environment, release, media_upload_thread_count, sample_rate, mask, mask_otel_spans, should_export_span, additional_headers, tracer_provider, id_generator, span_exporter, otel_compression, skills.
Client methods: start_observation, start_as_current_observation, update_current_generation, update_current_span, create_event, create_score, score_current_span/trace, flush, shutdown, get_current_trace_id, get_current_observation_id, get_trace_url, create_trace_id(seed=), auth_check().
NOT present in v5: `update_current_trace`, `update_trace`, `start_as_current_span`, `start_as_current_generation`, `langfuse.trace()`, `langfuse_context`, `from langfuse.decorators import ...`. Use the APIs below.

## 4. Observations
`as_type` literals: generation-like: "generation", "embedding"; span-like: "span", "agent", "tool", "chain", "retriever", "evaluator", "guardrail" (plus "event" via create_event).
```python
with lf.start_as_current_observation(name="question", as_type="agent", input={"q": q}) as root:
    with lf.start_as_current_observation(
        name="llm",
        as_type="generation",
        model="claude-sonnet-4-5",
        model_parameters={"max_tokens": 1024},
        input=messages,
    ) as gen:
        resp = client.messages.create(...)
        gen.update(
            output=text,
            usage_details={
                "input": 10,
                "output": 5,
                "cache_read_input_tokens": 3,
                "cache_creation_input_tokens": 0,
            },
            cost_details={"input": 0.001, "output": 0.002, "total": 0.003},
            level="WARNING",
            status_message="...",
            metadata={...},
        )
    with lf.start_as_current_observation(name="sql", as_type="tool", input=sql) as t:
        t.update(output={"rows": n})
    # on failure: t.update(level="ERROR", status_message=str(e))  (level ERROR also sets OTel status ERROR)
    root.update(output=answer)
```
- `update()` kwargs: name, input, output, metadata, version, level ("DEBUG"|"DEFAULT"|"WARNING"|"ERROR"), status_message, completion_start_time, model, model_parameters, usage_details, cost_details, prompt (model/usage/cost only meaningful on generation/embedding).
- Usage keys: `input`, `output`, `total` (and provider-specific like `cache_read_input_tokens`). Langfuse infers cost from model name if cost_details omitted and the model is known; pass cost_details (USD floats) when we compute it ourselves.
- Non-context variant: `obs = lf.start_observation(name=..., as_type=...)` (also on a parent obs: `child = obs.start_observation(...)`); you MUST call `obs.end()`. Prefer `with` forms. Spans created with `start_observation` do not become current.
- Context managers are sync AND safe in asyncio (OTel contextvars); an exception raised inside a `with` is recorded and re-raised (level ERROR).
- Wrapper attrs: `.trace_id` (32 hex), `.id` (span id). Nested `with` creates parent/child automatically via OTel context.
- `@observe(name=None, as_type=None, capture_input=None, capture_output=None, transform_to_string=None)`; works on sync, async and generator funcs; top-level decorated call becomes a trace root; `@observe(as_type="tool")`. Special call kwargs (`langfuse_trace_id`, `langfuse_parent_observation_id`) exist but are not needed. Decorator captures args/return by default - disable for large DataFrames: `capture_input=False`.
- Linking into an existing trace id: `trace_context={"trace_id": id, "parent_span_id": ...}` kwarg on client.start_as_current_observation. `Langfuse.create_trace_id(seed="run-uuid")` gives a deterministic 32-hex id - useful to derive trace id from our run id.

## 5. Trace-level attributes (v5): `propagate_attributes`
`from langfuse import propagate_attributes` (module function, NOT client method). Signature: `(*, user_id, session_id, metadata: dict[str,Any], version, tags: list[str], trace_name, environment, prompt, skills_available, attach_skills, as_baggage=False)`.
```python
with lf.start_as_current_observation(name="question", as_type="agent") as root:
    with propagate_attributes(
        session_id=thread_id,
        user_id=uid,
        tags=["data-analyst"],
        trace_name="question-run",
        metadata={"run_id": run_id},
    ):
        ...  # all spans created inside AND the current root get the attrs
```
Verified emitted attrs: `session.id`, `user.id`, `langfuse.trace.name`, `langfuse.trace.tags`, `langfuse.trace.metadata.<k>` (values JSON-stringified). Gotchas: values must be US-ASCII strings <=200 chars (longer/invalid are dropped with a warning; session_id too!) - hash/shorten thread ids (UUIDs fine). Enter it right after/around the root span; earlier spans are not back-filled. Applies to ALL spans in context including non-Langfuse ones (e.g. our http spans) - harmless.
Conversation threads: `session_id=thread_id`; each question run = one trace.

## 6. Trace id and URL
```python
tid = lf.get_current_trace_id()  # str|None, inside an active span; or root.trace_id
url = lf.get_trace_url(trace_id=tid)  # f"{base_url}/project/{project_id}/traces/{tid}"
```
GOTCHA: `get_trace_url` does a BLOCKING HTTP call (`api.projects.get()`) the first time to learn project_id (then cached on the client), and RAISES (httpx.ConnectError) if the server is unreachable (verified). Wrap in try/except, call off the hot path (e.g. `asyncio.to_thread`), or cache project id once at startup (`lf._get_project_id()` is private; alternative: build URL yourself `f"{base}/project/{LANGFUSE_PROJECT_ID}/traces/{tid}"` using the known project id from LANGFUSE_INIT_PROJECT_ID - zero network, recommended for self-host). Trace page works before ingestion finishes? No - data is visible only after flush + ~15-30s async ingestion.

## 7. flush / shutdown
`lf.flush()` blocks until the batch processor exports (call at end of a request only in tests/CLI, otherwise rely on background batching: default flush interval ~5s). `lf.shutdown()` flushes + stops threads; also registered via atexit. Call `lf.shutdown()` in FastAPI lifespan teardown. Export failures log errors, never raise into app code.

## 8. Interaction with our own TracerProvider (langfuse/_client/resource_manager.py)
- If NO global provider is set (ProxyTracerProvider), Langfuse creates an SDK `TracerProvider` and calls `trace.set_tracer_provider()` itself. If a global SDK provider already exists, Langfuse REUSES it and just `add_span_processor(LangfuseSpanProcessor)` onto it. If you pass `tracer_provider=prov` it adds to that one (does not set global).
- So there is exactly one provider; Langfuse adds a processor. No second provider is created.
- Double export: `LangfuseSpanProcessor` filters by default with `is_default_export_span` = span from scope `langfuse-sdk` OR has any `gen_ai.*` attribute OR known LLM-instrumentor scope. Unrelated spans (HTTP/FastAPI/psycopg instrumentation) are NOT sent to Langfuse. Verified: with an extra in-memory exporter on the same provider, all spans reached it, including the "http.instr" scope one. Override via `Langfuse(should_export_span=lambda s: ...)`; helpers in `langfuse.span_filter` (`is_langfuse_span`, `is_genai_span`, `is_default_export_span`, `is_known_llm_instrumentor`).
- Add our own exporters (e.g. console/OTLP to another backend) to the same provider with their own processors; they receive everything.
- Sampling: provider sampler applies to all; `sample_rate` only configures it when Langfuse creates the provider.
- Do NOT create a second `Langfuse(...)` with different keys in one process unless doing multi-project.
- Recommended: let Langfuse own the provider (simplest). If we also want other instrumentation, create provider first, `set_tracer_provider`, then `Langfuse(tracer_provider=prov)`.
- Tests: `Langfuse(public_key="pk-lf-test", secret_key="sk-lf-test", base_url="http://localhost:1", tracer_provider=prov, span_exporter=InMemorySpanExporter())` - passing `span_exporter` replaces the OTLP exporter (LangfuseSpanProcessor stays a BatchSpanProcessor so call `lf.flush()` before reading). Or just keep tracing disabled (env unset) in tests and assert behavior only.

## 9. Plain OTel alternative (no langfuse package)
```python
import base64
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.resources import Resource
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

auth = base64.b64encode(f"{pk}:{sk}".encode()).decode()
exp = OTLPSpanExporter(
    endpoint=f"{base_url}/api/public/otel/v1/traces",  # full URL, HTTP/protobuf only (no gRPC)
    headers={"Authorization": f"Basic {auth}", "x-langfuse-ingestion-version": "4"},
)
prov = TracerProvider(resource=Resource.create({"service.name": "data-analyst-agent"}))
prov.add_span_processor(BatchSpanProcessor(exp))
trace.set_tracer_provider(prov)
```
Exporter ctor: `(endpoint, certificate_file, client_key_file, client_certificate_file, headers, timeout, compression, session, *, max_request_size, meter_provider)`. Env-based alternative: `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` (full URL) / `OTEL_EXPORTER_OTLP_ENDPOINT` (base; `/v1/traces` appended, so it does NOT fit Langfuse's path unless using TRACES_ENDPOINT) and `OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic%20<b64>"` (space url-encoded).
Attribute mapping to set by hand: `langfuse.observation.type` ("generation"/"tool"/"agent"/"span"), `gen_ai.request.model` or `langfuse.observation.model.name`, `langfuse.observation.usage_details` / `langfuse.observation.cost_details` (JSON strings), `langfuse.observation.input|output`, `session.id`, `user.id`, `langfuse.trace.tags`, `langfuse.trace.name`, `langfuse.observation.level`. This is more manual; the Langfuse SDK is the better fit (cost/usage, propagation, trace URL).
OTel API basics (1.46.1): `tracer.start_as_current_span(name)`, `span.set_attribute`, `span.record_exception`, `span.set_status(Status(StatusCode.ERROR))`, `trace.get_current_span().get_span_context().trace_id` (int; `format(id, "032x")`).

## 10. Recommended design for us
One module `tracing.py`:
1. `init_tracing()` at app startup: if not (PUBLIC and SECRET key set and `LANGFUSE_TRACING_ENABLED != "false"`) -> set `_enabled=False`, return; else `Langfuse()` (base url from `LANGFUSE_BASE_URL`; also accept `LANGFUSE_HOST`), store client, silence nothing.
2. Thin helpers, all yielding a lightweight handle whose `.update(**kw)` is a no-op when disabled (use `contextlib.nullcontext(NullObs())`):
   - `question_run(thread_id, run_id, question)` -> `start_as_current_observation(as_type="agent", name="question_run")` + `propagate_attributes(session_id=thread_id, trace_name="question-run", tags=[...], metadata={"run_id": run_id})`; exposes `.trace_id`.
   - `agent_step(name)` -> as_type="span" (or "agent"/"chain").
   - `llm_call(model, input)` -> as_type="generation"; after the Anthropic response call `.update(output=..., usage_details={"input": u.input_tokens, "output": u.output_tokens, "cache_read_input_tokens": u.cache_read_input_tokens or 0, "cache_creation_input_tokens": u.cache_creation_input_tokens or 0}, cost_details={"total": usd})` computed from our own price table (do not depend on Langfuse's model registry). Wrap streaming: open the generation around the stream, update on final message.
   - `sql_exec(sql)` -> as_type="tool", output row count / error with level="ERROR".
3. `trace_url(trace_id)` builds the URL from env (`LANGFUSE_BASE_URL` + `LANGFUSE_PROJECT_ID`) without network; fall back to `lf.get_trace_url` in try/except. Return None when disabled; the Review screen hides the link on None.
4. Lifespan teardown: `lf.shutdown()`. Never call `flush()` per request.
5. Because LangGraph nodes run in asyncio tasks, keep all spans inside one `with question_run(...)` in the same task so contextvars carry parent linkage; for `asyncio.create_task`/threads, context is copied at task creation (fine) but NOT for `run_in_executor` (use `contextvars.copy_context().run` or `asyncio.to_thread`, which copies).
6. Do NOT use langchain/Langfuse CallbackHandler (we call the anthropic SDK directly). Do NOT also add `opentelemetry-instrumentation-anthropic` (would double-record LLM calls as gen_ai spans that pass the default filter).

## 11. Self-hosting Langfuse v3 (docker compose; from official repo compose at tag v3, images :3)
Docs site now defaults to v4 pages; the v3 compose file is `https://raw.githubusercontent.com/langfuse/langfuse/v3/docker-compose.yml`. Services (all 6 needed; no Valkey requirement, Redis 7 used):
- `langfuse-web`: `docker.io/langfuse/langfuse:3`, port `3000:3000`, depends_on postgres/minio/redis/clickhouse healthy. UI + OTLP ingest.
- `langfuse-worker`: `docker.io/langfuse/langfuse-worker:3`, `127.0.0.1:3030:3030`, same env block.
- `clickhouse`: `docker.io/clickhouse/clickhouse-server`, user `101:101`, env CLICKHOUSE_DB=default / CLICKHOUSE_USER=clickhouse / CLICKHOUSE_PASSWORD, ports 8123/9000 (localhost), volumes data+logs, healthcheck `wget --no-verbose --tries=1 --spider http://localhost:8123/ping || exit 1` (5s/5s/10 retries).
- `minio`: `cgr.dev/chainguard/minio`, entrypoint `sh`, command creates `/data/langfuse` bucket then `minio server --address ":9000" --console-address ":9001" /data`, env MINIO_ROOT_USER=minio / MINIO_ROOT_PASSWORD, ports `9090:9000`, `127.0.0.1:9091:9001`, healthcheck `mc ready local`.
- `redis`: `docker.io/redis:7`, `--requirepass ${REDIS_AUTH} --maxmemory-policy noeviction` (noeviction is required), healthcheck `redis-cli ping` (auth: use `redis-cli -a $REDIS_AUTH ping` or accept the NOAUTH reply).
- `postgres`: `postgres:17` (separate from our warehouse; use a different host port and DB), `pg_isready -U postgres`.
Shared env (web+worker): `DATABASE_URL=postgresql://postgres:<pw>@postgres:5432/postgres`, `SALT`, `ENCRYPTION_KEY` (64 hex: `openssl rand -hex 32`), `NEXTAUTH_URL=http://localhost:3000`, `NEXTAUTH_SECRET` (web), `CLICKHOUSE_MIGRATION_URL=clickhouse://clickhouse:9000`, `CLICKHOUSE_URL=http://clickhouse:8123`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_CLUSTER_ENABLED=false`, `REDIS_HOST=redis`, `REDIS_PORT=6379`, `REDIS_AUTH`, `TELEMETRY_ENABLED=false` (optional), and S3 for events + media (+batch export): `LANGFUSE_S3_EVENT_UPLOAD_BUCKET=langfuse`, `..._REGION=auto`, `..._ENDPOINT=http://minio:9000`, `..._ACCESS_KEY_ID=minio`, `..._SECRET_ACCESS_KEY=<MINIO_ROOT_PASSWORD>`, `..._FORCE_PATH_STYLE=true`, `..._PREFIX=events/`; same pattern for `LANGFUSE_S3_MEDIA_UPLOAD_*` (endpoint `http://localhost:9090`, prefix `media/`) and `LANGFUSE_S3_BATCH_EXPORT_*`. Event upload bucket/creds are the essential ones for ingestion.
Headless init (web service env; optional, applied on startup if absent; no quotes around values in compose): `LANGFUSE_INIT_ORG_ID` (req), `LANGFUSE_INIT_ORG_NAME`, `LANGFUSE_INIT_PROJECT_ID` (req), `LANGFUSE_INIT_PROJECT_NAME`, `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` (req, e.g. `pk-lf-dev`), `LANGFUSE_INIT_PROJECT_SECRET_KEY` (req, e.g. `sk-lf-dev`), `LANGFUSE_INIT_USER_EMAIL` (req), `LANGFUSE_INIT_USER_PASSWORD` (req), `LANGFUSE_INIT_USER_NAME`. Org id is required whenever project/user vars are set. Then our app uses `LANGFUSE_PUBLIC_KEY`/`SECRET_KEY` = those values, `LANGFUSE_BASE_URL=http://localhost:3000`, and the trace URL project id = `LANGFUSE_INIT_PROJECT_ID`.
Health: web `GET http://localhost:3000/api/public/health` -> `{"status":"OK",...}`; takes ~2-3 min on first start (ClickHouse migrations). Worker health `GET :3030/api/health`. Compose healthcheck for web is not in the official file; add `wget -qO- http://localhost:3000/api/public/health` (image is alpine node; wget available - verify).
Note: only web (3000) needs the host; keep other ports localhost-bound or unpublished. Not verified by running docker here.
