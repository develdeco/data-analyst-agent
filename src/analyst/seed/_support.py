"""Support tickets: categories, priorities, response and resolution times, CSAT, and the
EMEA outage spike."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np

from analyst.seed._common import (
    CUTOFF_UTC,
    DATA_START,
    OUTAGE_DAYS,
    PRICE_CHANGE_DATE,
    PRICE_WINDOW_END,
    TODAY,
    add_months,
    child_rng,
    ts,
)
from analyst.seed._lifecycle import Account
from analyst.seed._text import FEATURES, INTEGRATIONS, OUTAGE_SUBJECTS, TICKET_TEMPLATES
from analyst.seed._usage import DATES, AccountUsage

CATEGORIES = ["bug", "how_to", "billing", "feature_request", "account_access", "outage"]
CATEGORY_P = [0.27, 0.31, 0.17, 0.10, 0.14, 0.01]
PRIORITY_P = {
    "bug": [0.15, 0.55, 0.25, 0.05],
    "how_to": [0.35, 0.60, 0.05, 0.0],
    "billing": [0.20, 0.60, 0.20, 0.0],
    "feature_request": [0.70, 0.30, 0.0, 0.0],
    "account_access": [0.0, 0.40, 0.45, 0.15],
    "outage": [0.0, 0.0, 0.50, 0.50],
}
PRIORITIES = ["low", "normal", "high", "urgent"]
CHANNELS = ["email", "chat", "phone", "web"]
CHANNEL_P = {
    "smb": [0.25, 0.40, 0.05, 0.30],
    "mid_market": [0.35, 0.30, 0.15, 0.20],
    "enterprise": [0.40, 0.10, 0.35, 0.15],
}
FRT_MEDIAN_MIN = {"urgent": 20, "high": 60, "normal": 240, "low": 600}
FRT_CHANNEL = {"chat": 0.35, "phone": 0.5, "web": 1.0, "email": 1.3}
RES_MEDIAN_H = {"bug": 30, "how_to": 5, "billing": 18, "feature_request": 150, "account_access": 4,
                "outage": 10}  # fmt: skip
RES_PRIORITY = {"urgent": 0.4, "high": 0.7, "normal": 1.0, "low": 1.6}
TICKETS_PER_MONTH = {"smb": 0.22, "mid_market": 0.9, "enterprise": 2.6}
OUTAGE_TICKET_P = 0.45
WEEKDAY_W = np.array([1.0, 1.0, 1.0, 1.0, 1.0, 0.15, 0.10])
CSAT_P = {
    "good": [0.02, 0.03, 0.10, 0.33, 0.52],
    "mixed": [0.05, 0.08, 0.22, 0.35, 0.30],
    "bad": [0.18, 0.20, 0.27, 0.20, 0.15],
}
_UTC_HOURS = {
    "NA": range(13, 23),
    "EMEA": range(8, 17),
    "APAC": range(0, 8),
    "LATAM": range(12, 21),
}


def _hour_p(region: str) -> np.ndarray:
    p = np.full(24, 0.01)
    for h in _UTC_HOURS[region]:
        p[h] = 1.0
    return p / p.sum()


HOUR_P = {r: _hour_p(r) for r in _UTC_HOURS}
OUTAGE_START = ts(OUTAGE_DAYS[0], 6 * 3600)
OUTAGE_SPAN_SECONDS = 60 * 3600


@dataclass(eq=False)
class Ticket:
    account_id: int
    requester_user_id: int | None
    opened_at: dt.datetime
    first_response_at: dt.datetime | None
    resolved_at: dt.datetime | None
    priority: str
    category: str
    status: str
    channel: str
    subject: str
    description: str
    csat: int | None
    region: str | None  # visible (possibly NULL) account region, for scoping injections
    outage_related: bool = False
    ticket_id: int = 0


def _plan_on(account: Account, day: dt.date) -> int | None:
    for sub in account.subs:
        if sub.start <= day and (sub.end is None or sub.end > day):
            return sub.plan_id
    return None


def _requester(rng: np.random.Generator, account: Account, when: dt.datetime) -> int | None:
    users = account.users
    if not users:
        return None
    for _ in range(4):
        u = users[int(rng.integers(0, len(users)))]
        if u.created <= when and (u.deactivated is None or u.deactivated > when):
            return u.user_id
    return None


def make_ticket(
    rng: np.random.Generator,
    account: Account,
    opened_at: dt.datetime,
    *,
    category: str | None = None,
    outage: bool = False,
) -> Ticket:
    day = opened_at.date()
    seg = account.segment
    price_window = PRICE_CHANGE_DATE <= day < PRICE_WINDOW_END and _plan_on(account, day) == 2
    if category is None:
        if price_window and rng.random() < 0.30:
            category = "billing"
        else:
            category = CATEGORIES[int(rng.choice(6, p=CATEGORY_P))]
    priority = PRIORITIES[int(rng.choice(4, p=PRIORITY_P[category]))]
    channel = CHANNELS[int(rng.choice(4, p=CHANNEL_P[seg]))]
    if outage:
        subject, description = OUTAGE_SUBJECTS[int(rng.integers(0, len(OUTAGE_SUBJECTS)))]
    elif price_window and category == "billing" and rng.random() < 0.7:
        subject = "Price increase on renewal"
        description = (
            "We noticed the per seat price went up. Can you explain the change and any options?"
        )
    else:
        options = TICKET_TEMPLATES[category]
        subject, description = options[int(rng.integers(0, len(options)))]
    fmt = {
        "f": FEATURES[int(rng.integers(0, len(FEATURES)))],
        "i": INTEGRATIONS[int(rng.integers(0, len(INTEGRATIONS)))],
        "n": int(rng.integers(2, 400)),
    }
    subject, description = subject.format(**fmt), description.format(**fmt)

    frt_min = (
        FRT_MEDIAN_MIN[priority] * FRT_CHANNEL[channel] * (0.7 if seg == "enterprise" else 1.0)
    )
    frt_min *= float(rng.lognormal(0, 0.6)) * (3.0 if outage else 1.0)
    frt = dt.timedelta(minutes=max(1.0, frt_min))
    res_h = RES_MEDIAN_H[category] * RES_PRIORITY[priority] * float(rng.lognormal(0, 0.8))
    first = opened_at + frt
    resolved: dt.datetime | None = first + dt.timedelta(hours=res_h)
    csat: int | None = None
    if first > CUTOFF_UTC:
        first_out, resolved, status = None, None, "open"
    elif resolved is not None and resolved > CUTOFF_UTC:
        first_out, resolved = first, None
        status = "pending" if rng.random() < 0.5 else "open"
    else:
        first_out = first
        assert resolved is not None
        old = (CUTOFF_UTC - resolved) > dt.timedelta(days=14)
        status = "closed" if old and rng.random() < 0.93 else "resolved"
        if rng.random() < (0.25 if outage else 0.38):
            if outage or frt_min > 24 * 60:
                profile = "bad"
            elif frt_min > 240 or res_h > 72:
                profile = "mixed"
            else:
                profile = "good"
            csat = 1 + int(rng.choice(5, p=CSAT_P[profile]))
    return Ticket(
        account.account_id, _requester(rng, account, opened_at), opened_at, first_out, resolved,
        priority, category, status, channel, subject, description, csat, account.region, outage,
    )  # fmt: skip


def account_tickets(account: Account, usage: AccountUsage, seed: int) -> list[Ticket]:
    rng = child_rng(seed, 10, account.account_id)
    out: list[Ticket] = []
    if len(usage.idx) == 0:
        return out
    weights = WEEKDAY_W[(np.array([DATES[i].weekday() for i in usage.idx]))]
    expected = TICKETS_PER_MONTH[account.segment] * account.ticket_mult * len(usage.idx) / 30.4
    n = int(rng.poisson(expected))
    if n:
        picks = rng.choice(len(usage.idx), size=n, p=weights / weights.sum())
        for p in picks.tolist():
            secs = int(rng.choice(24, p=HOUR_P[account.true_region])) * 3600 + int(
                rng.integers(0, 3600)
            )
            out.append(make_ticket(rng, account, ts(DATES[int(usage.idx[p])], secs)))
    if account.true_region == "EMEA":
        in_outage = {int(i) for i in usage.idx.tolist()}
        first = (OUTAGE_DAYS[0] - DATA_START).days
        if first in in_outage and rng.random() < OUTAGE_TICKET_P:
            offset = int(OUTAGE_SPAN_SECONDS * float(rng.beta(1.2, 2.0)))
            out.append(make_ticket(rng, account, OUTAGE_START + dt.timedelta(seconds=offset),
                                   category="outage", outage=True))  # fmt: skip
    return out


def boundary_tickets(accounts: list[Account], n_per_boundary: int, seed: int) -> list[Ticket]:
    """Tickets opened 01:00-03:59 UTC on the 1st of a month: the evening before in New York."""
    rng = child_rng(seed, 11)
    out: list[Ticket] = []
    boundary = dt.date(2025, 1, 1)
    k = 0
    while boundary <= TODAY:
        k += 1
        n_here = n_per_boundary // 2 + ((k * 7) % 5) * max(
            1, n_per_boundary // 4
        )  # vary so neighbouring months do not cancel out
        eve = boundary - dt.timedelta(days=1)
        active = [a for a in accounts if _plan_on(a, eve) is not None and eve >= DATA_START]
        if active:
            picks = rng.choice(len(active), size=min(n_here, len(active)), replace=False)
            for p in picks.tolist():
                opened = ts(boundary, 3600 + int(rng.integers(0, 3 * 3600)))
                cat = ["billing", "account_access", "how_to"][int(rng.integers(0, 3))]
                out.append(make_ticket(rng, active[p], opened, category=cat))
        boundary = add_months(boundary, 1)
    return out
