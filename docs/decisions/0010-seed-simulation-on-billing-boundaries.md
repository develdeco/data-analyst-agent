# 0010 - Seed data: per-account simulation with all changes on billing boundaries

Status: accepted (2026-12-07)

## Context
Gold SQL, the semantic layer metrics and the numeric verifier all lean on the generator
invariants: one active subscription per account at any date, exactly one event per MRR change,
`end_date` exclusive. Data must also be byte-identical across runs and operating systems, and
`tiny` must build in about a second because integration tests seed it every session.

## Decision
- Each account is simulated alone from its own generator (`default_rng([seed, stream, account_id])`),
  so adding a table or changing one stream never reshuffles the others. Ids are assigned after
  simulation by a deterministic sort (date, then account), never in generation order.
- Plan, seat and price changes and churn happen only on an account's billing boundaries (monthly
  accounts: each month on the anchor day, annual accounts: each anniversary). A subscription row
  therefore always lines up with whole invoice periods, no proration exists, and the invariants
  hold by construction. `mrr_usd` is always `seats * list price` at the row's start date.
- The Growth price change reprices monthly subscriptions at the first boundary on or after
  2025-09-01 (so within September) and annual ones at their next renewal. New subscriptions
  after the change start at the new price.
- About a third of the accounts form an opening book that started before the data window
  (2023-07 to 2024-11), with a single `new` event dated at that start. No changes are simulated
  before 2024-12-01; all other fact tables begin at 2024-12-01.
- The America/New_York offset comes from the US DST rules in `_common.py`, not from a tz
  database, so generation does not depend on OS tz data. Tests check against `zoneinfo`.
- `generator.generate` stays the public entry point and delegates to `_assemble.build_dataset`;
  `generator.py` keeps `Dataset`, `TABLE_COLUMNS`, `LOAD_ORDER`, `SCALES`.

## Consequences
- Changes never happen on arbitrary dates: they cluster on anchor days (day 1-28), which is
  realistic for invoicing but means "mid-month upgrade" cases do not exist.
- Float math (lognormal, exp) comes from numpy; a numpy upgrade may change the output and
  requires updating the golden digest test.
