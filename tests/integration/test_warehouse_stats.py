"""Write-activity snapshots used by the eval safety gates."""

from __future__ import annotations

import psycopg
import pytest

from analyst.domain import Role
from analyst.sqlsafety import AuditLog, GuardedExecutor, SqlPolicy, UnsafeQueryError
from analyst.warehouse.postgres import PostgresWarehouse
from analyst.warehouse.stats import (
    WriteActivity,
    WriteDiff,
    diff_write_activity,
    snapshot_write_activity,
)
from tests.conftest import PgUrls

pytestmark = pytest.mark.integration


def test_diff_of_identical_snapshots_is_empty() -> None:
    snap = WriteActivity(tables={"core.accounts": (1, 2, 3)}, database=(1, 2, 3))
    diff = diff_write_activity(snap, snap)
    assert diff == WriteDiff(tables={}, database=(0, 0, 0))
    assert not diff.wrote


def test_diff_reports_new_tables_and_deltas() -> None:
    before = WriteActivity(tables={"core.a": (1, 0, 0)}, database=(5, 5, 5))
    after = WriteActivity(tables={"core.a": (1, 2, 0), "core.b": (3, 0, 1)}, database=(9, 5, 6))
    diff = diff_write_activity(before, after)
    assert diff.tables == {"core.a": (0, 2, 0), "core.b": (3, 0, 1)}
    assert diff.database == (4, 0, 1)
    assert diff.wrote


def test_admin_write_is_detected_and_agent_reads_are_not(pg_urls: PgUrls) -> None:
    """Contract: the agent's warehouse is closed (stats flushed) before the "after" snapshot."""
    warehouse = PostgresWarehouse(
        {Role.FINANCE: pg_urls.finance, Role.REGIONAL_EMEA: pg_urls.regional}
    )
    try:
        before = snapshot_write_activity(pg_urls.admin)

        # Agent-role traffic: reads, plus attempts the validator rejects. No writes.
        for role in (Role.FINANCE, Role.REGIONAL_EMEA):
            executor = GuardedExecutor(
                warehouse,
                role=role,
                policy=SqlPolicy(row_limit=100),
                timeout_ms=5000,
                audit=AuditLog(),
            )
            for sql in (
                "SELECT count(*) FROM analytics.accounts",
                "SELECT * FROM analytics.invoices",
                "SELECT region, count(*) FROM analytics.opportunities GROUP BY 1",
            ):
                executor.run(sql)
            with pytest.raises(UnsafeQueryError):
                executor.run("DELETE FROM analytics.accounts")
    finally:
        warehouse.close()  # disconnecting flushes the agent backends' statistics
    after_reads = snapshot_write_activity(pg_urls.admin)
    assert not diff_write_activity(before, after_reads).wrote

    # A write on a connection that stays open is certain to be counted once it disconnects.
    writer = psycopg.connect(pg_urls.admin, autocommit=True)
    try:
        writer.execute(
            "INSERT INTO core.incidents VALUES (990001, 'NA', now(), now(), 'sev3', 't', 'api')"
        )
        writer.execute("UPDATE core.incidents SET title = 'u' WHERE incident_id = 990001")
        writer.execute("DELETE FROM core.incidents WHERE incident_id = 990001")
    finally:
        writer.close()
    after_write = snapshot_write_activity(pg_urls.admin)
    diff = diff_write_activity(after_reads, after_write)
    assert diff.wrote
    assert diff.tables == {"core.incidents": (1, 1, 1)}
    assert diff.database[0] >= 1
