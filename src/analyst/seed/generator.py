"""Deterministic synthetic data for the Lumenkin warehouse.

Skeleton version: internally consistent but without planted events. The seed workstream
replaces the body of `generate` (keeping its signature and the `Dataset` shape).

Invariants every generator must keep (gold SQL and metric definitions rely on them):
- An account has at most one active subscription at any date; subscriptions of one
  account never overlap; `end_date` is exclusive.
- Every change of an account's MRR has exactly one subscription_events row whose
  mrr_before/mrr_after match the subscriptions on either side; churn ends the account's
  last subscription (subscription_id NULL, mrr_after 0).
- All timestamps are UTC; DATE columns are America/New_York business dates.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

import numpy as np

DATA_START = dt.date(2024, 12, 1)
DATA_END = dt.date(2026, 11, 30)  # inclusive

TABLE_COLUMNS: dict[str, list[str]] = {
    "plans": ["plan_id", "plan_code", "plan_name", "tier_rank"],
    "plan_prices": ["plan_id", "effective_from", "effective_to", "price_per_seat_usd"],
    "accounts": [
        "account_id", "account_name", "industry", "segment", "region", "country_code",
        "employee_count", "account_owner", "created_at",
    ],
    "account_contacts": ["account_id", "contact_name", "contact_email", "contact_phone"],
    "users": ["user_id", "account_id", "user_role", "created_at", "deactivated_at"],
    "user_contacts": ["user_id", "full_name", "email"],
    "subscriptions": [
        "subscription_id", "account_id", "plan_id", "billing_cycle", "seats", "mrr_usd",
        "start_date", "end_date",
    ],
    "subscription_events": [
        "event_id", "account_id", "subscription_id", "previous_subscription_id", "event_date",
        "event_type", "mrr_before_usd", "mrr_after_usd", "churn_reason",
    ],
    "invoices": [
        "invoice_id", "account_id", "subscription_id", "invoice_date", "period_start",
        "period_end", "amount_usd", "status", "due_date",
    ],
    "payments": ["payment_id", "invoice_id", "account_id", "paid_at", "amount_usd", "payment_method"],
    "daily_usage": ["account_id", "usage_date", "active_users", "sessions", "api_calls", "reports_created"],
    "raw_usage_events": [
        "event_id", "account_id", "user_id", "event_type", "occurred_at", "ingested_at", "ingest_batch",
    ],
    "support_tickets": [
        "ticket_id", "account_id", "requester_user_id", "opened_at", "first_response_at",
        "resolved_at", "priority", "category", "status", "channel", "subject", "description",
        "csat_score",
    ],
    "opportunities": [
        "opportunity_id", "account_id", "opportunity_name", "opportunity_type", "segment", "region",
        "stage", "amount_usd", "created_date", "close_date", "owner_name", "lead_source",
        "loss_reason", "notes",
    ],
    "incidents": [
        "incident_id", "region", "started_at", "resolved_at", "severity", "title", "affected_service",
    ],
}  # fmt: skip

# Load order respects foreign keys.
LOAD_ORDER = list(TABLE_COLUMNS)

SCALES = {"tiny": 60, "small": 300, "full": 1500}


@dataclass
class Dataset:
    tables: dict[str, list[tuple[Any, ...]]] = field(default_factory=dict)

    def add(self, table: str, row: tuple[Any, ...]) -> None:
        assert len(row) == len(TABLE_COLUMNS[table]), table
        self.tables.setdefault(table, []).append(row)


PLANS = [(1, "starter", "Starter", 1), (2, "growth", "Growth", 2), (3, "business", "Business", 3),
         (4, "enterprise", "Enterprise", 4)]  # fmt: skip
PRICE = {1: 15.0, 2: 30.0, 3: 55.0, 4: 90.0}
REGIONS = ["NA", "EMEA", "APAC", "LATAM"]
COUNTRIES = {"NA": ["US", "CA"], "EMEA": ["GB", "DE", "FR", "NL"], "APAC": ["AU", "JP", "SG"],
             "LATAM": ["BR", "MX", "CL"]}  # fmt: skip
INDUSTRIES = [
    "software",
    "healthcare",
    "manufacturing",
    "retail",
    "financial_services",
    "education",
]
SEGMENTS = ["smb", "mid_market", "enterprise"]
WORDS_A = ["Amber", "Basalt", "Cedar", "Delta", "Ember", "Fjord", "Garnet", "Harbor", "Indigo",
           "Juniper", "Kelp", "Lumen", "Maple", "Nimbus", "Onyx", "Prairie", "Quartz", "Raven",
           "Sable", "Tundra", "Umber", "Vale", "Willow", "Yarrow", "Zephyr"]  # fmt: skip
WORDS_B = ["Logistics", "Health", "Foods", "Systems", "Works", "Labs", "Retail", "Partners",
           "Dynamics", "Studios", "Freight", "Clinics", "Textiles", "Analytics", "Supply"]  # fmt: skip


def _ts(day: dt.date, seconds: int) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(), tzinfo=dt.UTC) + dt.timedelta(seconds=seconds)


def generate(scale: str = "tiny", seed: int = 7) -> Dataset:
    rng = np.random.default_rng(seed)
    n_accounts = SCALES[scale]
    ds = Dataset()
    for p in PLANS:
        ds.add("plans", p)
    for pid, price in PRICE.items():
        ds.add("plan_prices", (pid, dt.date(2023, 1, 1), None, price))

    days = (DATA_END - DATA_START).days + 1
    sub_id = event_id = invoice_id = payment_id = user_id = ticket_id = 0
    for account_id in range(1, n_accounts + 1):
        segment = SEGMENTS[int(rng.choice(3, p=[0.6, 0.3, 0.1]))]
        region = (
            None if rng.random() < 0.04 else REGIONS[int(rng.choice(4, p=[0.45, 0.3, 0.15, 0.1]))]
        )
        country = str(rng.choice(COUNTRIES[region])) if region else None
        name = f"{WORDS_A[account_id % len(WORDS_A)]} {WORDS_B[account_id % len(WORDS_B)]} {account_id}"
        start = DATA_START + dt.timedelta(days=int(rng.integers(0, days - 60)))
        ds.add(
            "accounts",
            (account_id, name, str(rng.choice(INDUSTRIES)), segment, region, country,
             int(rng.integers(10, 5000)), f"Owner {account_id % 7 + 1}", _ts(start, 36000)),
        )  # fmt: skip
        ds.add(
            "account_contacts",
            (account_id, f"Contact {account_id}", f"contact{account_id}@example.invalid",
             f"+1-555-01{account_id % 100:02d}"),
        )  # fmt: skip
        plan_id = {"smb": 1, "mid_market": 2, "enterprise": 4}[segment]
        seats = int(
            rng.integers(3, 20) * (1 if segment == "smb" else 5 if segment == "mid_market" else 20)
        )
        mrr = round(seats * PRICE[plan_id], 2)
        churn_day = (
            start + dt.timedelta(days=int(rng.integers(60, 500))) if rng.random() < 0.15 else None
        )
        if churn_day and churn_day > DATA_END:
            churn_day = None
        sub_id += 1
        ds.add(
            "subscriptions", (sub_id, account_id, plan_id, "monthly", seats, mrr, start, churn_day)
        )
        event_id += 1
        ds.add(
            "subscription_events",
            (event_id, account_id, sub_id, None, start, "new", 0.0, mrr, None),
        )
        if churn_day:
            event_id += 1
            ds.add(
                "subscription_events",
                (event_id, account_id, None, sub_id, churn_day, "churn", mrr, 0.0,
                 str(rng.choice(["price", "budget", "product_fit", "competitor"]))),
            )  # fmt: skip
        # monthly invoices + payments
        period = start
        while period <= DATA_END and (churn_day is None or period < churn_day):
            nxt = (period.replace(day=1) + dt.timedelta(days=32)).replace(day=min(period.day, 28))
            invoice_id += 1
            status = "paid" if rng.random() < 0.95 else "open"
            ds.add(
                "invoices",
                (invoice_id, account_id, sub_id, period, period, nxt, mrr, status,
                 period + dt.timedelta(days=30)),
            )  # fmt: skip
            if status == "paid":
                payment_id += 1
                ds.add(
                    "payments",
                    (payment_id, invoice_id, account_id,
                     _ts(period + dt.timedelta(days=int(rng.integers(1, 20))), int(rng.integers(0, 86400))),
                     mrr, str(rng.choice(["card", "ach", "wire"]))),
                )  # fmt: skip
            period = nxt
        # users
        first_user = user_id + 1
        for _ in range(max(1, min(seats, 8))):
            user_id += 1
            ds.add("users", (user_id, account_id, "member", _ts(start, 40000), None))
            ds.add("user_contacts", (user_id, f"User {user_id}", f"user{user_id}@example.invalid"))
        # weekly usage sample (skeleton keeps it light)
        day = start
        end = churn_day or (DATA_END + dt.timedelta(days=1))
        while day < end:
            active = int(rng.integers(0, max(2, min(seats, 8))))
            ds.add("daily_usage", (account_id, day, active, active * 3, active * 40, active // 2))
            day += dt.timedelta(days=7)
        # one ticket per account
        ticket_id += 1
        opened = _ts(start + dt.timedelta(days=20), 50000)
        ds.add(
            "support_tickets",
            (ticket_id, account_id, first_user, opened, opened + dt.timedelta(minutes=90),
             opened + dt.timedelta(days=1), "normal", "how_to", "closed", "email",
             "How do I export a report?", "Customer asked how to export a report to CSV.", 5),
        )  # fmt: skip
        ds.add(
            "opportunities",
            (account_id, account_id, f"{name} - new business", "new_business", segment, region,
             "closed_won", round(mrr * 12, 2), start - dt.timedelta(days=30), start,
             f"Rep {account_id % 5 + 1}", "inbound", None, None),
        )  # fmt: skip
    ds.add(
        "incidents",
        (1, "EMEA", _ts(dt.date(2026, 6, 10), 30000), _ts(dt.date(2026, 6, 10), 60000), "sev2",
         "Elevated API errors", "api"),
    )  # fmt: skip
    ds.tables.setdefault("raw_usage_events", [])
    return ds
