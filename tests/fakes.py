"""Offline test doubles: an in-memory warehouse that answers canned queries."""

from __future__ import annotations

from collections.abc import Callable

from analyst.domain import Column, QueryResult, Role
from analyst.warehouse.base import WarehouseError

Responder = Callable[[str, Role], QueryResult]


class FakeWarehouse:
    """Returns the first registered result whose key is a substring of the SQL."""

    def __init__(self) -> None:
        self.responses: list[tuple[str, QueryResult | WarehouseError]] = []
        self.executed: list[tuple[Role, str]] = []

    @property
    def dialect(self) -> str:
        return "postgres"

    def add(self, contains: str, columns: list[str], rows: list[list[object]]) -> None:
        cols = [Column(name=c, type="numeric") for c in columns]
        self.responses.append(
            (contains, QueryResult(columns=cols, rows=rows, row_count=len(rows)))  # type: ignore[arg-type]
        )

    def fail(self, contains: str, message: str) -> None:
        self.responses.append((contains, WarehouseError(message)))

    def execute(self, sql: str, *, role: Role, row_limit: int, timeout_ms: int) -> QueryResult:
        self.executed.append((role, sql))
        for key, resp in self.responses:
            if key.lower() in sql.lower():
                if isinstance(resp, WarehouseError):
                    raise resp
                return resp
        raise WarehouseError(f"FakeWarehouse has no response for: {sql}")

    def close(self) -> None:
        return None
