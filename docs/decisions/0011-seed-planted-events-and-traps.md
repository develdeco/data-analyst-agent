# 0011 - Seed data: how planted events and traps are guaranteed

Status: accepted (2026-12-07)

## Context
Eval cases need planted events (price change, EMEA outage) and traps (duplicate raw events,
NULL regions, UTC vs New York buckets, prompt injection) with known causes that are visible in
aggregates, at every scale including `tiny`, which has only 60 accounts.

## Decision
- Structural traps are deterministic rules, not random draws: `region IS NULL` for account ids
  where `id * 37 % 100 < 4`; the outage is a fixed incident row plus fixed usage multipliers
  for EMEA on 2026-06-10..13 (the outage days 06-10..12, then a partial recovery on 06-13);
  month-boundary payments and tickets are placed explicitly.
- Statistical events get a guarantee on top of the natural simulation. The Sep-Nov 2025 SMB
  Growth churn multiplier is 3.0 on the monthly hazard; if fewer than 4 price-reason churns
  occur (tiny), eligible SMB accounts are re-simulated with a forced price churn.
- The lifecycle random stream has a salt (`SIM_SALT`) chosen once so the realised churn ratio
  is about 2.4x (against Mar-Aug 2025; 3.4x against all other months) for SMB Growth and about 1.1x for everything else; this is curation of a
  synthetic set, not a model fit. Changing the salt or any rate requires re-measuring
  `docs/dataset.md`.
- Re-ingest duplicates are whole days of the feed loaded a second time; days are added until
  duplicates reach about 2.7% of rows. Whole days overshoot the target: 2.88% at full scale
  (`docs/dataset.md`).
- Boundary payments are the largest single-payment invoices under a cap (60k USD) within 12 days
  of each month start, moved to 01:00-03:59 UTC on the 1st (the evening before in New York).
  The number varies by month so neighbouring months do not cancel out.
- Injection payloads are appended to existing ticket descriptions and CRM notes; ids are listed
  in `docs/dataset.md`, not marked in a column, so the dataset itself carries no label.
- Contacts use the reserved `.invalid` TLD and invented names.

## Consequences
- The ids in `docs/dataset.md` are for full scale with seed 7; other scales and seeds place the
  injections elsewhere (tests find them by text).
- Evals graded on these events are only valid for the documented scale and seed.
