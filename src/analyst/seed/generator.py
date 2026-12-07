"""Deterministic synthetic data for the Lumenkin warehouse.

The company, its tables, the planted events and the traps are described in
docs/dataset.md. Generation is split over the `_*.py` modules next to this file; this module
keeps the public surface (`generate`, `Dataset`, `TABLE_COLUMNS`, `LOAD_ORDER`, `SCALES`).

Invariants every generator must keep (gold SQL and metric definitions rely on them):
- An account has at most one active subscription at any date; subscriptions of one
  account never overlap; `end_date` is exclusive.
- Every change of an account's MRR has exactly one subscription_events row whose
  mrr_before/mrr_after match the subscriptions on either side; churn ends the account's
  last subscription (subscription_id NULL, mrr_after 0).
- All timestamps are UTC; DATE columns are America/New_York business dates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from analyst.seed._common import DATA_END, DATA_START

__all__ = ["DATA_END", "DATA_START", "LOAD_ORDER", "SCALES", "TABLE_COLUMNS", "Dataset", "generate"]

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


def generate(scale: str = "tiny", seed: int = 7) -> Dataset:
    from analyst.seed._assemble import build_dataset

    return build_dataset(SCALES[scale], seed)
