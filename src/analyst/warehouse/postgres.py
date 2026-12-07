"""Postgres implementation of `Warehouse`: one connection pool per demo role.

Uses sync psycopg (async psycopg cannot run on the Windows Proactor event loop);
async callers wrap calls in `asyncio.to_thread`.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

import psycopg
from psycopg import errors as pg_errors
from psycopg import sql as pgsql
from psycopg_pool import ConnectionPool

from analyst.domain import Column, QueryResult, Role, to_jsonable
from analyst.warehouse.base import QueryTimeoutError, WarehouseError, WarehousePermissionError
from analyst.warehouse.provision import LOCAL_SETTINGS, ROLE_SETTINGS


class PostgresWarehouse:
    def __init__(self, role_dsns: Mapping[Role, str], *, pool_size: int = 4) -> None:
        self._pools: dict[Role, ConnectionPool[Any]] = {}
        for role, dsn in role_dsns.items():
            pool: ConnectionPool[Any] = ConnectionPool(
                dsn, min_size=1, max_size=pool_size, open=False, kwargs={"autocommit": False}
            )
            pool.open(wait=True, timeout=30)
            self._pools[role] = pool

    @property
    def dialect(self) -> str:
        return "postgres"

    def execute(self, sql: str, *, role: Role, row_limit: int, timeout_ms: int) -> QueryResult:
        pool = self._pools.get(role)
        if pool is None:
            raise WarehouseError(f"no warehouse connection configured for role {role!s}")
        started = time.perf_counter()
        try:
            with pool.connection() as conn, conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute(
                    pgsql.SQL("SET LOCAL statement_timeout = {}").format(
                        pgsql.Literal(f"{int(timeout_ms)}ms")
                    )
                )
                for setting in LOCAL_SETTINGS:
                    conn.execute(
                        pgsql.SQL("SET LOCAL {} = {}").format(
                            pgsql.Identifier(setting), pgsql.Literal(ROLE_SETTINGS[setting])
                        )
                    )
                # Pipeline mode always uses the extended query protocol, which the server
                # restricts to a single statement: a second safety net behind the validator.
                # Results stay in text format, so every type arrives as Postgres prints it
                # (binary format has no loader for records, xml, money, bit strings ...).
                # No params: psycopg sends the text untouched (no %-placeholder parsing).
                with conn.pipeline() as pipe, conn.cursor() as cur:
                    cur.execute(sql.encode("utf-8"), prepare=False)
                    pipe.sync()  # wait for the result: the description is empty until then
                    if cur.description is None:
                        raise WarehouseError("statement returned no result set")
                    columns = [
                        Column(name=d.name, type=_type_name(conn, d.type_code))
                        for d in cur.description
                    ]
                    fetched = cur.fetchmany(row_limit + 1)
        except pg_errors.QueryCanceled as exc:
            raise QueryTimeoutError(
                f"query exceeded the {timeout_ms} ms statement timeout", sqlstate=exc.sqlstate
            ) from exc
        except pg_errors.InsufficientPrivilege as exc:
            raise WarehousePermissionError(_first_line(exc), sqlstate=exc.sqlstate) from exc
        except psycopg.Error as exc:
            raise WarehouseError(_first_line(exc), sqlstate=exc.sqlstate) from exc
        truncated = len(fetched) > row_limit
        rows = [[to_jsonable(v) for v in row] for row in fetched[:row_limit]]
        return QueryResult(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            duration_ms=(time.perf_counter() - started) * 1000,
        )

    def close(self) -> None:
        for pool in self._pools.values():
            pool.close()


def _type_name(conn: psycopg.Connection, oid: int) -> str:
    info = conn.adapters.types.get(oid)
    return info.name if info else str(oid)


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else exc.__class__.__name__
