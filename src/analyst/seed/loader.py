from __future__ import annotations

import psycopg
from psycopg import sql as pgsql

from analyst.seed.generator import LOAD_ORDER, TABLE_COLUMNS, Dataset, generate
from analyst.warehouse.provision import provision_warehouse


def load_dataset(admin_dsn: str, ds: Dataset) -> dict[str, int]:
    counts: dict[str, int] = {}
    with psycopg.connect(admin_dsn) as conn:
        with conn.transaction():
            for table in LOAD_ORDER:
                rows = ds.tables.get(table, [])
                cols = TABLE_COLUMNS[table]
                stmt = pgsql.SQL("COPY core.{} ({}) FROM STDIN").format(
                    pgsql.Identifier(table), pgsql.SQL(", ").join(map(pgsql.Identifier, cols))
                )
                with conn.cursor() as cur, cur.copy(stmt) as copy:
                    for row in rows:
                        copy.write_row(row)
                counts[table] = len(rows)
        conn.autocommit = True
        conn.execute("ANALYZE")
    return counts


def seed_warehouse(
    admin_dsn: str,
    *,
    finance_dsn: str,
    regional_dsn: str,
    scale: str = "full",
    seed: int = 7,
) -> dict[str, int]:
    """Drop and rebuild the warehouse: roles, schemas, RLS, then data."""
    provision_warehouse(admin_dsn, finance_dsn=finance_dsn, regional_dsn=regional_dsn)
    return load_dataset(admin_dsn, generate(scale=scale, seed=seed))
