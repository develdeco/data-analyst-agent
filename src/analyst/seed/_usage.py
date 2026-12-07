"""Daily product usage and the raw event feed (with its re-ingest duplicates)."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

import numpy as np

from analyst.seed._common import (
    CUTOFF_UTC,
    DATA_END,
    DATA_START,
    OUTAGE_DAYS,
    OUTAGE_REGION,
    RAW_WINDOW_START,
    child_rng,
    local_to_utc,
    ny_date,
    ts,
)
from analyst.seed._lifecycle import Account

N_DAYS = (DATA_END - DATA_START).days + 1
DATES = [DATA_START + dt.timedelta(days=i) for i in range(N_DAYS)]
LOCAL_MIDNIGHT = [local_to_utc(d, 0) for d in DATES]

_WEEKDAY = (1.0, 1.0, 1.0, 1.0, 0.93, 0.16, 0.12)
_MONTH = {1: 0.98, 2: 1.0, 3: 1.02, 4: 1.02, 5: 1.0, 6: 0.95, 7: 0.85, 8: 0.80, 9: 1.0, 10: 1.03,
          11: 1.0, 12: 0.9}  # fmt: skip
_OUTAGE_FACTOR = {OUTAGE_DAYS[0]: 0.22, OUTAGE_DAYS[1]: 0.12, OUTAGE_DAYS[2]: 0.40,
                  OUTAGE_DAYS[2] + dt.timedelta(days=1): 0.90}  # fmt: skip


def _thanksgiving(year: int) -> dt.date:
    first = dt.date(year, 11, 1)
    return first + dt.timedelta(days=(3 - first.weekday()) % 7 + 21)


def _calendar() -> np.ndarray:
    out = np.empty(N_DAYS)
    for i, d in enumerate(DATES):
        f = _WEEKDAY[d.weekday()] * _MONTH[d.month]
        if (d.month == 12 and d.day >= 24) or (d.month == 1 and d.day == 1):
            f *= 0.55  # holiday lull
        tg = _thanksgiving(d.year)
        if tg <= d <= tg + dt.timedelta(days=1):
            f *= 0.55
        out[i] = f * (1.0 + 0.12 * i / 365)  # organic product-usage growth
    return out


CALENDAR = _calendar()
OUTAGE_MULT = np.ones(N_DAYS)
for _d, _f in _OUTAGE_FACTOR.items():
    OUTAGE_MULT[(_d - DATA_START).days] = _f

RAW_START_IDX = (RAW_WINDOW_START - DATA_START).days
EVENT_TYPES = ["login", "dashboard_view", "report_created", "export", "api_call"]
EVENT_P = [0.22, 0.38, 0.12, 0.08, 0.20]
EVENT_RATE = 0.12  # raw events per active user per day (the feed is a sample, see docs)

# New York local hour-of-day weights by customer region (customers work 09-17 local time).
_HOURS = {
    "NA": range(8, 18),
    "EMEA": range(3, 12),
    "APAC": [19, 20, 21, 22, 23, 0, 1, 2],
    "LATAM": range(9, 19),
}


def _hour_p(region: str) -> np.ndarray:
    p = np.full(24, 0.02)
    for h in _HOURS[region]:
        p[h] = 1.0
    return p / p.sum()


HOUR_P = {r: _hour_p(r) for r in _HOURS}


@dataclass
class AccountUsage:
    idx: np.ndarray  # day indexes (into DATES) on which the account had a subscription
    active: np.ndarray  # active_users on those days


def account_usage(account: Account, seed: int) -> tuple[AccountUsage, list[tuple]]:
    rng = child_rng(seed, 5, account.account_id)
    idx_parts, cap_parts, ramp_parts = [], [], []
    for sub in account.subs:
        i0 = max((sub.start - DATA_START).days, 0)
        i1 = N_DAYS if sub.end is None else min((sub.end - DATA_START).days, N_DAYS)
        if i1 <= i0:
            continue
        idx = np.arange(i0, i1)
        idx_parts.append(idx)
        cap_parts.append(np.full(len(idx), math.ceil(0.9 * sub.seats)))
        since = idx - (sub.start - DATA_START).days
        ramp_parts.append(0.6 + 0.4 * np.minimum(1.0, since / 30.0))
    if not idx_parts:
        return AccountUsage(np.zeros(0, dtype=int), np.zeros(0, dtype=int)), []
    idx = np.concatenate(idx_parts)
    cap = np.concatenate(cap_parts)
    mean = cap * account.engagement * CALENDAR[idx] * np.concatenate(ramp_parts)
    if account.true_region == OUTAGE_REGION:
        mean = mean * OUTAGE_MULT[idx]
    active = np.minimum(cap, rng.poisson(mean))
    sessions = rng.poisson(active * account.sessions_per_user)
    api = rng.poisson(active * account.api_per_user)
    reports = rng.poisson(active * account.reports_per_user)
    aid = account.account_id
    rows = [
        (aid, DATES[i], a, s, c, r)
        for i, a, s, c, r in zip(
            idx.tolist(),
            active.tolist(),
            sessions.tolist(),
            api.tolist(),
            reports.tolist(),
            strict=True,
        )
    ]
    return AccountUsage(idx, active), rows


def account_raw_events(
    account: Account, usage: AccountUsage, seed: int, eligible_users: list[int]
) -> list[tuple]:
    """(occurred_at, account_id, user_id, event_type) for the raw feed window."""
    rng = child_rng(seed, 6, account.account_id)
    mask = usage.idx >= RAW_START_IDX
    if not mask.any():
        return []
    days = usage.idx[mask]
    n = rng.poisson(usage.active[mask] * EVENT_RATE)
    total = int(n.sum())
    if total == 0:
        return []
    day_rep = np.repeat(days, n)
    hours = rng.choice(24, p=HOUR_P[account.true_region], size=total)
    secs = hours * 3600 + rng.integers(0, 3600, size=total)
    types = rng.choice(5, p=EVENT_P, size=total)
    users = rng.integers(0, max(1, len(eligible_users)), size=total)
    nulls = rng.random(total) < 0.05
    out = []
    for d, s, t, u, isnull in zip(
        day_rep.tolist(), secs.tolist(), types.tolist(), users.tolist(), nulls.tolist(), strict=True
    ):
        uid = None if isnull or not eligible_users else eligible_users[u]
        out.append(
            (LOCAL_MIDNIGHT[d] + dt.timedelta(seconds=s), account.account_id, uid, EVENT_TYPES[t])
        )
    return out


# Weekdays on which the feed was loaded twice (tried in order until about 3% duplicates).
REINGEST_CANDIDATES = [dt.date(2026, 9, 23), dt.date(2026, 10, 14), dt.date(2026, 11, 4),
                       dt.date(2026, 10, 28), dt.date(2026, 9, 30)]  # fmt: skip
TARGET_DUP_SHARE = 0.027


def finalize_raw_events(events: list[tuple], seed: int) -> list[tuple]:
    """Number events, assign ingest batches, then add the re-ingested duplicates."""
    rng = child_rng(seed, 7)
    events.sort(key=lambda e: (e[0], e[1], e[2] or 0, e[3]))
    rows: list[tuple] = []
    by_day: dict[dt.date, list[int]] = {}
    jitter = rng.integers(0, 900, size=len(events)).tolist()
    for n, (occ, aid, uid, etype) in enumerate(events):
        batch_day = occ.date() + dt.timedelta(days=1)
        loaded = min(ts(batch_day, 3 * 3600 + jitter[n]), CUTOFF_UTC)  # nothing loads after "now"
        rows.append((f"ev_{n + 1:08d}", aid, uid, etype, occ, loaded,
                     f"batch-{loaded:%Y%m%d}"))  # fmt: skip
        by_day.setdefault(ny_date(occ), []).append(n)
    total = len(rows)
    dup_rows: list[tuple] = []
    for day in REINGEST_CANDIDATES:
        if len(dup_rows) >= TARGET_DUP_SHARE * total:
            break
        load_day = day + dt.timedelta(days=6)
        for k, n in enumerate(by_day.get(day, [])):
            e = rows[n]
            dup_rows.append((e[0], e[1], e[2], e[3], e[4], ts(load_day, 15 * 3600 + (k * 7) % 600),
                             f"reingest-{load_day:%Y%m%d}"))  # fmt: skip
    return rows + dup_rows
