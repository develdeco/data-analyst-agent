"""The `Warehouse` interface. Another SQL dialect plugs in by implementing it."""

from __future__ import annotations

from typing import Protocol

from analyst.domain import QueryResult, Role


class WarehouseError(Exception):
    """A query failed inside the database. `message` is safe to show the agent."""

    def __init__(self, message: str, *, sqlstate: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.sqlstate = sqlstate


class QueryTimeoutError(WarehouseError):
    """The statement timeout fired."""


class WarehousePermissionError(WarehouseError):
    """The role lacks a privilege (the database, not the prompt, said no)."""


class Warehouse(Protocol):
    """Read-only, role-scoped access to the analytical database.

    Implementations must: run every statement as the login that belongs to `role`,
    inside a read-only transaction, with `timeout_ms` as the statement timeout, and
    return at most `row_limit` rows (setting `truncated` when more existed).
    Validation of the SQL text is NOT the warehouse's job (see `analyst.sqlsafety`).
    """

    @property
    def dialect(self) -> str:
        """sqlglot dialect name used to parse and render SQL for this warehouse."""
        ...

    def execute(self, sql: str, *, role: Role, row_limit: int, timeout_ms: int) -> QueryResult: ...

    def close(self) -> None: ...
