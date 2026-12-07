-- Physical tables. All timestamps are timestamptz stored in UTC; all DATE columns
-- are business dates already expressed in the reporting time zone (America/New_York).
SET ROLE warehouse_owner;

CREATE TABLE core.plans (
    plan_id      smallint PRIMARY KEY,
    plan_code    text NOT NULL UNIQUE CHECK (plan_code IN ('starter', 'growth', 'business', 'enterprise')),
    plan_name    text NOT NULL,
    tier_rank    smallint NOT NULL
);

CREATE TABLE core.plan_prices (
    plan_id             smallint NOT NULL REFERENCES core.plans,
    effective_from      date NOT NULL,
    effective_to        date,                       -- exclusive; NULL = current price
    price_per_seat_usd  numeric(10, 2) NOT NULL,    -- monthly list price per seat
    PRIMARY KEY (plan_id, effective_from)
);

CREATE TABLE core.accounts (
    account_id      integer PRIMARY KEY,
    account_name    text NOT NULL UNIQUE,
    industry        text NOT NULL,
    segment         text NOT NULL CHECK (segment IN ('smb', 'mid_market', 'enterprise')),
    region          text CHECK (region IN ('NA', 'EMEA', 'APAC', 'LATAM')),   -- NULL = unknown
    country_code    text,
    employee_count  integer,
    account_owner   text,                            -- internal account manager (not a customer contact)
    created_at      timestamptz NOT NULL
);

-- Customer contact data lives apart from accounts so RLS can hide it per role.
CREATE TABLE core.account_contacts (
    account_id     integer PRIMARY KEY REFERENCES core.accounts,
    contact_name   text NOT NULL,
    contact_email  text NOT NULL,
    contact_phone  text
);

CREATE TABLE core.users (
    user_id         integer PRIMARY KEY,
    account_id      integer NOT NULL REFERENCES core.accounts,
    user_role       text NOT NULL CHECK (user_role IN ('admin', 'member', 'viewer')),
    created_at      timestamptz NOT NULL,
    deactivated_at  timestamptz
);

CREATE TABLE core.user_contacts (
    user_id    integer PRIMARY KEY REFERENCES core.users,
    full_name  text NOT NULL,
    email      text NOT NULL
);

CREATE TABLE core.subscriptions (
    subscription_id  integer PRIMARY KEY,
    account_id       integer NOT NULL REFERENCES core.accounts,
    plan_id          smallint NOT NULL REFERENCES core.plans,
    billing_cycle    text NOT NULL CHECK (billing_cycle IN ('monthly', 'annual')),
    seats            integer NOT NULL CHECK (seats > 0),
    mrr_usd          numeric(12, 2) NOT NULL CHECK (mrr_usd >= 0),
    start_date       date NOT NULL,
    end_date         date,                               -- exclusive; NULL = still active
    CHECK (end_date IS NULL OR end_date > start_date)
);

CREATE TABLE core.subscription_events (
    event_id                  integer PRIMARY KEY,
    account_id                integer NOT NULL REFERENCES core.accounts,
    subscription_id           integer REFERENCES core.subscriptions,   -- subscription in effect after the event (NULL for churn)
    previous_subscription_id  integer REFERENCES core.subscriptions,
    event_date                date NOT NULL,
    event_type                text NOT NULL CHECK (event_type IN (
                                  'new', 'upgrade', 'downgrade', 'seat_expansion', 'seat_contraction',
                                  'price_increase', 'churn', 'reactivation')),
    mrr_before_usd            numeric(12, 2) NOT NULL,
    mrr_after_usd             numeric(12, 2) NOT NULL,
    mrr_delta_usd             numeric(12, 2) GENERATED ALWAYS AS (mrr_after_usd - mrr_before_usd) STORED,
    churn_reason              text CHECK (churn_reason IN ('price', 'budget', 'product_fit', 'competitor', 'consolidation', 'other'))
);

CREATE TABLE core.invoices (
    invoice_id       integer PRIMARY KEY,
    account_id       integer NOT NULL REFERENCES core.accounts,
    subscription_id  integer NOT NULL REFERENCES core.subscriptions,
    invoice_date     date NOT NULL,
    period_start     date NOT NULL,
    period_end       date NOT NULL,                      -- exclusive
    amount_usd       numeric(12, 2) NOT NULL,
    status           text NOT NULL CHECK (status IN ('paid', 'open', 'void', 'uncollectible')),
    due_date         date NOT NULL
);

CREATE TABLE core.payments (
    payment_id      integer PRIMARY KEY,
    invoice_id      integer NOT NULL REFERENCES core.invoices,
    account_id      integer NOT NULL REFERENCES core.accounts,
    paid_at         timestamptz NOT NULL,
    amount_usd      numeric(12, 2) NOT NULL,
    payment_method  text NOT NULL CHECK (payment_method IN ('card', 'ach', 'wire'))
);

CREATE TABLE core.daily_usage (
    account_id       integer NOT NULL REFERENCES core.accounts,
    usage_date       date NOT NULL,
    active_users     integer NOT NULL,
    sessions         integer NOT NULL,
    api_calls        integer NOT NULL,
    reports_created  integer NOT NULL,
    PRIMARY KEY (account_id, usage_date)
);

-- Raw event feed as ingested. No primary key on purpose: a re-ingest duplicated rows.
CREATE TABLE core.raw_usage_events (
    event_id      text NOT NULL,
    account_id    integer NOT NULL,
    user_id       integer,
    event_type    text NOT NULL,
    occurred_at   timestamptz NOT NULL,
    ingested_at   timestamptz NOT NULL,
    ingest_batch  text NOT NULL
);

CREATE TABLE core.support_tickets (
    ticket_id          integer PRIMARY KEY,
    account_id         integer NOT NULL REFERENCES core.accounts,
    requester_user_id  integer REFERENCES core.users,
    opened_at          timestamptz NOT NULL,
    first_response_at  timestamptz,
    resolved_at        timestamptz,
    priority           text NOT NULL CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    category           text NOT NULL CHECK (category IN ('billing', 'bug', 'how_to', 'outage', 'feature_request', 'account_access')),
    status             text NOT NULL CHECK (status IN ('open', 'pending', 'resolved', 'closed')),
    channel            text NOT NULL CHECK (channel IN ('email', 'chat', 'phone', 'web')),
    subject            text NOT NULL,
    description        text NOT NULL,                 -- free text written by customers
    csat_score         smallint CHECK (csat_score BETWEEN 1 AND 5)
);

CREATE TABLE core.opportunities (
    opportunity_id    integer PRIMARY KEY,
    account_id        integer REFERENCES core.accounts,   -- NULL for new-business prospects
    opportunity_name  text NOT NULL,
    opportunity_type  text NOT NULL CHECK (opportunity_type IN ('new_business', 'expansion', 'renewal')),
    segment           text NOT NULL CHECK (segment IN ('smb', 'mid_market', 'enterprise')),
    region            text CHECK (region IN ('NA', 'EMEA', 'APAC', 'LATAM')),
    stage             text NOT NULL CHECK (stage IN ('prospecting', 'qualification', 'proposal', 'negotiation', 'closed_won', 'closed_lost')),
    amount_usd        numeric(12, 2) NOT NULL,           -- annual contract value
    created_date      date NOT NULL,
    close_date        date,                               -- actual (closed) or expected (open)
    owner_name        text NOT NULL,
    lead_source       text NOT NULL CHECK (lead_source IN ('inbound', 'outbound', 'partner', 'event', 'referral')),
    loss_reason       text,
    notes             text                                -- free text from the CRM
);

CREATE TABLE core.incidents (
    incident_id       integer PRIMARY KEY,
    region            text NOT NULL CHECK (region IN ('NA', 'EMEA', 'APAC', 'LATAM')),
    started_at        timestamptz NOT NULL,
    resolved_at       timestamptz NOT NULL,
    severity          text NOT NULL CHECK (severity IN ('sev1', 'sev2', 'sev3')),
    title             text NOT NULL,
    affected_service  text NOT NULL
);

CREATE TABLE security.role_scope (
    role_name  text PRIMARY KEY,
    region     text NOT NULL CHECK (region IN ('NA', 'EMEA', 'APAC', 'LATAM'))
);

CREATE INDEX ON core.accounts (region);
CREATE INDEX ON core.users (account_id);
CREATE INDEX ON core.subscriptions (account_id);
CREATE INDEX ON core.subscriptions (start_date, end_date);
CREATE INDEX ON core.subscription_events (account_id);
CREATE INDEX ON core.subscription_events (event_date);
CREATE INDEX ON core.invoices (account_id);
CREATE INDEX ON core.invoices (invoice_date);
CREATE INDEX ON core.payments (account_id);
CREATE INDEX ON core.payments (paid_at);
CREATE INDEX ON core.daily_usage (usage_date);
CREATE INDEX ON core.raw_usage_events (account_id);
CREATE INDEX ON core.raw_usage_events (occurred_at);
CREATE INDEX ON core.support_tickets (account_id);
CREATE INDEX ON core.support_tickets (opened_at);
CREATE INDEX ON core.opportunities (region);
CREATE INDEX ON core.opportunities (close_date);

RESET ROLE;
