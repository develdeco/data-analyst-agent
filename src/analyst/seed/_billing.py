"""Invoices and payments: on-time, late, partial, retried, unpaid and void cases."""

from __future__ import annotations

import bisect
import datetime as dt
from dataclasses import dataclass, field

import numpy as np

from analyst.seed._common import (
    CUTOFF_UTC,
    DATA_END,
    DATA_START,
    TODAY,
    add_months,
    child_rng,
    money,
    ts,
)
from analyst.seed._lifecycle import Account, Sub

NET_DAYS = {"smb": 15, "mid_market": 30, "enterprise": 45}
P_VOID_SIBLING = 0.012
PLANT_AMOUNT_CAP = 60_000.0  # planted boundary payments are large but not whole-month dominating
# Cumulative outcome thresholds: on time, late, card retry, partial, else unpaid.
OUTCOME_CUM = (0.84, 0.92, 0.95, 0.98)


@dataclass(eq=False)
class Pay:
    paid_at: dt.datetime
    amount: float
    method: str
    payment_id: int = 0


@dataclass(eq=False)
class Inv:
    account_id: int
    sub: Sub
    invoice_date: dt.date
    period_start: dt.date
    period_end: dt.date
    amount: float
    status: str
    due: dt.date
    pays: list[Pay] = field(default_factory=list)
    invoice_id: int = 0


def _pay_seconds(rng: np.random.Generator, method: str) -> int:
    if method == "ach" and rng.random() < 0.45:
        return int(rng.integers(0, 5 * 3600))  # overnight batch settlement (UTC)
    if method == "wire":
        return int(rng.integers(13 * 3600, 20 * 3600))
    return int(rng.integers(13 * 3600, 23 * 3600))


def _offset_days(rng: np.random.Generator, method: str) -> int:
    lo, hi = {"card": (0, 3), "ach": (2, 13), "wire": (8, 31)}[method]
    return int(rng.integers(lo, hi))


def account_invoices(account: Account, seed: int) -> list[Inv]:
    rng = child_rng(seed, 8, account.account_id)
    method = account.payment_method
    net = NET_DAYS[account.segment]
    out: list[Inv] = []
    for sub in account.subs:
        step = 1 if sub.cycle == "monthly" else 12
        j = 0
        while True:
            ps = add_months(sub.start, j * step)
            j += 1
            if (sub.end is not None and ps >= sub.end) or ps > DATA_END:
                break
            if ps < DATA_START:
                continue
            pe = add_months(ps, step)
            amount = money(sub.mrr * step)
            due = ps + dt.timedelta(days=net)
            inv = Inv(account.account_id, sub, ps, ps, pe, amount, "open", due)
            out.append(inv)
            if rng.random() < P_VOID_SIBLING:
                out.append(Inv(account.account_id, sub, ps, ps, pe, amount, "void", due))
            u = rng.random()
            if u < OUTCOME_CUM[0]:
                when = [(ps + dt.timedelta(days=_offset_days(rng, method)), amount)]
            elif u < OUTCOME_CUM[1] or (u < OUTCOME_CUM[2] and method != "card"):
                when = [(due + dt.timedelta(days=int(rng.integers(3, 41))), amount)]
            elif u < OUTCOME_CUM[2]:  # card declined first, retried successfully
                when = [(ps + dt.timedelta(days=int(rng.integers(4, 13))), amount)]
            elif u < OUTCOME_CUM[3]:
                first = money(amount * rng.uniform(0.3, 0.8))
                when = [(ps + dt.timedelta(days=_offset_days(rng, method)), first)]
                if rng.random() < 0.5:
                    when.append(
                        (due + dt.timedelta(days=int(rng.integers(10, 61))), money(amount - first))
                    )
            else:
                when = []
            for day, amt in when:
                paid_at = ts(day, _pay_seconds(rng, method))
                if paid_at <= CUTOFF_UTC:
                    inv.pays.append(Pay(paid_at, amt, method))
            paid = sum(p.amount for p in inv.pays)
            if paid >= amount - 0.005:
                inv.status = "paid"
            elif (TODAY - due).days > 120:
                inv.status = "uncollectible"
    return out


def plant_boundary_payments(invoices: list[Inv], n_per_boundary: int, seed: int) -> None:
    """Move large single payments to 01:00-03:59 UTC on the 1st of each month.

    Those instants are the previous evening in New York, so the month total differs between
    UTC and reporting-timezone bucketing.
    """
    rng = child_rng(seed, 9)
    singles = [(i.invoice_date, p, i) for i in invoices if i.status == "paid" and len(i.pays) == 1
               for p in i.pays]  # fmt: skip
    singles.sort(key=lambda t: (t[1].paid_at, t[2].account_id))
    times = [t[1].paid_at for t in singles]
    used: set[int] = set()
    boundary = dt.date(2025, 1, 1)
    while boundary <= TODAY:
        lo = bisect.bisect_left(times, ts(boundary - dt.timedelta(days=12)))
        hi = bisect.bisect_left(times, ts(boundary + dt.timedelta(days=12)))
        cands = [t for t in singles[lo:hi] if t[0] < boundary and id(t[1]) not in used]
        sized = [t for t in cands if t[1].amount <= PLANT_AMOUNT_CAP]
        cands = sized or sorted(cands, key=lambda t: t[1].amount)[:n_per_boundary]
        cands.sort(key=lambda t: (-t[1].amount, t[2].account_id))
        for _, pay, _inv in cands[:n_per_boundary]:
            pay.paid_at = ts(boundary, 3600 + int(rng.integers(0, 3 * 3600)))
            used.add(id(pay))
        boundary = add_months(boundary, 1)
