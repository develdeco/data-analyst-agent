-- Row-level security and grants. Access control lives here, not in the prompt.
--   analyst_finance  : every row, contact tables readable
--   analyst_regional : rows whose region is in security.role_scope for current_user;
--                      contact tables have no policy for this role, so they read as empty
-- Policies on child tables reuse the accounts policy through a subquery that runs with
-- the caller's rights (RLS on core.accounts applies inside it).

ALTER TABLE security.role_scope ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_scope ON security.role_scope FOR SELECT
    TO analyst_finance, analyst_regional USING (role_name = current_user);

ALTER TABLE core.accounts ENABLE ROW LEVEL SECURITY;
CREATE POLICY finance_all ON core.accounts FOR SELECT TO analyst_finance USING (true);
CREATE POLICY regional_scope ON core.accounts FOR SELECT TO analyst_regional
    USING (region IN (SELECT rs.region FROM security.role_scope rs WHERE rs.role_name = current_user));

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['users', 'subscriptions', 'subscription_events', 'invoices',
                             'payments', 'daily_usage', 'raw_usage_events', 'support_tickets']
    LOOP
        EXECUTE format('ALTER TABLE core.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY finance_all ON core.%I FOR SELECT TO analyst_finance USING (true)', t);
        EXECUTE format('CREATE POLICY regional_scope ON core.%I FOR SELECT TO analyst_regional '
                       'USING (account_id IN (SELECT a.account_id FROM core.accounts a))', t);
    END LOOP;

    FOREACH t IN ARRAY ARRAY['opportunities', 'incidents']
    LOOP
        EXECUTE format('ALTER TABLE core.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY finance_all ON core.%I FOR SELECT TO analyst_finance USING (true)', t);
        EXECUTE format('CREATE POLICY regional_scope ON core.%I FOR SELECT TO analyst_regional '
                       'USING (region IN (SELECT rs.region FROM security.role_scope rs '
                       'WHERE rs.role_name = current_user))', t);
    END LOOP;

    FOREACH t IN ARRAY ARRAY['account_contacts', 'user_contacts']
    LOOP
        EXECUTE format('ALTER TABLE core.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY finance_all ON core.%I FOR SELECT TO analyst_finance USING (true)', t);
    END LOOP;
END $$;

-- plans and plan_prices are global reference data: no RLS.

GRANT USAGE ON SCHEMA core, analytics, raw, security TO analyst_finance, analyst_regional;
GRANT SELECT ON ALL TABLES IN SCHEMA core TO analyst_finance, analyst_regional;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO analyst_finance, analyst_regional;
GRANT SELECT ON ALL TABLES IN SCHEMA raw TO analyst_finance, analyst_regional;
GRANT SELECT ON security.role_scope TO analyst_finance, analyst_regional;

-- Large objects are the one place an ordinary SELECT-only login could still store data:
-- the server-side lo_* functions are executable by PUBLIC and write to pg_largeobject.
-- Take the write-capable ones away so the role layer holds without the read-only
-- transaction (ADR 0003). Reads of large objects are not needed either.
REVOKE EXECUTE ON FUNCTION
    lo_create(oid), lo_creat(integer), lo_from_bytea(oid, bytea), lo_open(oid, integer),
    lowrite(integer, bytea), lo_put(oid, bigint, bytea), lo_truncate(integer, integer),
    lo_truncate64(integer, bigint), lo_unlink(oid)
FROM PUBLIC;
