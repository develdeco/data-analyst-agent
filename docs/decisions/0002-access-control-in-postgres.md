# 0002 - Access control in Postgres: one login per demo role, RLS, masked contact data

Status: accepted (2026-12-07)

## Context
Two demo roles: finance sees everything; a regional manager sees one region with contact
fields masked. Enforcing this in the prompt or in API filters fails open the first time
the model writes an unexpected query.

## Decision
- Physical tables live in `core` with row-level security. Group roles `analyst_finance`
  and `analyst_regional` get SELECT only. Each demo role logs in as its own user
  (`app_finance`, `app_regional_emea`), member of one group; the app keeps one connection
  pool per role. Regional scope comes from `security.role_scope` keyed by `current_user`.
- Child tables (subscriptions, invoices, usage, tickets...) scope through a policy
  subquery on `core.accounts`, so RLS on accounts applies transitively.
- Contact fields live in separate tables (`account_contacts`, `user_contacts`) that only
  finance has a policy on. Agent-facing views in `analytics` are `security_invoker` and
  LEFT JOIN the contact tables, so other roles see `[masked]`.
- Logins default to read-only transactions, a statement timeout and
  `search_path = analytics`.

## Consequences
- A wrong query can return the wrong numbers but never another region's rows or real
  contact values; tests check the policies directly.
- `security_invoker` views need SELECT on `core` for agent roles; RLS still applies there,
  and the SQL validator additionally allows only the `analytics` and `raw` schemas.
- Adding a role means a login, a group membership and a `role_scope` row, no code.
