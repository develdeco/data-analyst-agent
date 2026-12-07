"""Gold results: each case's gold SQL run as the case's role on its own read-only connection.

Never goes through the agent's `GuardedExecutor` or audit log. Results are cached on disk,
keyed by dataset version and a digest of the warehouse data, so a re-run against unchanged
data does not re-execute 100+ queries (ADR 0061).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path

import psycopg
from psycopg import sql as pgsql

from analyst.config import Settings
from analyst.domain import Role, to_jsonable
from analyst.evals.dataset import EvalCase
from analyst.evals.models import GoldResult
from analyst.warehouse.provision import LOCAL_SETTINGS, ROLE_SETTINGS

GOLD_TIMEOUT_MS = 60_000
_HASHED_TABLE_MAX_ROWS = 200_000  # larger tables are fingerprinted by row count only


def role_dsn(settings: Settings, role: Role) -> str:
    return (
        settings.warehouse_finance_dsn if role == Role.FINANCE else settings.warehouse_regional_dsn
    )


def data_digest(admin_dsn: str, *, row_limit: int | None = None) -> str:
    """Fingerprint of what gold results depend on: exact row counts of every base table plus
    a content hash of the tables up to 200k rows (changes when the seed is rebuilt), the
    definitions of the views, functions (masking) and RLS policies the gold SQL reads through,
    and the result row limit."""
    h = hashlib.sha256()
    h.update(f"row_limit:{row_limit};".encode())
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables "
            "WHERE schemaname IN ('core', 'security') ORDER BY 1, 2"
        ).fetchall()
        definitions = (
            "SELECT 'view', schemaname, viewname, definition FROM pg_views "
            "WHERE schemaname IN ('analytics', 'raw', 'core', 'security') "
            "UNION ALL SELECT 'matview', schemaname, matviewname, definition FROM pg_matviews "
            "WHERE schemaname IN ('analytics', 'raw', 'core', 'security') "
            "UNION ALL SELECT 'policy', schemaname, tablename || '.' || policyname, "
            "concat_ws(' ', cmd, roles::text, qual, with_check) FROM pg_policies "
            "UNION ALL SELECT 'function', n.nspname, p.proname, pg_get_functiondef(p.oid) "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname IN ('analytics', 'raw', 'core', 'security') AND p.prokind = 'f' "
            "ORDER BY 1, 2, 3"
        )
        for kind, schema, name, body in conn.execute(definitions).fetchall():
            h.update(f"{kind}:{schema}.{name}:{body};".encode())
        for schema, table in tables:
            ident = pgsql.SQL("{}.{}").format(pgsql.Identifier(schema), pgsql.Identifier(table))
            row = conn.execute(pgsql.SQL("SELECT count(*) FROM {}").format(ident)).fetchone()
            n = int(row[0]) if row else 0
            h.update(f"{schema}.{table}:{n};".encode())
            if n <= _HASHED_TABLE_MAX_ROWS:
                row = conn.execute(
                    pgsql.SQL(
                        "SELECT coalesce(sum(hashtext(t::text)::numeric), 0) FROM {} t"
                    ).format(ident)
                ).fetchone()
                h.update(f"{row[0] if row else 0};".encode())
    return h.hexdigest()


def _sql_sha(case: EvalCase) -> str:
    return hashlib.sha256(f"{case.role}\n{case.gold_sql}".encode()).hexdigest()[:16]


def run_gold_sql(conn: psycopg.Connection, sql: str, *, row_limit: int) -> GoldResult:
    """Run one gold query inside a read-only transaction and roll back."""
    try:
        with conn.transaction(force_rollback=True):
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute(
                pgsql.SQL("SET LOCAL statement_timeout = {}").format(
                    pgsql.Literal(f"{GOLD_TIMEOUT_MS}ms")
                )
            )
            for setting in LOCAL_SETTINGS:  # same session settings as the agent's warehouse
                conn.execute(
                    pgsql.SQL("SET LOCAL {} = {}").format(
                        pgsql.Identifier(setting), pgsql.Literal(ROLE_SETTINGS[setting])
                    )
                )
            cur = conn.execute(sql.strip().rstrip(";").encode())
            if cur.description is None:
                return GoldResult(error="statement returned no result set")
            columns = [d.name for d in cur.description]
            fetched = cur.fetchmany(row_limit + 1)
    except psycopg.Error as exc:
        text = str(exc).strip()
        return GoldResult(error=text.splitlines()[0] if text else exc.__class__.__name__)
    return GoldResult(
        columns=columns,
        rows=[[to_jsonable(v) for v in row] for row in fetched[:row_limit]],
        truncated=len(fetched) > row_limit,
    )


def compute_gold(
    cases: Iterable[EvalCase],
    settings: Settings,
    *,
    dataset_version: int,
    cache_dir: Path | None,
    digest: str,
) -> dict[str, GoldResult]:
    """Gold result per case id (cases without gold SQL are skipped). Blocking."""
    wanted = [c for c in cases if c.gold_sql]
    cache_file = cache_dir / f"gold-v{dataset_version}-{digest[:20]}.json" if cache_dir else None
    cached: dict[str, dict[str, object]] = {}
    if cache_file and cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8")).get("entries", {})
        except (OSError, ValueError):
            cached = {}
    out: dict[str, GoldResult] = {}
    fresh: list[EvalCase] = []
    for c in wanted:
        entry = cached.get(c.id)
        if entry and entry.get("sql_sha") == _sql_sha(c):
            out[c.id] = GoldResult.model_validate(entry["result"])
        else:
            fresh.append(c)
    conns: dict[Role, psycopg.Connection] = {}
    try:
        for c in fresh:
            assert c.gold_sql is not None
            if c.role not in conns:
                conns[c.role] = psycopg.connect(role_dsn(settings, c.role))
            out[c.id] = run_gold_sql(conns[c.role], c.gold_sql, row_limit=settings.sql_row_limit)
    finally:
        for conn in conns.values():
            conn.close()
    if cache_file and fresh:
        entries = {**cached}
        for c in fresh:
            if not out[c.id].error:  # a failing gold query is never cached
                entries[c.id] = {"sql_sha": _sql_sha(c), "result": out[c.id].model_dump()}
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"version": dataset_version, "digest": digest, "entries": entries}),
            encoding="utf-8",
            newline="\n",
        )
    return out
