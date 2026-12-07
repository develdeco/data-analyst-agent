"""Accounts and their subscription lifecycles (the revenue backbone of the dataset).

Every account is simulated independently from its own seeded generator. All plan, seat and
price changes and all churn happen on the account's billing boundaries (monthly accounts:
every month on the anchor day; annual accounts: every year), so subscription rows line up
exactly with invoice periods and the generator invariants hold by construction.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

import numpy as np

from analyst.seed._common import (
    DATA_END,
    DATA_START,
    HISTORY_START,
    PRICE_CHANGE_DATE,
    PRICE_WINDOW_END,
    REGIONS,
    SEGMENT_PLAN_RANGE,
    SEGMENTS,
    add_months,
    child_rng,
    list_price,
    money,
    ts,
)
from analyst.seed._text import (
    ACCOUNT_OWNERS,
    COMPANY_SUFFIX,
    COUNTRIES,
    INDUSTRIES,
    WORDS_A,
    WORDS_B,
)

SEGMENT_SHARE = {"enterprise": 0.08, "mid_market": 0.30}  # smb gets the rest
OPENING_SHARE = 0.33

REGION_P = {
    "smb": [0.40, 0.27, 0.18, 0.15],
    "mid_market": [0.46, 0.29, 0.15, 0.10],
    "enterprise": [0.55, 0.27, 0.12, 0.06],
}
INDUSTRY_P = {
    "smb": [0.26, 0.12, 0.08, 0.20, 0.06, 0.08, 0.08, 0.12],
    "mid_market": [0.22, 0.16, 0.18, 0.12, 0.12, 0.04, 0.12, 0.04],
    "enterprise": [0.18, 0.18, 0.14, 0.08, 0.28, 0.06, 0.06, 0.02],
}
PLAN_P = {  # over the segment's plan range
    "smb": [0.45, 0.50, 0.05],
    "mid_market": [0.35, 0.55, 0.10],
    "enterprise": [0.30, 0.70],
}
ANNUAL_P = {"smb": 0.22, "mid_market": 0.45, "enterprise": 0.80}
COUNTRY_P = {
    "NA": [0.88, 0.12],
    "EMEA": [0.35, 0.30, 0.20, 0.15],
    "APAC": [0.40, 0.35, 0.25],
    "LATAM": [0.55, 0.30, 0.15],
}
MONTH_SEASON = [1.10, 0.95, 1.05, 1.00, 1.00, 0.95, 0.85, 0.80, 1.10, 1.10, 1.05, 0.85]  # Jan..Dec

CHURN_BASE = {"smb": 0.022, "mid_market": 0.011, "enterprise": 0.005}  # monthly hazard
PLAN_CHURN_MULT = {1: 1.25, 2: 1.0, 3: 0.9, 4: 0.8}
ANNUAL_CHURN_MULT = 0.8
PRICE_SHOCK = 2.75  # SMB Growth churn multiplier in Sep-Nov 2025
P_EXPAND = {"smb": 0.030, "mid_market": 0.040, "enterprise": 0.050}
P_CONTRACT = {"smb": 0.008, "mid_market": 0.010, "enterprise": 0.012}
P_UPGRADE = {"smb": 0.012, "mid_market": 0.012, "enterprise": 0.008}
P_DOWNGRADE = {"smb": 0.005, "mid_market": 0.005, "enterprise": 0.004}
P_REACTIVATE = 0.12
CHURN_REASONS = ["price", "budget", "product_fit", "competitor", "consolidation", "other"]
CHURN_REASON_P = {
    "smb": [0.14, 0.34, 0.22, 0.18, 0.02, 0.10],
    "mid_market": [0.10, 0.26, 0.25, 0.22, 0.10, 0.07],
    "enterprise": [0.06, 0.18, 0.25, 0.27, 0.18, 0.06],
}
PRICE_SHOCK_REASON_SHARE = 1 - 1 / PRICE_SHOCK  # excess churn in the window is price-driven


@dataclass(eq=False)
class Sub:
    account_id: int
    plan_id: int
    cycle: str
    seats: int
    mrr: float
    start: dt.date
    anchor: dt.date
    end: dt.date | None = None
    sub_id: int = 0


@dataclass(eq=False)
class Ev:
    account_id: int
    date: dt.date
    type: str
    before: float
    after: float
    sub: Sub | None
    prev: Sub | None
    reason: str | None = None
    event_id: int = 0


@dataclass(eq=False)
class UserSpec:
    created: dt.datetime
    deactivated: dt.datetime | None
    role: str
    user_id: int = 0


@dataclass(eq=False)
class Account:
    account_id: int
    name: str
    industry: str
    segment: str
    true_region: str  # behavioural region; `region` below is NULL for ~4% of accounts
    region: str | None
    country: str | None
    employees: int
    owner: str
    start: dt.date
    opening: bool
    cycle: str
    plan_id: int
    seats: int
    engagement: float
    sessions_per_user: float
    api_per_user: float
    reports_per_user: float
    ticket_mult: float
    payment_method: str
    subs: list[Sub] = field(default_factory=list)
    events: list[Ev] = field(default_factory=list)
    users: list[UserSpec] = field(default_factory=list)

    @property
    def created_at(self) -> dt.datetime:
        return ts(self.start, 14 * 3600 + (self.account_id * 977) % 7 * 3600)


def region_is_unknown(account_id: int) -> bool:
    """Exactly 4% of account ids, spread evenly (about 2 of the first 60)."""
    return (account_id * 37) % 100 < 4


def _segment_counts(n: int) -> dict[str, int]:
    n_ent = max(2, round(SEGMENT_SHARE["enterprise"] * n))
    n_mid = max(4, round(SEGMENT_SHARE["mid_market"] * n))
    return {"smb": n - n_ent - n_mid, "mid_market": n_mid, "enterprise": n_ent}


def _arrival_weights(segment: str) -> np.ndarray:
    """Relative new-logo weight for each of the 24 months from DATA_START."""
    w = np.zeros(24)
    for i in range(24):
        month = (DATA_START.month - 1 + i) % 12  # 0 = Jan
        weight = (0.75 + 0.5 * i / 23) * MONTH_SEASON[month]
        if segment == "mid_market" and month in (9, 10, 11):
            weight *= 1.35
        if segment == "enterprise":
            if month in (9, 10, 11):
                weight *= 1.9
            elif month in (2, 5, 8):
                weight *= 1.25
        w[i] = weight
    return w / w.sum()


def _draw_start_dates(rng: np.random.Generator, segment: str, n_open: int, n_new: int):
    starts: list[tuple[dt.date, bool]] = []
    open_months = (
        (DATA_START.year - HISTORY_START.year) * 12 + DATA_START.month - HISTORY_START.month
    )
    for _ in range(n_open):
        m = int(rng.integers(0, open_months))
        starts.append((add_months(HISTORY_START, m).replace(day=int(rng.integers(1, 29))), True))
    counts = rng.multinomial(n_new, _arrival_weights(segment))
    for i, c in enumerate(counts):
        for _ in range(int(c)):
            starts.append((add_months(DATA_START, i).replace(day=int(rng.integers(1, 29))), False))
    return starts


def _draw_seats(rng: np.random.Generator, segment: str) -> int:
    if segment == "smb":
        return int(np.clip(round(rng.lognormal(math.log(8), 0.55)), 2, 45))
    if segment == "mid_market":
        return int(np.clip(round(rng.lognormal(math.log(45), 0.55)), 12, 180))
    return int(np.clip(round(rng.lognormal(math.log(260), 0.6)), 80, 1200))


def _employees(rng: np.random.Generator, segment: str, seats: int) -> int:
    factor = {"smb": 3.0, "mid_market": 10.0, "enterprise": 25.0}[segment]
    return max(5, int(seats * factor * rng.uniform(0.6, 1.8)))


def build_accounts(seed: int, n_accounts: int) -> list[Account]:
    rng = child_rng(seed, 1)
    counts = _segment_counts(n_accounts)
    raw: list[tuple[dt.date, bool, str, float]] = []
    for segment in SEGMENTS:
        n_seg = counts[segment]
        n_open = max(1, round(OPENING_SHARE * n_seg))
        for start, opening in _draw_start_dates(rng, segment, n_open, n_seg - n_open):
            raw.append((start, opening, segment, float(rng.random())))
    raw.sort(key=lambda r: (r[0], r[3]))
    name_idx = rng.permutation(len(WORDS_A) * len(WORDS_B))[:n_accounts]

    accounts: list[Account] = []
    for i, (start, opening, segment, _tie) in enumerate(raw):
        account_id = i + 1
        arng = child_rng(seed, 2, account_id)
        region = REGIONS[int(arng.choice(4, p=REGION_P[segment]))]
        country = COUNTRIES[region][int(arng.choice(len(COUNTRIES[region]), p=COUNTRY_P[region]))]
        lo, hi = SEGMENT_PLAN_RANGE[segment]
        plan_id = lo + int(arng.choice(hi - lo + 1, p=PLAN_P[segment]))
        cycle = "annual" if arng.random() < ANNUAL_P[segment] else "monthly"
        seats = _draw_seats(arng, segment)
        a_i, b_i = divmod(int(name_idx[i]), len(WORDS_B))
        method_p = {
            "smb": ([0.80, 0.20, 0.0] if cycle == "monthly" else [0.95, 0.05, 0.0]),
            "mid_market": [0.30, 0.55, 0.15],
            "enterprise": [0.0, 0.40, 0.60],
        }[segment]
        accounts.append(
            Account(
                account_id=account_id,
                name=f"{WORDS_A[a_i]} {WORDS_B[b_i]} {COMPANY_SUFFIX[country]}",
                industry=INDUSTRIES[int(arng.choice(len(INDUSTRIES), p=INDUSTRY_P[segment]))],
                segment=segment,
                true_region=region,
                region=None if region_is_unknown(account_id) else region,
                country=None if region_is_unknown(account_id) else country,
                employees=_employees(arng, segment, seats),
                owner=ACCOUNT_OWNERS[int(arng.integers(0, len(ACCOUNT_OWNERS)))],
                start=start,
                opening=opening,
                cycle=cycle,
                plan_id=plan_id,
                seats=seats,
                engagement=float(
                    np.clip(arng.normal(0.58 if segment == "smb" else 0.5, 0.13), 0.2, 0.9)
                ),
                sessions_per_user=float(arng.uniform(1.8, 3.6)),
                api_per_user=float(np.clip(arng.lognormal(math.log(25), 0.9), 2, 400)),
                reports_per_user=float(arng.uniform(0.2, 0.7)),
                ticket_mult=float(arng.lognormal(0, 0.45)),
                payment_method=["card", "ach", "wire"][int(arng.choice(3, p=method_p))],
            )
        )
    return accounts


def _annual(p: float) -> float:
    return 1 - (1 - min(p, 0.95)) ** 12


def _per_boundary(p: float, monthly: bool) -> float:
    return p if monthly else _annual(p)


def _in_price_window(account: Account, plan_id: int, b: dt.date) -> bool:
    return account.segment == "smb" and plan_id == 2 and PRICE_CHANGE_DATE <= b < PRICE_WINDOW_END


def simulate(account: Account, seed: int, *, force_price_churn: bool = False) -> None:
    """Fill account.subs and account.events (deterministic for a given seed)."""
    rng = child_rng(seed, 3, account.account_id, int(force_price_churn))
    seg = account.segment
    subs: list[Sub] = []
    events: list[Ev] = []

    def open_sub(plan: int, seats: int, day: dt.date, anchor: dt.date, cycle: str) -> Sub:
        sub = Sub(
            account.account_id,
            plan,
            cycle,
            seats,
            money(seats * list_price(plan, day)),
            day,
            anchor,
        )
        subs.append(sub)
        return sub

    cur = open_sub(account.plan_id, account.seats, account.start, account.start, account.cycle)
    events.append(Ev(account.account_id, account.start, "new", 0.0, cur.mrr, cur, None))
    k = 1
    forced_done = False
    lo, hi = SEGMENT_PLAN_RANGE[seg]
    while True:
        monthly = cur.cycle == "monthly"
        b = add_months(cur.anchor, k * (1 if monthly else 12))
        if b > DATA_END:
            break
        k += 1
        if b < DATA_START:
            continue
        tenure_months = (b.year - cur.anchor.year) * 12 + b.month - cur.anchor.month
        shock = _in_price_window(account, cur.plan_id, b)
        h = CHURN_BASE[seg] * PLAN_CHURN_MULT[cur.plan_id] * (1.3 if tenure_months < 4 else 1.0)
        if shock:
            h *= PRICE_SHOCK
        p_churn = h if monthly else _annual(h * ANNUAL_CHURN_MULT)
        forced = force_price_churn and shock and not forced_done
        if forced or rng.random() < p_churn:
            forced_done = forced_done or forced
            if shock and (forced or rng.random() < PRICE_SHOCK_REASON_SHARE):
                reason = "price"
            else:
                reason = CHURN_REASONS[int(rng.choice(6, p=CHURN_REASON_P[seg]))]
            cur.end = b
            events.append(Ev(account.account_id, b, "churn", cur.mrr, 0.0, None, cur, reason))
            if rng.random() >= P_REACTIVATE:
                break
            r = b + dt.timedelta(days=int(rng.integers(45, 300)))
            r = r.replace(day=min(r.day, 28))
            if r > DATA_END:
                break
            seats = max(1, round(cur.seats * rng.uniform(0.6, 1.1)))
            cur = open_sub(cur.plan_id, seats, r, r, cur.cycle)
            events.append(Ev(account.account_id, r, "reactivation", 0.0, cur.mrr, cur, None))
            k = 1
            continue

        # no churn: at most one change at this boundary
        unit = cur.mrr / cur.seats
        new_plan, new_seats, etype = cur.plan_id, cur.seats, None
        if list_price(cur.plan_id, b) > unit + 1e-9:
            etype = "price_increase"
        else:
            u = rng.random()
            c1 = _per_boundary(P_EXPAND[seg], monthly)
            c2 = c1 + _per_boundary(P_CONTRACT[seg], monthly)
            c3 = c2 + _per_boundary(P_UPGRADE[seg], monthly)
            c4 = c3 + _per_boundary(P_DOWNGRADE[seg], monthly)
            if u < c1:
                etype = "seat_expansion"
                new_seats = cur.seats + max(1, round(cur.seats * rng.uniform(0.10, 0.35)))
            elif u < c2 and cur.seats > 1:
                etype = "seat_contraction"
                new_seats = cur.seats - min(
                    cur.seats - 1, max(1, round(cur.seats * rng.uniform(0.1, 0.3)))
                )
            elif c2 <= u < c3 and cur.plan_id < hi:
                etype = "upgrade"
                new_plan = cur.plan_id + 1
            elif c3 <= u < c4 and cur.plan_id > lo:
                etype = "downgrade"
                new_plan = cur.plan_id - 1
        if etype is None:
            continue
        nxt = open_sub(new_plan, new_seats, b, cur.anchor, cur.cycle)
        cur.end = b
        events.append(Ev(account.account_id, b, etype, cur.mrr, nxt.mrr, nxt, cur))
        cur = nxt
    account.subs = subs
    account.events = events


def build_users(account: Account, seed: int) -> None:
    """Provision users to roughly 90% of the paid seats; deactivate on contraction and churn."""
    rng = child_rng(seed, 4, account.account_id)
    users: list[UserSpec] = []
    active: list[UserSpec] = []
    for i, sub in enumerate(account.subs):
        target = max(1, math.ceil(0.9 * sub.seats))
        while len(active) < target:
            role = (
                "admin"
                if not users
                else ["admin", "member", "viewer"][int(rng.choice(3, p=[0.1, 0.72, 0.18]))]
            )
            spec = UserSpec(ts(sub.start, int(rng.integers(13 * 3600, 21 * 3600))), None, role)
            users.append(spec)
            active.append(spec)
        while len(active) > target:
            active.pop().deactivated = ts(sub.start, int(rng.integers(13 * 3600, 21 * 3600)))
        continues = i + 1 < len(account.subs) and account.subs[i + 1].start == sub.end
        if sub.end is not None and not continues:
            for spec in active:
                spec.deactivated = ts(sub.end, int(rng.integers(13 * 3600, 21 * 3600)))
            active = []
    account.users = users
