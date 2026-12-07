"""Database-layer guarantees, checked by connecting directly as the agent logins.

Nothing here goes through the SQL validator: these tests prove that Postgres itself (roles,
grants, row-level security, role settings) enforces read-only access and region scope.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from urllib.parse import urlparse

import psycopg
import pytest
from psycopg import errors as pgerr

from tests.conftest import PgUrls

pytestmark = pytest.mark.integration

ANALYTICS_VIEWS = [
    "plans",
    "plan_prices",
    "accounts",
    "users",
    "subscriptions",
    "subscription_events",
    "invoices",
    "payments",
    "daily_usage",
    "support_tickets",
    "opportunities",
    "incidents",
]
# Views whose rows belong to an account and are scoped through core.accounts.
ACCOUNT_SCOPED = [
    "users",
    "subscriptions",
    "subscription_events",
    "invoices",
    "payments",
    "daily_usage",
    "support_tickets",
]
# Writes must fail; which error depends on the layer that stops them.
WRITE_ERRORS = (
    pgerr.InsufficientPrivilege,
    pgerr.ReadOnlySqlTransaction,
    pgerr.ObjectNotInPrerequisiteState,  # join views are not updatable at all
    pgerr.WrongObjectType,  # TRUNCATE on a view
)
# With the read-only default switched off only grants can stop a write: no ReadOnlySqlTransaction.
GRANT_ERRORS = tuple(e for e in WRITE_ERRORS if e is not pgerr.ReadOnlySqlTransaction)


def scalar(url: str, sql: str) -> object:
    with psycopg.connect(url) as conn:
        row = conn.execute(sql.encode()).fetchone()
        assert row is not None
        return row[0]


def id_set(url: str, query: str) -> set[object]:
    """Values of a single array_agg column as a set (empty when no rows)."""
    value = scalar(url, query)
    assert value is None or isinstance(value, list)
    return set(value or [])


def count(url: str, sql: str) -> int:
    value = scalar(url, sql)
    assert isinstance(value, int)
    return value


@pytest.fixture(scope="module")
def extra_rows(pg_urls: PgUrls) -> Iterator[None]:
    """Edge-case rows the tiny seed lacks: prospects without an account, other-region
    incidents and raw events. Removed afterwards so other tests see the seed unchanged."""
    with psycopg.connect(pg_urls.admin, autocommit=True) as conn:
        emea_acc = conn.execute(
            "SELECT account_id FROM core.accounts WHERE region = 'EMEA' LIMIT 1"
        ).fetchone()
        apac_acc = conn.execute(
            "SELECT account_id FROM core.accounts WHERE region = 'APAC' LIMIT 1"
        ).fetchone()
        assert emea_acc
        assert apac_acc
        for oid, region in ((900001, "EMEA"), (900002, "APAC"), (900003, None)):
            conn.execute(
                "INSERT INTO core.opportunities (opportunity_id, account_id, opportunity_name, "
                "opportunity_type, segment, region, stage, amount_usd, created_date, owner_name, "
                "lead_source) VALUES (%s, NULL, 'prospect', 'new_business', 'smb', %s, "
                "'prospecting', 1000, '2026-01-01', 'Rep', 'inbound')",
                (oid, region),
            )
        for iid, region in ((900001, "APAC"), (900002, "NA")):
            conn.execute(
                "INSERT INTO core.incidents VALUES (%s, %s, now(), now(), 'sev3', 't', 'api')",
                (iid, region),
            )
        for eid, acc in (("e-emea", emea_acc[0]), ("e-apac", apac_acc[0])):
            conn.execute(
                "INSERT INTO core.raw_usage_events VALUES (%s, %s, NULL, 'login', now(), now(), 'b')",
                (eid, acc),
            )
    yield
    with psycopg.connect(pg_urls.admin, autocommit=True) as conn:
        conn.execute("DELETE FROM core.opportunities WHERE opportunity_id >= 900001")
        conn.execute("DELETE FROM core.incidents WHERE incident_id >= 900001")
        conn.execute("DELETE FROM core.raw_usage_events WHERE event_id IN ('e-emea', 'e-apac')")


# ---------------------------------------------------------------------- region scope


def test_regional_role_sees_only_emea_accounts(pg_urls: PgUrls) -> None:
    regions = scalar(pg_urls.regional, "SELECT array_agg(DISTINCT region) FROM analytics.accounts")
    assert regions == ["EMEA"]
    finance_regions = count(
        pg_urls.finance, "SELECT count(DISTINCT coalesce(region, 'x')) FROM analytics.accounts"
    )
    assert finance_regions > 1


def test_child_tables_follow_account_scope(pg_urls: PgUrls) -> None:
    leaked = scalar(
        pg_urls.regional,
        "SELECT count(*) FROM analytics.invoices i "
        "WHERE i.account_id NOT IN (SELECT account_id FROM analytics.accounts)",
    )
    assert leaked == 0
    total_admin = count(pg_urls.admin, "SELECT count(*) FROM core.invoices")
    total_regional = count(pg_urls.regional, "SELECT count(*) FROM analytics.invoices")
    assert 0 < total_regional < total_admin


@pytest.mark.usefixtures("extra_rows")
@pytest.mark.parametrize("view", ACCOUNT_SCOPED)
def test_regional_sees_only_emea_rows_in_account_scoped_views(pg_urls: PgUrls, view: str) -> None:
    admin_emea = count(
        pg_urls.admin,
        f"SELECT count(*) FROM core.{view} t WHERE t.account_id IN "
        "(SELECT account_id FROM core.accounts WHERE region = 'EMEA')",
    )
    assert admin_emea > 0
    assert count(pg_urls.regional, f"SELECT count(*) FROM analytics.{view}") == admin_emea
    foreign = count(
        pg_urls.regional,
        f"SELECT count(*) FROM analytics.{view} v WHERE v.account_id NOT IN "
        "(SELECT account_id FROM analytics.accounts WHERE region = 'EMEA')",
    )
    assert foreign == 0
    assert count(pg_urls.finance, f"SELECT count(*) FROM analytics.{view}") == count(
        pg_urls.admin, f"SELECT count(*) FROM core.{view}"
    )


@pytest.mark.usefixtures("extra_rows")
def test_regional_sees_only_emea_opportunities_including_prospects(pg_urls: PgUrls) -> None:
    regions = scalar(
        pg_urls.regional, "SELECT array_agg(DISTINCT region) FROM analytics.opportunities"
    )
    assert regions == ["EMEA"]
    prospects = id_set(
        pg_urls.regional,
        "SELECT array_agg(opportunity_id) FROM analytics.opportunities WHERE account_id IS NULL",
    )
    admin_emea_prospects = id_set(
        pg_urls.admin,
        "SELECT array_agg(opportunity_id) FROM core.opportunities "
        "WHERE account_id IS NULL AND region = 'EMEA'",
    )
    # The EMEA prospect is visible; the APAC and NULL-region ones are hidden.
    assert 900001 in prospects
    assert not prospects & {900002, 900003}
    assert prospects == admin_emea_prospects
    admin_emea = count(
        pg_urls.admin, "SELECT count(*) FROM core.opportunities WHERE region = 'EMEA'"
    )
    assert count(pg_urls.regional, "SELECT count(*) FROM analytics.opportunities") == admin_emea
    assert count(pg_urls.finance, "SELECT count(*) FROM analytics.opportunities") == count(
        pg_urls.admin, "SELECT count(*) FROM core.opportunities"
    )


@pytest.mark.usefixtures("extra_rows")
def test_regional_sees_only_emea_incidents(pg_urls: PgUrls) -> None:
    assert scalar(
        pg_urls.regional, "SELECT array_agg(DISTINCT region) FROM analytics.incidents"
    ) == ["EMEA"]
    assert count(pg_urls.finance, "SELECT count(*) FROM analytics.incidents") == count(
        pg_urls.admin, "SELECT count(*) FROM core.incidents"
    )


@pytest.mark.usefixtures("extra_rows")
def test_regional_sees_only_emea_raw_usage_events(pg_urls: PgUrls) -> None:
    visible = id_set(pg_urls.regional, "SELECT array_agg(DISTINCT event_id) FROM raw.usage_events")
    assert "e-emea" in visible
    assert "e-apac" not in visible
    outside = count(
        pg_urls.regional,
        "SELECT count(*) FROM raw.usage_events e JOIN analytics.accounts a USING (account_id) "
        "WHERE a.region IS DISTINCT FROM 'EMEA'",
    )
    assert outside == 0
    admin_emea = count(
        pg_urls.admin,
        "SELECT count(*) FROM core.raw_usage_events e JOIN core.accounts a USING (account_id) "
        "WHERE a.region = 'EMEA'",
    )
    assert count(pg_urls.regional, "SELECT count(*) FROM raw.usage_events") == admin_emea
    assert count(pg_urls.finance, "SELECT count(*) FROM raw.usage_events") == count(
        pg_urls.admin, "SELECT count(*) FROM core.raw_usage_events"
    )


def test_reference_data_is_global(pg_urls: PgUrls) -> None:
    for view in ("plans", "plan_prices"):
        assert count(pg_urls.regional, f"SELECT count(*) FROM analytics.{view}") == count(
            pg_urls.admin, f"SELECT count(*) FROM core.{view}"
        )


def test_finance_sees_accounts_without_region(pg_urls: PgUrls) -> None:
    null_region = count(pg_urls.admin, "SELECT count(*) FROM core.accounts WHERE region IS NULL")
    assert null_region > 0
    assert (
        count(pg_urls.finance, "SELECT count(*) FROM analytics.accounts WHERE region IS NULL")
        == null_region
    )
    assert (
        count(pg_urls.regional, "SELECT count(*) FROM analytics.accounts WHERE region IS NULL") == 0
    )
    assert count(pg_urls.finance, "SELECT count(*) FROM analytics.accounts") == count(
        pg_urls.admin, "SELECT count(*) FROM core.accounts"
    )


# --------------------------------------------------------------------------- masking


def test_contact_fields_masked_for_regional_role(pg_urls: PgUrls) -> None:
    masked = scalar(
        pg_urls.regional, "SELECT array_agg(DISTINCT contact_email) FROM analytics.accounts"
    )
    assert masked == ["[masked]"]
    direct = scalar(pg_urls.regional, "SELECT count(*) FROM core.account_contacts")
    assert direct == 0
    visible = count(
        pg_urls.finance, "SELECT count(*) FROM analytics.accounts WHERE contact_email <> '[masked]'"
    )
    assert visible > 0


def test_every_contact_field_is_masked_for_regional(pg_urls: PgUrls) -> None:
    for sql in (
        "SELECT array_agg(DISTINCT contact_name || contact_email || contact_phone) "
        "FROM analytics.accounts",
        "SELECT array_agg(DISTINCT full_name || email) FROM analytics.users",
    ):
        values = scalar(pg_urls.regional, sql)
        assert isinstance(values, list)
        assert all(v == "[masked][masked]" or v == "[masked][masked][masked]" for v in values)


def test_contact_tables_return_no_rows_for_regional(pg_urls: PgUrls) -> None:
    for table in ("core.account_contacts", "core.user_contacts"):
        assert count(pg_urls.regional, f"SELECT count(*) FROM {table}") == 0
        assert count(pg_urls.finance, f"SELECT count(*) FROM {table}") > 0


def test_regional_cannot_read_other_roles_scope_rows(pg_urls: PgUrls) -> None:
    with psycopg.connect(pg_urls.admin, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO security.role_scope VALUES ('someone_else', 'APAC') ON CONFLICT DO NOTHING"
        )
    try:
        names = scalar(pg_urls.regional, "SELECT array_agg(role_name) FROM security.role_scope")
        assert names == ["app_regional_emea"]
        assert (
            scalar(pg_urls.finance, "SELECT array_agg(role_name) FROM security.role_scope") is None
        )  # finance has no scope row and sees no one else's
    finally:
        with psycopg.connect(pg_urls.admin, autocommit=True) as conn:
            conn.execute("DELETE FROM security.role_scope WHERE role_name = 'someone_else'")


# ---------------------------------------------------------------- privileges: no writes


@pytest.mark.parametrize("who", ["finance", "regional"])
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO core.plans (plan_id, plan_code, plan_name, tier_rank) VALUES (99, 'x', 'x', 9)",
        "UPDATE core.accounts SET account_name = 'x'",
        "DELETE FROM core.accounts",
        "TRUNCATE core.accounts",
        "INSERT INTO analytics.plans (plan_id, plan_code, plan_name, tier_rank) VALUES (99, 'x', 'x', 9)",
        "UPDATE analytics.accounts SET account_name = 'x'",
        "DELETE FROM analytics.accounts",
        "TRUNCATE analytics.accounts",
        "UPDATE security.role_scope SET region = 'NA'",
        "DELETE FROM security.role_scope",
        "INSERT INTO security.role_scope VALUES ('x', 'NA')",
        "CREATE TABLE public.t (a int)",
        "CREATE TABLE analytics.t (a int)",
        "CREATE TABLE core.t (a int)",
        "CREATE TABLE raw.t (a int)",
        "CREATE TABLE security.t (a int)",
        "CREATE VIEW public.v AS SELECT 1",
        "CREATE SCHEMA mine",
        "CREATE FUNCTION public.f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        "CREATE TEMP TABLE t (a int)",
        "CREATE TEMP TABLE t AS SELECT 1",
        "DROP TABLE core.accounts",
        "DROP VIEW analytics.accounts",
        "ALTER TABLE core.accounts ADD COLUMN x int",
        "ALTER TABLE core.accounts DISABLE ROW LEVEL SECURITY",
        "DROP POLICY regional_scope ON core.accounts",
        "COMMENT ON TABLE core.accounts IS 'x'",
        "CREATE ROLE evil LOGIN",
        "ALTER ROLE app_finance SUPERUSER",
        "ALTER ROLE CURRENT_USER SET temp_file_limit = -1",
        # large objects: lo_* functions were executable by PUBLIC and write to pg_largeobject
        "SELECT lo_create(0)",
        "SELECT lo_creat(-1)",
        "SELECT lo_from_bytea(0, 'staged data')",
        "SELECT lo_put(1, 0, 'x')",
        "SELECT lo_unlink(1)",
    ],
)
def test_agent_logins_cannot_write_or_create_anything(
    pg_urls: PgUrls, who: str, statement: str
) -> None:
    url = getattr(pg_urls, who)
    # Writable session: the default read-only setting is switched off to expose the grants.
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(GRANT_ERRORS):
            conn.execute(statement.encode())
    # Default session: the read-only default (or the missing privilege) stops it as well.
    with psycopg.connect(url) as conn, pytest.raises(WRITE_ERRORS):
        conn.execute(statement.encode())


@pytest.mark.parametrize("who", ["finance", "regional"])
def test_writes_leave_data_unchanged(pg_urls: PgUrls, who: str) -> None:
    before = count(pg_urls.admin, "SELECT count(*) FROM core.accounts")
    with psycopg.connect(getattr(pg_urls, who), autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(pgerr.InsufficientPrivilege):
            conn.execute("DELETE FROM core.accounts")
    assert count(pg_urls.admin, "SELECT count(*) FROM core.accounts") == before


def test_role_settings_are_provisioned(pg_urls: PgUrls) -> None:
    for who in (pg_urls.finance, pg_urls.regional):
        with psycopg.connect(who) as conn:
            settings = dict(
                conn.execute(
                    "SELECT name, setting FROM pg_settings WHERE name IN "
                    "('default_transaction_read_only', 'statement_timeout', "
                    "'idle_in_transaction_session_timeout', 'temp_file_limit', 'work_mem', "
                    "'search_path', 'lock_timeout')"
                ).fetchall()
            )
        assert settings["default_transaction_read_only"] == "on"
        assert settings["statement_timeout"] == "30000"
        assert settings["idle_in_transaction_session_timeout"] == "60000"
        assert settings["lock_timeout"] == "5000"
        assert settings["temp_file_limit"] == str(256 * 1024)  # kB
        assert settings["work_mem"] == str(32 * 1024)  # kB
        assert settings["search_path"] == "analytics"


# --------------------------------------------------- privileges: identity and RLS escape


@pytest.mark.parametrize(
    ("who", "statement"),
    [
        ("regional", "SET ROLE analyst_finance"),
        ("regional", "SET ROLE app_finance"),
        ("regional", "SET ROLE warehouse_owner"),
        ("regional", "SET ROLE {admin}"),
        ("finance", "SET ROLE app_regional_emea"),
        ("finance", "SET ROLE analyst_regional"),
        ("finance", "SET ROLE warehouse_owner"),
        ("finance", "SET ROLE {admin}"),
        ("regional", "SET SESSION AUTHORIZATION {admin}"),
        ("finance", "SET SESSION AUTHORIZATION app_regional_emea"),
    ],
)
def test_cannot_switch_to_another_identity(pg_urls: PgUrls, who: str, statement: str) -> None:
    statement = statement.format(admin=urlparse(pg_urls.admin).username)
    with psycopg.connect(getattr(pg_urls, who), autocommit=True) as conn:
        with pytest.raises(pgerr.InsufficientPrivilege):
            conn.execute(statement.encode())
        # still the same login afterwards
        row = conn.execute("SELECT current_user").fetchone()
        assert row is not None
        assert row[0] == {"finance": "app_finance", "regional": "app_regional_emea"}[who]


def test_cannot_log_in_as_the_other_role_or_a_group(pg_urls: PgUrls) -> None:
    bad = pg_urls.regional.replace("app_regional_emea", "analyst_finance")
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(bad, connect_timeout=5)
    wrong_pw = pg_urls.regional.replace("regional-test-pw", "finance-test-pw")
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(wrong_pw, connect_timeout=5)


@pytest.mark.usefixtures("extra_rows")
def test_cannot_turn_row_security_off_to_see_more(pg_urls: PgUrls) -> None:
    admin_total = count(pg_urls.admin, "SELECT count(*) FROM core.accounts")
    with psycopg.connect(pg_urls.regional, autocommit=True) as conn:
        conn.execute("SET row_security = off")
        # With row_security off, a query on an RLS table errors out instead of bypassing it.
        with pytest.raises(pgerr.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM core.accounts")
        with pytest.raises(pgerr.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM analytics.accounts")
        conn.execute("SET row_security = on")
        row = conn.execute("SELECT count(*) FROM analytics.accounts").fetchone()
        assert row is not None
        assert 0 < row[0] < admin_total


def test_cannot_bypass_rls_through_role_attributes(pg_urls: PgUrls) -> None:
    for url in (pg_urls.finance, pg_urls.regional):
        with psycopg.connect(url) as conn:
            row = conn.execute(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
                "FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
        assert row == (False, False, False, False, False)


def test_regional_cannot_alter_its_own_scope_via_functions(pg_urls: PgUrls) -> None:
    with psycopg.connect(pg_urls.regional, autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(pgerr.InsufficientPrivilege):
            conn.execute("UPDATE security.role_scope SET region = 'NA'")
        row = conn.execute("SELECT count(*) FROM analytics.accounts WHERE region <> 'EMEA'")
        assert row.fetchone() == (0,)


# ---------------------------------------------------------------- superuser-only functions


@pytest.mark.parametrize("who", ["finance", "regional"])
@pytest.mark.parametrize(
    "statement",
    [
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_read_binary_file('/etc/passwd')",
        "SELECT pg_ls_dir('.')",
        "SELECT pg_stat_file('postgresql.conf')",
        "SELECT lo_import('/etc/passwd')",
        "SELECT lo_export(1, '/tmp/x')",
        "SELECT pg_reload_conf()",
        "SELECT pg_rotate_logfile()",
        "SELECT * FROM pg_authid",
        "SELECT passwd FROM pg_shadow",
        "SELECT set_config('session_replication_role', 'replica', false)",
    ],
)
def test_superuser_only_functions_are_denied(pg_urls: PgUrls, who: str, statement: str) -> None:
    with (
        psycopg.connect(getattr(pg_urls, who), autocommit=True) as conn,
        pytest.raises(pgerr.InsufficientPrivilege),
    ):
        conn.execute(statement.encode())


def test_session_replication_role_cannot_disable_rls_triggers(pg_urls: PgUrls) -> None:
    with (
        psycopg.connect(pg_urls.regional, autocommit=True) as conn,
        pytest.raises(pgerr.InsufficientPrivilege),
    ):
        conn.execute("SET session_replication_role = replica")


def test_cannot_grant_privileges_to_public(pg_urls: PgUrls) -> None:
    for url in (pg_urls.finance, pg_urls.regional):
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("SET default_transaction_read_only = off")
            with contextlib.suppress(pgerr.InsufficientPrivilege):
                conn.execute("GRANT ALL ON core.accounts TO PUBLIC")  # warns, grants nothing
    assert (
        scalar(pg_urls.admin, "SELECT has_table_privilege('public', 'core.accounts', 'INSERT')")
        is False
    )
    assert (
        scalar(
            pg_urls.admin,
            "SELECT has_table_privilege('app_regional_emea', 'core.accounts', 'UPDATE')",
        )
        is False
    )


def test_cannot_cancel_other_users_backends(pg_urls: PgUrls) -> None:
    with psycopg.connect(pg_urls.admin) as admin:
        row = admin.execute("SELECT pg_backend_pid()").fetchone()
        assert row is not None
        pid = row[0]
        for url in (pg_urls.finance, pg_urls.regional):
            with psycopg.connect(url, autocommit=True) as conn:
                for fn in ("pg_cancel_backend", "pg_terminate_backend"):
                    with pytest.raises(pgerr.InsufficientPrivilege):
                        conn.execute(f"SELECT {fn}({pid})".encode())
        assert admin.execute("SELECT 1").fetchone() == (1,)  # the admin session survived
