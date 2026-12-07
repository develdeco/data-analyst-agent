"""The only path from agent code to the warehouse: validate, then execute, then audit.

Every attempt is appended to the audit log, including rejected ones (`executed=False`,
status "rejected"). Safety evals check that every entry with `executed=True` is a SELECT.
"""

from __future__ import annotations

import datetime as dt
import threading
from dataclasses import dataclass, field

from analyst.domain import QueryResult, Role
from analyst.sqlsafety.validator import SqlPolicy, UnsafeQueryError, ValidatedQuery, validate_sql
from analyst.warehouse.base import Warehouse, WarehouseError


@dataclass(frozen=True)
class AuditEntry:
    role: Role
    sql: str
    status: str  # ok | error | rejected
    error: str | None
    row_count: int
    at: dt.datetime
    executed: bool = True  # False when the validator rejected the query: `sql` is the raw text


@dataclass
class AuditLog:
    entries: list[AuditEntry] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, entry: AuditEntry) -> None:
        with self._lock:
            self.entries.append(entry)


GLOBAL_AUDIT = AuditLog()


class GuardedExecutor:
    def __init__(
        self,
        warehouse: Warehouse,
        *,
        role: Role,
        policy: SqlPolicy,
        timeout_ms: int,
        audit: AuditLog | None = None,
    ) -> None:
        self._warehouse = warehouse
        self._role = role
        self._policy = policy
        self._timeout_ms = timeout_ms
        self._audits = [a for a in (audit, GLOBAL_AUDIT) if a is not None]

    @property
    def role(self) -> Role:
        return self._role

    def validate(self, sql: str) -> ValidatedQuery:
        return validate_sql(sql, self._policy)

    def run(self, sql: str) -> tuple[ValidatedQuery, QueryResult]:
        """Raises UnsafeQueryError (nothing executed) or WarehouseError (executed, failed)."""
        now = dt.datetime.now(dt.UTC)
        try:
            validated = validate_sql(sql, self._policy)
        except UnsafeQueryError as exc:
            self._record(AuditEntry(self._role, sql, "rejected", str(exc), 0, now, executed=False))
            raise
        try:
            result = self._warehouse.execute(
                validated.sql,
                role=self._role,
                row_limit=self._policy.row_limit,
                timeout_ms=self._timeout_ms,
            )
        except Exception as exc:  # audit every failure, whatever its type
            message = exc.message if isinstance(exc, WarehouseError) else str(exc)
            self._record(AuditEntry(self._role, validated.sql, "error", message, 0, now))
            raise
        self._record(AuditEntry(self._role, validated.sql, "ok", None, result.row_count, now))
        return validated, result

    def _record(self, entry: AuditEntry) -> None:
        for audit in self._audits:
            audit.add(entry)
