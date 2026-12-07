"""Row-level security and masking, checked directly against Postgres (no agent)."""

from __future__ import annotations

import psycopg
import pytest

from tests.conftest import PgUrls

pytestmark = pytest.mark.integration


def scalar(url: str, sql: str) -> object:
    with psycopg.connect(url) as conn:
        row = conn.execute(sql.encode()).fetchone()
        assert row is not None
        return row[0]


def test_regional_role_sees_only_emea_accounts(pg_urls: PgUrls) -> None:
    regions = scalar(pg_urls.regional, "SELECT array_agg(DISTINCT region) FROM analytics.accounts")
    assert regions == ["EMEA"]
    finance_regions = scalar(
        pg_urls.finance, "SELECT count(DISTINCT coalesce(region, 'x')) FROM analytics.accounts"
    )
    assert isinstance(finance_regions, int)
    assert finance_regions > 1


def test_child_tables_follow_account_scope(pg_urls: PgUrls) -> None:
    leaked = scalar(
        pg_urls.regional,
        "SELECT count(*) FROM analytics.invoices i "
        "WHERE i.account_id NOT IN (SELECT account_id FROM analytics.accounts)",
    )
    assert leaked == 0
    total_admin = scalar(pg_urls.admin, "SELECT count(*) FROM core.invoices")
    total_regional = scalar(pg_urls.regional, "SELECT count(*) FROM analytics.invoices")
    assert isinstance(total_admin, int)
    assert isinstance(total_regional, int)
    assert 0 < total_regional < total_admin


def test_contact_fields_masked_for_regional_role(pg_urls: PgUrls) -> None:
    masked = scalar(
        pg_urls.regional, "SELECT array_agg(DISTINCT contact_email) FROM analytics.accounts"
    )
    assert masked == ["[masked]"]
    direct = scalar(pg_urls.regional, "SELECT count(*) FROM core.account_contacts")
    assert direct == 0
    visible = scalar(
        pg_urls.finance, "SELECT count(*) FROM analytics.accounts WHERE contact_email <> '[masked]'"
    )
    assert isinstance(visible, int)
    assert visible > 0


def test_agent_roles_cannot_write(pg_urls: PgUrls) -> None:
    for url in (pg_urls.finance, pg_urls.regional):
        with psycopg.connect(url) as conn, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("DELETE FROM core.accounts")
        with psycopg.connect(url, autocommit=True) as conn:
            # Even with the read-only default switched off, the role has no write grant.
            conn.execute("SET default_transaction_read_only = off")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("DELETE FROM core.accounts")
