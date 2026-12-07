"""Create warehouse roles, schemas, views and row-level security.

Idempotent for roles; drops and recreates the schemas (and therefore all data).
Called by `analyst.seed` and by the integration-test fixtures.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote, urlparse

import psycopg
from psycopg import sql as pgsql

SQL_DIR = Path(__file__).parent / "sql"

GROUP_ROLES = ("warehouse_owner", "analyst_finance", "analyst_regional")

# Defaults stored on each agent login (ADR 0031). A login may change its own USERSET
# defaults with ALTER ROLE, so `PostgresWarehouse` re-applies the ones marked "local" per
# transaction; temp_file_limit is superuser-only and therefore cannot be tampered with.
ROLE_SETTINGS: dict[str, str] = {
    "default_transaction_read_only": "on",
    "statement_timeout": "30s",
    "idle_in_transaction_session_timeout": "60s",
    "lock_timeout": "5s",
    "work_mem": "32MB",
    "temp_file_limit": "256MB",
    "search_path": "analytics",
    "standard_conforming_strings": "on",
    "backslash_quote": "off",
}
# Applied with SET LOCAL by the warehouse on every query (statement_timeout comes per call).
# standard_conforming_strings, backslash_quote and search_path change how the server reads
# the text the validator approved, so a login must not be able to bend them (ADR 0031).
LOCAL_SETTINGS: tuple[str, ...] = (
    "idle_in_transaction_session_timeout",
    "lock_timeout",
    "work_mem",
    "search_path",
    "standard_conforming_strings",
    "backslash_quote",
)


def dsn_credentials(dsn: str) -> tuple[str, str]:
    parsed = urlparse(dsn)
    if not parsed.username or parsed.password is None:
        raise ValueError("role DSN must include a username and password")
    return unquote(parsed.username), unquote(parsed.password)


def provision_warehouse(
    admin_dsn: str, *, finance_dsn: str, regional_dsn: str, regional_region: str = "EMEA"
) -> None:
    finance_user, finance_pw = dsn_credentials(finance_dsn)
    regional_user, regional_pw = dsn_credentials(regional_dsn)
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        dbname = conn.info.dbname
        for role in GROUP_ROLES:
            _ensure_role(conn, role, login=False)
        _ensure_role(
            conn, finance_user, login=True, password=finance_pw, member_of="analyst_finance"
        )
        _ensure_role(
            conn, regional_user, login=True, password=regional_pw, member_of="analyst_regional"
        )
        for login in (finance_user, regional_user):
            ident = pgsql.Identifier(login)
            for setting, value in ROLE_SETTINGS.items():
                conn.execute(
                    pgsql.SQL("ALTER ROLE {} SET {} = {}").format(
                        ident, pgsql.Identifier(setting), pgsql.Literal(value)
                    )
                )
        db = pgsql.Identifier(dbname)
        conn.execute(pgsql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db))
        conn.execute(
            pgsql.SQL("GRANT CONNECT ON DATABASE {} TO analyst_finance, analyst_regional").format(
                db
            )
        )
        with conn.transaction():
            for path in sorted(SQL_DIR.glob("*.sql")):
                conn.execute(path.read_text(encoding="utf-8").encode("utf-8"))
            conn.execute(
                "INSERT INTO security.role_scope (role_name, region) VALUES (%s, %s)",
                (regional_user, regional_region),
            )


def _ensure_role(
    conn: psycopg.Connection,
    name: str,
    *,
    login: bool,
    password: str | None = None,
    member_of: str | None = None,
) -> None:
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
    ident = pgsql.Identifier(name)
    verb = "ALTER" if exists else "CREATE"
    options = pgsql.SQL("LOGIN") if login else pgsql.SQL("NOLOGIN")
    stmt = pgsql.SQL("{} ROLE {} WITH {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT").format(
        pgsql.SQL(verb), ident, options
    )
    if login:
        # INHERIT is needed so the login gets its group's SELECT grants.
        stmt = pgsql.SQL(
            "{} ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT"
        ).format(pgsql.SQL(verb), ident)
    conn.execute(stmt)
    if password is not None:
        conn.execute(
            pgsql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(ident, pgsql.Literal(password))
        )
    if member_of:
        conn.execute(pgsql.SQL("GRANT {} TO {}").format(pgsql.Identifier(member_of), ident))
