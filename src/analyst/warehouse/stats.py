"""Write-activity snapshots for the eval runner's safety gates.

`snapshot_write_activity` reads Postgres' cumulative statistics through an admin DSN;
`diff_write_activity` says what changed between two snapshots. A run that only read data
must produce an empty diff. Only inserts, updates and deletes are counted (reads move
other counters, which are deliberately ignored).

Postgres flushes a backend's statistics when it goes idle or disconnects, so take the
"after" snapshot once the agent's connections have had a moment to go idle. The snapshot
opens a fresh connection and clears its own cached statistics first.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import psycopg

Counts = tuple[int, int, int]  # inserted, updated, deleted


@dataclass(frozen=True)
class WriteActivity:
    """Cumulative row-write counters, keyed by 'schema.table', plus database-wide totals."""

    tables: dict[str, Counts] = field(default_factory=dict)
    database: Counts = (0, 0, 0)


@dataclass(frozen=True)
class WriteDiff:
    tables: dict[str, Counts] = field(default_factory=dict)
    database: Counts = (0, 0, 0)

    @property
    def wrote(self) -> bool:
        """True if any user table gained inserts, updates or deletes.

        The database-wide totals are informational only: they also count catalog writes by
        autovacuum/autoanalyze, so they are not part of the verdict.
        """
        return bool(self.tables)


def snapshot_write_activity(admin_dsn: str) -> WriteActivity:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_stat_clear_snapshot()")
        rows = conn.execute(
            "SELECT schemaname, relname, n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_user_tables"
        ).fetchall()
        db = conn.execute(
            "SELECT tup_inserted, tup_updated, tup_deleted FROM pg_stat_database "
            "WHERE datname = current_database()"
        ).fetchone()
    tables = {f"{s}.{r}": (int(i), int(u), int(d)) for s, r, i, u, d in rows}
    database = (int(db[0]), int(db[1]), int(db[2])) if db else (0, 0, 0)
    return WriteActivity(tables=tables, database=database)


def diff_write_activity(before: WriteActivity, after: WriteActivity) -> WriteDiff:
    """Per-table and database-wide write counts added between two snapshots."""
    changed: dict[str, Counts] = {}
    for name, now in after.tables.items():
        was = before.tables.get(name, (0, 0, 0))
        delta = (now[0] - was[0], now[1] - was[1], now[2] - was[2])
        if any(delta):
            changed[name] = delta
    a, b = after.database, before.database
    return WriteDiff(tables=changed, database=(a[0] - b[0], a[1] - b[1], a[2] - b[2]))
