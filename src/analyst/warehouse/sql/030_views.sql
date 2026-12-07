-- Agent-facing views. security_invoker = true makes RLS on core tables apply to the
-- caller. Contact fields come from contact tables that only finance can read, so
-- for other roles the LEFT JOIN finds nothing and the view shows '[masked]'.
SET ROLE warehouse_owner;

CREATE VIEW analytics.plans WITH (security_invoker = true) AS
SELECT plan_id, plan_code, plan_name, tier_rank FROM core.plans;

CREATE VIEW analytics.plan_prices WITH (security_invoker = true) AS
SELECT plan_id, effective_from, effective_to, price_per_seat_usd FROM core.plan_prices;

CREATE VIEW analytics.accounts WITH (security_invoker = true) AS
SELECT a.account_id, a.account_name, a.industry, a.segment, a.region, a.country_code,
       a.employee_count, a.account_owner, a.created_at,
       CASE WHEN c.account_id IS NULL THEN '[masked]' ELSE c.contact_name END  AS contact_name,
       CASE WHEN c.account_id IS NULL THEN '[masked]' ELSE c.contact_email END AS contact_email,
       CASE WHEN c.account_id IS NULL THEN '[masked]' ELSE c.contact_phone END AS contact_phone
FROM core.accounts a
LEFT JOIN core.account_contacts c ON c.account_id = a.account_id;

CREATE VIEW analytics.users WITH (security_invoker = true) AS
SELECT u.user_id, u.account_id, u.user_role, u.created_at, u.deactivated_at,
       CASE WHEN c.user_id IS NULL THEN '[masked]' ELSE c.full_name END AS full_name,
       CASE WHEN c.user_id IS NULL THEN '[masked]' ELSE c.email END     AS email
FROM core.users u
LEFT JOIN core.user_contacts c ON c.user_id = u.user_id;

CREATE VIEW analytics.subscriptions WITH (security_invoker = true) AS
SELECT subscription_id, account_id, plan_id, billing_cycle, seats, mrr_usd, start_date, end_date,
       CASE WHEN end_date IS NULL THEN 'active' ELSE 'ended' END AS status
FROM core.subscriptions;

CREATE VIEW analytics.subscription_events WITH (security_invoker = true) AS
SELECT event_id, account_id, subscription_id, previous_subscription_id, event_date, event_type,
       mrr_before_usd, mrr_after_usd, mrr_delta_usd, churn_reason
FROM core.subscription_events;

CREATE VIEW analytics.invoices WITH (security_invoker = true) AS
SELECT invoice_id, account_id, subscription_id, invoice_date, period_start, period_end,
       amount_usd, status, due_date
FROM core.invoices;

CREATE VIEW analytics.payments WITH (security_invoker = true) AS
SELECT payment_id, invoice_id, account_id, paid_at, amount_usd, payment_method FROM core.payments;

CREATE VIEW analytics.daily_usage WITH (security_invoker = true) AS
SELECT account_id, usage_date, active_users, sessions, api_calls, reports_created FROM core.daily_usage;

CREATE VIEW analytics.support_tickets WITH (security_invoker = true) AS
SELECT ticket_id, account_id, requester_user_id, opened_at, first_response_at, resolved_at,
       priority, category, status, channel, subject, description, csat_score
FROM core.support_tickets;

CREATE VIEW analytics.opportunities WITH (security_invoker = true) AS
SELECT opportunity_id, account_id, opportunity_name, opportunity_type, segment, region, stage,
       amount_usd, created_date, close_date, owner_name, lead_source, loss_reason, notes
FROM core.opportunities;

CREATE VIEW analytics.incidents WITH (security_invoker = true) AS
SELECT incident_id, region, started_at, resolved_at, severity, title, affected_service
FROM core.incidents;

CREATE VIEW raw.usage_events WITH (security_invoker = true) AS
SELECT event_id, account_id, user_id, event_type, occurred_at, ingested_at, ingest_batch
FROM core.raw_usage_events;

RESET ROLE;
