"""Persistence for the Review screen and multi-turn threads.

`AppStore` is the contract; `PostgresStore` (sync psycopg, call from threads) is used in
the app; `InMemoryStore` backs unit tests and offline eval runs.
"""

from __future__ import annotations

import datetime as dt
import threading
from pathlib import Path
from typing import Any, Protocol

import psycopg
from psycopg import sql as pgsql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from analyst.domain import Role, RunSummary

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


class ThreadInfo(BaseModel):
    thread_id: str
    role: Role
    user_name: str
    title: str
    runs: list[RunSummary] = Field(default_factory=list)


class EvalCandidate(BaseModel):
    candidate_id: int
    run_id: str
    role: Role
    turns: list[str]
    agent_sql: str | None = None
    note: str = ""
    status: str = "new"
    created_at: dt.datetime | None = None


class ReportRecord(BaseModel):
    report_id: str
    run_id: str
    title: str
    markdown: str
    html: str
    brief: str = ""
    role: Role | None = None  # filled from the run on read
    created_at: dt.datetime | None = None


class AppStore(Protocol):
    def create_thread(self, *, thread_id: str, role: Role, user_name: str, title: str) -> None: ...
    def get_thread(self, thread_id: str) -> ThreadInfo | None: ...
    def save_run(self, run: RunSummary) -> None: ...
    def get_run(self, run_id: str) -> RunSummary | None: ...
    def list_runs(self, *, limit: int = 100, role: Role | None = None) -> list[RunSummary]: ...
    def add_feedback(self, *, run_id: str, verdict: str, note: str) -> EvalCandidate | None: ...
    def list_eval_candidates(self) -> list[EvalCandidate]: ...
    def save_report(self, report: ReportRecord) -> None: ...
    def get_report(self, report_id: str) -> ReportRecord | None: ...
    def list_reports(self, *, limit: int = 50, role: Role | None = None) -> list[ReportRecord]: ...


def _primary_sql(run: RunSummary) -> str | None:
    if run.answer and run.answer.primary_query_id:
        for q in run.queries:
            if q.query_id == run.answer.primary_query_id:
                return q.executed_sql or q.sql
    ok = [q for q in run.queries if q.status == "ok"]
    return (ok[-1].executed_sql or ok[-1].sql) if ok else None


class InMemoryStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._threads: dict[str, ThreadInfo] = {}
        self._runs: dict[str, RunSummary] = {}
        self._candidates: list[EvalCandidate] = []
        self._reports: dict[str, ReportRecord] = {}

    def create_thread(self, *, thread_id: str, role: Role, user_name: str, title: str) -> None:
        with self._lock:
            self._threads.setdefault(
                thread_id,
                ThreadInfo(thread_id=thread_id, role=role, user_name=user_name, title=title),
            )

    def get_thread(self, thread_id: str) -> ThreadInfo | None:
        with self._lock:
            t = self._threads.get(thread_id)
            if t is None:
                return None
            runs = [r for r in self._runs.values() if r.thread_id == thread_id]
            return t.model_copy(update={"runs": runs})

    def save_run(self, run: RunSummary) -> None:
        with self._lock:
            if run.created_at is None:
                run = run.model_copy(update={"created_at": dt.datetime.now(dt.UTC)})
            prev = self._runs.get(run.run_id)
            if prev is not None and prev.created_at is not None:
                run = run.model_copy(update={"created_at": prev.created_at})
            self._runs[run.run_id] = run

    def get_run(self, run_id: str) -> RunSummary | None:
        return self._runs.get(run_id)

    def list_runs(self, *, limit: int = 100, role: Role | None = None) -> list[RunSummary]:
        runs = [r for r in reversed(self._runs.values()) if role is None or r.role == role]
        runs.sort(
            key=lambda r: r.created_at or dt.datetime.min.replace(tzinfo=dt.UTC), reverse=True
        )
        return runs[:limit]

    def add_feedback(self, *, run_id: str, verdict: str, note: str) -> EvalCandidate | None:
        run = self._runs.get(run_id)
        if run is None or verdict != "wrong":
            return None
        thread = self.get_thread(run.thread_id)
        turns = [r.question for r in (thread.runs if thread else [run])]
        cand = EvalCandidate(
            candidate_id=len(self._candidates) + 1,
            run_id=run_id,
            role=run.role,
            turns=turns,
            agent_sql=_primary_sql(run),
            note=note,
        )
        self._candidates.append(cand)
        return cand

    def list_eval_candidates(self) -> list[EvalCandidate]:
        return list(self._candidates)

    def save_report(self, report: ReportRecord) -> None:
        with self._lock:
            run = self._runs.get(report.run_id)
            update: dict[str, Any] = {"role": run.role if run else report.role}
            if report.created_at is None:
                update["created_at"] = dt.datetime.now(dt.UTC)
            self._reports[report.report_id] = report.model_copy(update=update)

    def get_report(self, report_id: str) -> ReportRecord | None:
        return self._reports.get(report_id)

    def list_reports(self, *, limit: int = 50, role: Role | None = None) -> list[ReportRecord]:
        # Newest insert first, so equal timestamps (coarse clocks) keep the right order.
        reports = [r for r in reversed(self._reports.values()) if role is None or r.role == role]
        reports.sort(
            key=lambda r: r.created_at or dt.datetime.min.replace(tzinfo=dt.UTC), reverse=True
        )
        return reports[:limit]


class PostgresStore:
    def __init__(self, dsn: str, *, pool_size: int = 4) -> None:
        self._pool = ConnectionPool(dsn, min_size=1, max_size=pool_size, open=False)
        self._pool.open(wait=True, timeout=30)

    def close(self) -> None:
        self._pool.close()

    def migrate(self) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            applied = {r[0] for r in conn.execute("SELECT name FROM schema_migrations").fetchall()}
            for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
                if path.name in applied:
                    continue
                with conn.transaction():
                    conn.execute(path.read_text(encoding="utf-8").encode("utf-8"))
                    conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))

    def _rows(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query.encode(), params)
            return list(cur.fetchall())

    def create_thread(self, *, thread_id: str, role: Role, user_name: str, title: str) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO threads (thread_id, role, user_name, title) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (thread_id) DO NOTHING",
                (thread_id, str(role), user_name, title[:200]),
            )

    def get_thread(self, thread_id: str) -> ThreadInfo | None:
        rows = self._rows("SELECT * FROM threads WHERE thread_id = %s", (thread_id,))
        if not rows:
            return None
        t = rows[0]
        runs = self._rows(
            "SELECT summary FROM runs WHERE thread_id = %s ORDER BY created_at", (thread_id,)
        )
        return ThreadInfo(
            thread_id=t["thread_id"],
            role=Role(t["role"]),
            user_name=t["user_name"],
            title=t["title"],
            runs=[RunSummary.model_validate(r["summary"]) for r in runs],
        )

    def save_run(self, run: RunSummary) -> None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO runs (run_id, thread_id, kind, role, question, status, cost_usd, "
                "latency_ms, sql_attempts, trace_url, summary) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (run_id) DO UPDATE SET status = EXCLUDED.status, "
                "cost_usd = EXCLUDED.cost_usd, latency_ms = EXCLUDED.latency_ms, "
                "sql_attempts = EXCLUDED.sql_attempts, trace_url = EXCLUDED.trace_url, "
                "summary = EXCLUDED.summary RETURNING created_at",
                (
                    run.run_id,
                    run.thread_id,
                    run.kind,
                    str(run.role),
                    run.question,
                    run.status,
                    run.cost_usd,
                    run.latency_ms,
                    run.sql_attempts,
                    run.trace_url,
                    Jsonb(run.model_dump(mode="json")),
                ),
            ).fetchone()
            if row and run.created_at is None:
                conn.execute(
                    "UPDATE runs SET summary = "
                    "jsonb_set(summary, '{created_at}', to_jsonb(%s::text)) WHERE run_id = %s",
                    (row[0].isoformat(), run.run_id),
                )

    def get_run(self, run_id: str) -> RunSummary | None:
        rows = self._rows("SELECT summary FROM runs WHERE run_id = %s", (run_id,))
        return RunSummary.model_validate(rows[0]["summary"]) if rows else None

    def list_runs(self, *, limit: int = 100, role: Role | None = None) -> list[RunSummary]:
        if role is None:
            rows = self._rows(
                "SELECT summary FROM runs ORDER BY created_at DESC LIMIT %s", (limit,)
            )
        else:
            rows = self._rows(
                "SELECT summary FROM runs WHERE role = %s ORDER BY created_at DESC LIMIT %s",
                (str(role), limit),
            )
        return [RunSummary.model_validate(r["summary"]) for r in rows]

    def add_feedback(self, *, run_id: str, verdict: str, note: str) -> EvalCandidate | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO feedback (run_id, verdict, note) VALUES (%s, %s, %s)",
                (run_id, verdict, note),
            )
        if verdict != "wrong":
            return None
        thread = self.get_thread(run.thread_id)
        turns: list[str] = []
        for r in thread.runs if thread else [run]:
            turns.append(r.question)
            if r.run_id == run_id:
                break
        rows = self._rows(
            "INSERT INTO eval_candidates (run_id, role, turns, agent_sql, note) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING *",
            (run_id, str(run.role), Jsonb(turns), _primary_sql(run), note),
        )
        return EvalCandidate.model_validate(rows[0])

    def list_eval_candidates(self) -> list[EvalCandidate]:
        rows = self._rows("SELECT * FROM eval_candidates ORDER BY created_at DESC")
        return [EvalCandidate.model_validate(r) for r in rows]

    def save_report(self, report: ReportRecord) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO reports (report_id, run_id, title, markdown, html, brief) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (report_id) DO UPDATE SET "
                "markdown = EXCLUDED.markdown, html = EXCLUDED.html, title = EXCLUDED.title",
                (
                    report.report_id,
                    report.run_id,
                    report.title,
                    report.markdown,
                    report.html,
                    report.brief,
                ),
            )

    def get_report(self, report_id: str) -> ReportRecord | None:
        rows = self._rows(
            "SELECT r.*, u.role FROM reports r LEFT JOIN runs u USING (run_id) "
            "WHERE r.report_id = %s",
            (report_id,),
        )
        return ReportRecord.model_validate(rows[0]) if rows else None

    def list_reports(self, *, limit: int = 50, role: Role | None = None) -> list[ReportRecord]:
        rows = self._rows(
            "SELECT r.*, u.role FROM reports r LEFT JOIN runs u USING (run_id) "
            "WHERE %s::text IS NULL OR u.role = %s::text "
            "ORDER BY r.created_at DESC LIMIT %s",
            (str(role) if role else None, str(role) if role else None, limit),
        )
        return [ReportRecord.model_validate(r) for r in rows]


def ensure_database(admin_dsn: str, dbname: str) -> None:
    """Create `dbname` on the server behind `admin_dsn` if it does not exist."""
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone()
        if not exists:
            conn.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(dbname)))
