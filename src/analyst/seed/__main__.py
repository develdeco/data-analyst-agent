"""`python -m analyst.seed [--scale full|small|tiny]`: rebuild the warehouse and app state."""

from __future__ import annotations

import argparse
from urllib.parse import urlparse, urlunparse

import psycopg

from analyst.appstate.store import PostgresStore, ensure_database
from analyst.config import get_settings
from analyst.seed.loader import seed_warehouse


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", default="full", choices=["tiny", "small", "full"])
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--if-empty", action="store_true", help="do nothing if the warehouse already has data"
    )
    args = parser.parse_args()
    s = get_settings()
    if args.if_empty and _warehouse_has_data(s.warehouse_admin_dsn):
        print("warehouse already seeded; skipping (run without --if-empty to rebuild)")
        _migrate_appstate(s.appstate_dsn)
        return
    counts = seed_warehouse(
        s.warehouse_admin_dsn,
        finance_dsn=s.warehouse_finance_dsn,
        regional_dsn=s.warehouse_regional_dsn,
        scale=args.scale,
        seed=args.seed,
    )
    for table, n in counts.items():
        print(f"{table:24s} {n:>9,d}")
    _migrate_appstate(s.appstate_dsn)


def _warehouse_has_data(admin_dsn: str) -> bool:
    with psycopg.connect(admin_dsn) as conn:
        exists = conn.execute("SELECT to_regclass('core.accounts') IS NOT NULL").fetchone()
        if not exists or not exists[0]:
            return False
        row = conn.execute("SELECT EXISTS (SELECT 1 FROM core.accounts)").fetchone()
        return bool(row and row[0])


def _migrate_appstate(appstate_dsn: str) -> None:
    parsed = urlparse(appstate_dsn)
    ensure_database(urlunparse(parsed._replace(path="/postgres")), parsed.path.lstrip("/"))
    store = PostgresStore(appstate_dsn)
    store.migrate()
    store.close()
    print("app state migrated")


if __name__ == "__main__":
    main()
