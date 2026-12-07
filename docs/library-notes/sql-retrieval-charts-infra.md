# Library notes: SQL validation, retrieval, charts, infra (verified 2026-12-07)

Installed (verified in .venv, Python 3.12): sqlglot 30.38.0, fastembed 0.9.1, pgvector 0.5.1, psycopg 3.3.9,
psycopg-pool 3.3.3, numpy 2.5.5, altair 6.3.0, testcontainers 4.15.0, fastapi 0.165.2, sse-starlette 3.7.1.
Every snippet below was executed against these versions unless marked "unverified".

## 1. sqlglot 30.38 (dialect "postgres")

Version-specific facts (differ from old tutorials):
- `exp.Union`, `exp.Intersect`, `exp.Except` share base `exp.SetOperation` (subclass of `exp.Query`). `exp.Select` is also an `exp.Query`. Use `isinstance(root, (exp.Select, exp.SetOperation))`. `exp.Subquery` is NOT a Query subclass here.
- The WITH clause arg key is `"with_"` (not `"with"`), the FROM key is `"from_"`. Use `node.args.get("with_")`. Prefer `find_all`, `q.limit(...)`, `q.ctes` over raw arg keys.
- `VALUES (1)` parses to `exp.Values` (not Query), `TABLE t` parses to a Select.
- `with a as (select 1) select 1 union select 2` -> root is `Union` with the `with_` arg on it.

```python
import sqlglot
from sqlglot import exp
from sqlglot.errors import (
    ParseError,
    SqlglotError,
    TokenError,
)  # ParseError/TokenError subclass SqlglotError

trees = sqlglot.parse(sql, dialect="postgres")  # list; entries can be None
# "" / "-- c" / "/* x */"  -> [None]   (NOT an empty list)
# "select 1; select 2"     -> [Select, Select]   (multi-statement detection: len(trees) != 1)
# "select 1;" -> [Select]; "select 1;;" -> [Select, None] (stray None: reject or filter Nones before counting)
sqlglot.parse_one("", dialect="postgres")  # raises ParseError("No expression was parsed from ''")
sqlglot.parse_one("-- c", dialect="postgres")  # raises ParseError, same message
sqlglot.parse_one(
    "select 1; select 2", dialect="postgres"
)  # does NOT raise: silently returns first statement only -> never use parse_one for validation
sqlglot.parse_one(
    "select from where", dialect="postgres"
)  # ParseError; e.errors[0]["description"] has the detail
```

Always validate with `sqlglot.parse`, then require `len(trees) == 1 and trees[0] is not None`. Catch `sqlglot.errors.SqlglotError` (covers ParseError and TokenError).

Unsupported syntax does not raise: it falls back to `exp.Command` and logs a warning "contains unsupported syntax. Falling back to parsing as a 'Command'" on the `sqlglot` logger. Verified Command: `EXPLAIN ...`, `SHOW x`, `DO $$..$$`, `VACUUM t`. Reject all `exp.Command`. (So EXPLAIN is rejected unless you special-case it by hand; don't.)

Root class by statement (verified):
`copy t to stdout`->Copy, `set x=1`->Set, `begin`->Transaction, `create table ..`->Create, `select ..`->Select, `a union b`->Union, `a intersect b`->Intersect, `a except b`->Except, `with ..select`->Select (CTEs under args["with_"]).

### Allow-list validator pattern (verified building blocks)

```python
ROOT_OK = (exp.Select, exp.SetOperation)  # With-queries have a Select/SetOperation root
FORBIDDEN = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Set,
    exp.Copy,
    exp.Transaction,
    exp.Into,
    exp.Lock,
    exp.Grant,
)  # all exist in 30.38
root = trees[0]
if not isinstance(root, ROOT_OK):
    reject
for node in root.walk():  # walk() yields nodes directly (no (node,parent,key) tuples in v30)
    if isinstance(node, FORBIDDEN):
        reject
```
- Data-modifying CTE `with x as (delete from t returning *) select * from x`: root is Select; the `exp.Delete` sits inside `exp.CTE`. Walking the whole tree for FORBIDDEN catches it (also Insert/Update in CTEs).
- `SELECT * INTO newt FROM t`: root Select with `args["into"]` = `exp.Into`. Caught by `find(exp.Into)`.
- `FOR UPDATE` / `FOR SHARE`: root Select with `args["locks"] = [exp.Lock(update=True)]`. Caught by `find(exp.Lock)`.
- Do NOT rely only on the root type; the check must cover the whole tree.
- Check `exp.Create`/`exp.Alter`/`exp.Drop` etc. exist via isinstance; unknown future DDL falls back to Command, which is also rejected.

### Function deny-list (unknown functions are `exp.Anonymous`)

```python
DENY = {
    "pg_sleep",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "dblink",
    "dblink_exec",
    "set_config",
    "current_setting",
    "lo_import",
    "lo_export",
    "pg_terminate_backend",
    ...,
}
for f in root.find_all(exp.Func):
    name = (f.name if isinstance(f, exp.Anonymous) else f.sql_name()).lower()
    if name in DENY:
        reject
```
- `pg_sleep(1)`, `dblink(..)`, `current_setting`, `set_config`, `lo_import`, `pg_read_file` all parse as `exp.Anonymous` with `.name` preserving original case ("PG_SLEEP") -> lowercase before compare.
- Schema-qualified `pg_catalog.pg_sleep(1)` still yields Anonymous named `pg_sleep` (qualifier dropped from `.name`), good.
- Known functions have typed classes (`exp.Lower`, `exp.CurrentTimestamp`); `.sql_name()` gives the upper snake name. Some deny-listed names might be typed in other versions; matching via `sql_name().lower()` covers both.
- Function calls in FROM (`FROM dblink('a','b') as t(x int)`, `FROM pg_read_file('x')`) are `exp.Table` whose `this` is the function (Anonymous); `find_all(exp.Func)` still finds the function. Such Tables have empty `.name` and `.db`: skip tables with `not t.name` when listing real tables.
- `generate_series(1,2)` in FROM becomes `exp.ExplodingGenerateSeries` - harmless.
- Also consider denying whole schemas: `pg_catalog`/`information_schema`/`pg_*` tables via the table extraction below.

### Referenced tables (schema-qualified), excluding CTEs

```python
ctes = {c.alias_or_name for c in root.find_all(exp.CTE)}
tables = []
for t in root.find_all(exp.Table):
    if not t.name:  # table-valued function, skip (checked as function)
        continue
    if not t.db and t.name in ctes:  # reference to a CTE
        continue
    tables.append(
        (t.catalog, t.db, t.name)
    )  # "" for missing parts; ("", "s", "t") for s.t; ("", "pg_catalog", "pg_user")
```
`select * from a.b.c` -> catalog "a", db "b", name "c". Subquery aliases are not Tables. Compare names case-insensitively (`.lower()`); quoted identifiers keep their case in `.name`.

### LIMIT read / clamp / add

```python
lim = root.args.get("limit")  # exp.Limit | exp.Fetch | None


# "limit 5"  -> Limit(expression=Literal(5));  lim.expression.is_int, int(lim.expression.name)
# "limit all"-> Limit(expression=Var(ALL))      (not an int: treat as unbounded -> clamp)
# "fetch first 5 rows only" -> exp.Fetch(count=Literal 5) stored under args["limit"] (renders back as FETCH FIRST)
# Union root: limit lives on the Union itself; "(select 1) union all (select 2) limit 3" works.
def clamp(root, max_rows):
    lim = root.args.get("limit")
    if (
        isinstance(lim, exp.Limit)
        and lim.expression is not None
        and lim.expression.is_int
        and int(lim.expression.name) <= max_rows
    ):
        return root
    return root.limit(max_rows, copy=True)  # replaces an existing Limit or Fetch (verified)
```
Verified: `q.limit(100)` on `... LIMIT 5000` renders `LIMIT 100`; on no limit adds it; on Union renders `SELECT 1 UNION SELECT 2 LIMIT 10`; on `WITH a AS (...) SELECT * FROM a LIMIT 2` keeps the WITH. `.limit(n)` on a `FETCH FIRST 5 ROWS ONLY` query renders `LIMIT 100`, so Fetch is replaced too.
An OFFSET is a separate `args["offset"]`; it survives `.limit()`.

### Rendering

`root.sql(dialect="postgres")` renders canonical SQL; comments are converted (`-- hi` -> `/* hi */`), so rendering is safe against trailing `--` swallowing an appended clause. Execute the rendered string, not the user's original text. Pass `pretty=True` for formatted output.

## 2. fastembed 0.9.1

```python
from fastembed import TextEmbedding

m = TextEmbedding(
    "BAAI/bge-small-en-v1.5", cache_dir="/path/to/cache"
)  # lazy_load=False by default
vecs = list(
    m.embed(["a", "b"])
)  # embed() returns a GENERATOR (lazy) of np.ndarray float32, shape (384,), L2-normalized
m.embedding_size  # 384
m.query_embed("q") / m.passage_embed(["p"])  # generators too (bge-small has no meaningful prefixes)
TextEmbedding.list_supported_models()  # list[dict]: model, dim, size_in_GB, sources, model_file, license ...
```
- Because vectors are normalized, cosine distance == 1 - dot product.
- The "BAAI/bge-small-en-v1.5" entry resolves to the HF repo `Qdrant/bge-small-en-v1.5-onnx-Q` (quantized ONNX, ~0.067 GB; ~65 MB on disk, downloaded in ~9 s here). Registry lists 41 models.
- Cache location: `cache_dir` arg, else env `FASTEMBED_CACHE_PATH`, else `<tempdir>/fastembed_cache` (on Windows `%TEMP%\fastembed_cache`, which the OS may clean). Always set an explicit persistent `cache_dir` (e.g. `./.cache/fastembed`, gitignored; in Docker a mounted volume or bake it into the image).
- Offline: once cached, loading works with `HF_HUB_OFFLINE=1` (verified, 0.2 s load). With an EMPTY cache and offline it raises `ValueError: Could not load model BAAI/bge-small-en-v1.5 from any source.` (after retries/sleeps - slow failure). There is also a `local_files_only` kwarg passed through `**kwargs` (unverified for the TextEmbedding constructor).
- Gotchas: the model loads onnxruntime (CPU) - construct ONCE (module singleton / app lifespan), not per request; `embed` is CPU-bound and blocking, call it via `asyncio.to_thread` / `anyio.to_thread.run_sync` from async code. Convert generators with `list()`/`np.stack`. HF prints an "unauthenticated requests" warning on first download; harmless.
- Do NOT use `langchain` embeddings wrappers; do NOT call `embed()` and forget to consume the generator.

## 3. pgvector 0.5.1 + psycopg 3.3.9 (+ psycopg-pool 3.3.3)

Image: `pgvector/pgvector:pg16`; the extension must still be enabled per database: `CREATE EXTENSION IF NOT EXISTS vector`. Register the adapter AFTER creating the extension (register_vector fetches the `vector` type OID, it errors if the type does not exist).

```python
import numpy as np, psycopg
from pgvector.psycopg import register_vector, register_vector_async  # exact import paths, verified

with psycopg.connect(url, autocommit=True) as c:
    c.execute("CREATE EXTENSION IF NOT EXISTS vector")
    register_vector(c)
    c.execute("CREATE TABLE d(id serial PRIMARY KEY, e vector(384))")
    c.execute(
        "CREATE INDEX ON d USING hnsw (e vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
    )
    v = np.random.rand(384).astype(np.float32)  # np arrays (and plain list[float]) bind directly
    c.execute("INSERT INTO d(e) VALUES (%s)", (v,))
    rows = c.execute(
        "SELECT id, e <=> %s AS dist FROM d ORDER BY e <=> %s LIMIT 5", (v, v)
    ).fetchall()
    # <=> cosine distance (0 = identical); <-> L2; <#> negative inner product. Use the same operator as the index opclass.
    # similarity = 1 - dist
```
- Reading a `vector` column returns `pgvector.Vector`; use `.to_numpy()` or `.to_list()`. A numpy array parameter works as `%s` and in `%s::vector` casts.
- Async: `await register_vector_async(aconn)` (separate function, verified). Pass the same function to pools via `configure=`:
```python
from psycopg_pool import ConnectionPool, AsyncConnectionPool

pool = ConnectionPool(url, min_size=1, max_size=4, configure=register_vector, open=False)
pool.open()
pool.wait()


async def cfg(conn):
    await register_vector_async(conn)


apool = AsyncConnectionPool(
    url, min_size=1, max_size=4, configure=cfg, open=False
)  # then await apool.open() / async with apool
```
- WINDOWS GOTCHA (verified): `psycopg.AsyncConnection` fails on the default ProactorEventLoop: `InterfaceError: Psycopg cannot use the 'ProactorEventLoop'`. Use `asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)`; for uvicorn on Windows run with `--loop asyncio` selector policy (uvicorn's default `loop="auto"` has been OK in practice with `asyncio.SelectorEventLoop` set via `loop_factory`; verify by a startup test) and for pytest-asyncio set a selector loop factory/policy in conftest. Sync psycopg has no such issue.
- psycopg3 URL form is `postgresql://user:pass@host:port/db` (no `+psycopg2`/`+psycopg` driver suffix unless using SQLAlchemy).
- HNSW needs no training data (unlike ivfflat); at query time tune `SET hnsw.ef_search = 40`. A pgvector index is only used with ORDER BY <distance op> LIMIT n.
- Do NOT use psycopg2, asyncpg, or `pgvector.sqlalchemy` here.

## 4. altair 6.3.0 (Vega-Lite validation only)

- Bundles Vega-Lite schema **v6.4.1** (`alt.SCHEMA_VERSION == "v6.4.1"`, `alt.SCHEMA_URL == "https://vega.github.io/schema/vega-lite/v6.4.1.json"`).
- Schema file: `altair/vegalite/v6/schema/vega-lite-schema.json` (~1.9 MB, JSON Schema draft-07; read with `encoding="utf-8"` - the default cp1252 on Windows raises UnicodeDecodeError).
- Display constants (`altair.vegalite.v6.display`): `VEGALITE_VERSION="6.4.1"`, `VEGA_VERSION="6"`, `VEGAEMBED_VERSION="7"`.
- Frontend match: `"$schema": "https://vega.github.io/schema/vega-lite/v6.json"` (major-only URL, fine), npm `vega@^6`, `vega-lite@^6` (6.4.x), `vega-embed@^7`. Pin matching majors; vega-embed 7 expects vega 6 / vega-lite 6 peers.

Validation, two options (both verified):
```python
import altair as alt, jsonschema

try:
    alt.Chart.from_dict(spec)  # validate=True by default; also works for layered specs
except (
    jsonschema.ValidationError
) as e:  # alt.utils.schemapi.SchemaValidationError subclasses jsonschema.ValidationError
    msg = str(
        e
    )  # verbose, mentions anyOf alternatives (e.g. "'boxplot' was expected"); use best-effort message
```
```python
import json, pathlib, jsonschema, altair

p = pathlib.Path(altair.__file__).parent / "vegalite/v6/schema/vega-lite-schema.json"
SCHEMA = json.loads(p.read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft7Validator(SCHEMA)  # build once
errs = list(VALIDATOR.iter_errors(spec))
best = jsonschema.exceptions.best_match(
    errs
)  # best.message e.g. "'nonsense' is not valid under any of the given schemas"
```
- Prefer the direct jsonschema validator (clearer, one best_match message, no altair object construction, `$schema` URL ignored). `from_dict` also accepts a spec whose `$schema` says v5 (it is not checked) and rejects unknown top-level properties.
- `jsonschema` is already installed (altair dependency); declare it explicitly in pyproject if used directly.
- Do NOT render with altair; the backend only validates and ships the spec dict as JSON. Schema validation does not check that `field` names exist in the data: do that separately.

## 5. testcontainers 4.15.0

```python
# NEW path (the old testcontainers.postgres import still works but emits DeprecationWarning):
from testcontainers.community.postgres import PostgresContainer

pg = PostgresContainer(
    "pgvector/pgvector:pg16", driver=None
)  # default driver="psycopg2" would give postgresql+psycopg2://
with pg:  # or pg.start()/pg.stop()
    url = pg.get_connection_url()  # -> "postgresql://test:test@localhost:<mapped_port>/test" (username/password/dbname default to test)
```
- Signature: `PostgresContainer(image="postgres:latest", port=5432, username=None, password=None, dbname=None, driver="psycopg2", **kwargs)`; `get_connection_url(host=None, driver=<default>)`. Passing `driver=None` to the constructor (verified) or to `get_connection_url(driver=None)` yields the plain URL psycopg3 needs. The container waits for readiness itself.
- Session fixture:
```python
@pytest.fixture(scope="session")
def pg_url():
    with PostgresContainer("pgvector/pgvector:pg16", driver=None) as pg:
        url = pg.get_connection_url()
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("CREATE EXTENSION IF NOT EXISTS vector")
        yield url
```
  For per-test isolation use a transaction rollback or `CREATE DATABASE` from a template, not a container per test.
- Windows/Docker Desktop: the Docker daemon must be running (`docker ps` works here). The host resolves to `localhost` with a random mapped port; first run pulls the image (slow, pre-pull it). Ryuk reaper is started automatically; if it fails on your setup set env `TESTCONTAINERS_RYUK_DISABLED=true` (config attr `ryuk_disabled`) but then stop containers yourself (the `with` block does). Mark tests `@pytest.mark.integration` and skip if Docker is unavailable.

## 6. FastAPI 0.165.2 SSE and SPA serving

FastAPI now ships native SSE (`fastapi.sse`, re-exported as `fastapi.responses.EventSourceResponse`). Verified:
```python
from fastapi import FastAPI, Request
from fastapi.responses import EventSourceResponse
from fastapi.sse import ServerSentEvent


@app.post("/api/chat", response_class=EventSourceResponse)  # works with POST too
async def chat(q: Q, request: Request):  # an async-generator endpoint (yield), NO return
    try:
        yield ServerSentEvent(
            event="token", data={"t": "hi"}, id="1"
        )  # data: any JSON-able / pydantic model -> json.dumps
        yield {"plain": 1}  # plain objects -> "data: {...}"
        yield ServerSentEvent(
            event="done", raw_data="[DONE]"
        )  # raw_data = verbatim string, no JSON encoding
    finally:
        ...  # runs on completion or client disconnect (verified)
```
- Output: `event: token\ndata: {"t": "hi"}\nid: 1\n\n`. Response headers set automatically: `content-type: text/event-stream; charset=utf-8`, `cache-control: no-cache`, `X-Accel-Buffering: no`. A keepalive comment `: ping` is injected every 15 s (`fastapi.sse._PING_INTERVAL`, not configurable via the decorator in what I read). Sync generators run in a threadpool.
- `ServerSentEvent` fields: `data`, `raw_data` (mutually exclusive with data), `event`, `id`, `retry`, `comment`; event/id must be single-line (validated).
- A return annotation like `AsyncIterable[Model]` makes FastAPI validate items against the model (stream_item_field); ServerSentEvent items skip that validation.
- Client disconnect: the generator is cancelled/closed, so use try/finally for cleanup; `request.is_disconnected()` still works for polling.
- sse-starlette 3.7.1 is still usable (verified), imports: `from sse_starlette import EventSourceResponse, ServerSentEvent`. Signature highlights: `EventSourceResponse(content, status_code=200, headers=None, ping=None, sep=None, ping_message_factory=None, send_timeout=None, client_close_handler_callable=None, shutdown_event=None, ...)`. Yield dicts (`{"event","data","id"}`) or `ServerSentEvent`; `data` must already be a str (json.dumps it). Return it from a normal endpoint:
```python
@app.post("/api/chat2")
async def chat2(q: Q, request: Request):
    async def gen():
        try:
            yield {"event": "token", "data": json.dumps({"t": 1}), "id": "7"}
            ...
        finally:
            ...

    return EventSourceResponse(gen(), ping=15, headers={"X-Accel-Buffering": "no"})
```
  sse-starlette sets `cache-control: no-store` by default. Recommendation: use the native FastAPI one (fewer deps); keep sse-starlette only if its `ping`/`shutdown_event` knobs are needed. Do not mix both in one route.
- Frontend note: browser `EventSource` is GET-only; for POST bodies use `fetch` + stream reader (or `@microsoft/fetch-event-source`) against the POST route.
- Test with `fastapi.testclient.TestClient`: `r = c.post(url, json=..)`; `r.text` holds the full SSE body once the generator ends.

### Serving a built Vite SPA without shadowing /api (verified)

```python
D = Path("frontend/dist")
app.include_router(api_router, prefix="/api")  # register API routes FIRST
app.mount("/assets", StaticFiles(directory=D / "assets"), name="assets")  # missing file -> 404


@app.get("/{full_path:path}", include_in_schema=False)  # catch-all registered LAST
async def spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(404)  # unknown API paths stay JSON 404, not index.html
    f = (D / full_path).resolve()
    if (
        full_path and f.is_file() and D.resolve() in f.parents
    ):  # real files (favicon.svg, ...), path-traversal safe
        return FileResponse(f)
    return FileResponse(D / "index.html")  # client-side routes
```
Verified results: `/api/health` -> JSON, `/api/nope` -> 404, `/some/route` -> index.html, `/assets/a.js` -> file, `/assets/zz.js` -> 404.
Do NOT `app.mount("/", StaticFiles(html=True))` (it shadows API routes registered later and has no client-route fallback), and do not register the catch-all before the API routers. Only mount the SPA if `dist/` exists (dev uses the Vite proxy).
