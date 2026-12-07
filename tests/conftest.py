"""Shared fixtures. Integration fixtures start one Postgres 16 (pgvector) container per
session via Testcontainers and build the warehouse (tiny seed) and app-state databases."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse

import pytest

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]

# Tests never touch the network: no model downloads for retrieval, no Langfuse export,
# and no developer .env leaking into settings.
os.environ["EMBEDDING_BACKEND"] = "hash"
os.environ["LANGFUSE_PUBLIC_KEY"] = ""
os.environ["LANGFUSE_SECRET_KEY"] = ""

PG_IMAGE = "pgvector/pgvector:pg16"


@dataclass(frozen=True)
class PgUrls:
    admin: str  # superuser on the warehouse database
    finance: str
    regional: str
    appstate: str  # superuser on the app-state database


def _docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _with(
    url: str, *, user: str | None = None, password: str | None = None, db: str | None = None
) -> str:
    p = urlparse(url)
    netloc = p.netloc
    if user is not None:
        host = netloc.split("@", 1)[1]
        netloc = f"{user}:{password}@{host}"
    return urlunparse(p._replace(netloc=netloc, path=f"/{db}" if db else p.path))


@pytest.fixture(scope="session")
def pg_urls() -> Iterator[PgUrls]:
    if not _docker_available():
        pytest.skip("Docker is not available")
    from testcontainers.community.postgres import PostgresContainer

    from analyst.appstate.store import ensure_database
    from analyst.seed import seed_warehouse

    with PostgresContainer(PG_IMAGE, driver=None, dbname="warehouse") as pg:
        admin = pg.get_connection_url()
        urls = PgUrls(
            admin=admin,
            finance=_with(admin, user="app_finance", password="finance-test-pw"),
            regional=_with(admin, user="app_regional_emea", password="regional-test-pw"),
            appstate=_with(admin, db="appstate"),
        )
        seed_warehouse(
            urls.admin, finance_dsn=urls.finance, regional_dsn=urls.regional, scale="tiny"
        )
        ensure_database(admin, "appstate")
        yield urls
