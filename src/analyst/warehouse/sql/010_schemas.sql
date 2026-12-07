-- Schemas. Run by provision.py as a superuser; group roles already exist.
--   core      physical tables (owned by warehouse_owner, row-level security on)
--   analytics agent-facing views (security_invoker, so RLS applies to the caller)
--   raw       agent-facing view over one raw ingest table (contains duplicates)
--   security  role -> region scope mapping read by RLS policies
DROP SCHEMA IF EXISTS analytics CASCADE;
DROP SCHEMA IF EXISTS raw CASCADE;
DROP SCHEMA IF EXISTS core CASCADE;
DROP SCHEMA IF EXISTS security CASCADE;

CREATE SCHEMA core AUTHORIZATION warehouse_owner;
CREATE SCHEMA analytics AUTHORIZATION warehouse_owner;
CREATE SCHEMA raw AUTHORIZATION warehouse_owner;
CREATE SCHEMA security AUTHORIZATION warehouse_owner;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
