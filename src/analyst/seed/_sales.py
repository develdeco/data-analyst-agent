"""Sales pipeline: won and lost deals tied to the revenue story, plus the open pipeline."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np

from analyst.seed._common import DATA_END, DATA_START, REGIONS, TODAY, child_rng, money
from analyst.seed._lifecycle import REGION_P, Account
from analyst.seed._text import CRM_NOTES, SALES_REPS, WORDS_A, WORDS_C

SOURCES = ["inbound", "outbound", "partner", "event", "referral"]
SOURCE_P = {
    "smb": [0.38, 0.12, 0.12, 0.18, 0.20],
    "mid_market": [0.28, 0.26, 0.16, 0.14, 0.16],
    "enterprise": [0.15, 0.42, 0.18, 0.15, 0.10],
}
BASE_WIN = {"smb": 0.30, "mid_market": 0.22, "enterprise": 0.15}
SOURCE_WIN_MULT = {"inbound": 1.1, "outbound": 0.6, "partner": 1.25, "event": 0.85, "referral": 1.5}
CYCLE_DAYS = {"smb": 25, "mid_market": 60, "enterprise": 120}
ACV_MEDIAN = {"smb": 3000.0, "mid_market": 36000.0, "enterprise": 280000.0}
LOSS_REASONS = ["price", "competitor", "no_decision", "timing", "product_fit", "budget"]
LOSS_P = {
    "smb": [0.30, 0.18, 0.20, 0.12, 0.08, 0.12],
    "mid_market": [0.22, 0.24, 0.22, 0.12, 0.10, 0.10],
    "enterprise": [0.12, 0.28, 0.28, 0.14, 0.10, 0.08],
}
OPEN_STAGES = ["prospecting", "qualification", "proposal", "negotiation"]


@dataclass(eq=False)
class Opp:
    account_id: int | None
    name: str
    type: str
    segment: str
    region: str | None
    stage: str
    amount: float
    created: dt.date
    close: dt.date
    owner: str
    source: str
    loss_reason: str | None
    notes: str | None
    opp_id: int = 0


def win_rate(segment: str, source: str) -> float:
    return min(0.8, BASE_WIN[segment] * SOURCE_WIN_MULT[source])


def _note(rng: np.random.Generator) -> str | None:
    if rng.random() < 0.45:
        return None
    return CRM_NOTES[int(rng.integers(0, len(CRM_NOTES)))].format(n=int(rng.integers(5, 200)))


def _cycle(rng: np.random.Generator, segment: str) -> dt.timedelta:
    return dt.timedelta(days=max(7, int(CYCLE_DAYS[segment] * float(rng.lognormal(0, 0.35)))))


def _prospect_name(rng: np.random.Generator) -> str:
    a = WORDS_A[int(rng.integers(0, len(WORDS_A)))]
    c = WORDS_C[int(rng.integers(0, len(WORDS_C)))]
    return f"{a} {c} - new business"


def build_opportunities(accounts: list[Account], seed: int) -> list[Opp]:
    rng = child_rng(seed, 12)
    reps = SALES_REPS
    opps: list[Opp] = []

    def rep() -> str:
        return reps[int(rng.integers(0, len(reps)))]

    for a in accounts:
        first = a.subs[0]
        if not a.opening:
            seg = a.segment
            source = SOURCES[int(rng.choice(5, p=SOURCE_P[seg]))]
            opps.append(Opp(a.account_id, f"{a.name} - new business", "new_business", seg, a.region,
                            "closed_won", money(12 * first.mrr), a.start - _cycle(rng, seg), a.start,
                            rep(), source, None, _note(rng)))  # fmt: skip
            w = win_rate(seg, source)
            for _ in range(int(rng.poisson((1 - w) / w))):
                close = a.start + dt.timedelta(days=int(rng.integers(-45, 46)))
                if not DATA_START <= close <= DATA_END:
                    continue
                region = REGIONS[int(rng.choice(4, p=REGION_P[seg]))]
                opps.append(Opp(None, _prospect_name(rng), "new_business", seg, region, "closed_lost",
                                money(12 * first.mrr * float(rng.lognormal(0, 0.4))),
                                close - _cycle(rng, seg), close, rep(), source,
                                LOSS_REASONS[int(rng.choice(6, p=LOSS_P[seg]))], _note(rng)))  # fmt: skip
        # expansions and renewals
        for e in a.events:
            if e.type in ("upgrade", "seat_expansion") and e.date >= DATA_START:
                r = rng.random()
                if r < 0.6 or r > 0.9:
                    won = r < 0.6
                    opps.append(Opp(a.account_id, f"{a.name} - expansion", "expansion", a.segment, a.region,
                                    "closed_won" if won else "closed_lost",
                                    money(12 * abs(e.after - e.before)) if won else money(12 * e.before * 0.2),
                                    e.date - dt.timedelta(days=int(rng.integers(15, 61))), e.date,
                                    rep(), SOURCES[int(rng.choice(5, p=[0.4, 0.2, 0.1, 0.1, 0.2]))],
                                    None if won else "budget", _note(rng)))  # fmt: skip
        for i, sub in enumerate(a.subs):
            if sub.cycle != "annual":
                continue
            end = sub.end if sub.end is not None else DATA_END + dt.timedelta(days=1)
            j = 1
            while True:
                b = _add_years(sub.start, j)
                j += 1
                if b > end or b > DATA_END:
                    break
                if b < DATA_START or b == end:
                    continue
                opps.append(_renewal(a, b, True, sub.mrr, None, rng, rep()))
            if sub.end is not None and DATA_START <= sub.end <= DATA_END:
                churn = next((e for e in a.events if e.type == "churn" and e.date == sub.end), None)
                if churn is not None:
                    opps.append(_renewal(a, sub.end, False, sub.mrr, churn.reason, rng, rep()))
                else:
                    opps.append(_renewal(a, sub.end, True, a.subs[i + 1].mrr, None, rng, rep()))
    opps.extend(_open_pipeline(accounts, rng))
    opps.sort(key=lambda o: (o.created, o.name, o.close))
    for n, o in enumerate(opps, start=1):
        o.opp_id = n
    return opps


def _add_years(day: dt.date, years: int) -> dt.date:
    return day.replace(year=day.year + years)


def _renewal(a: Account, close: dt.date, won: bool, mrr: float, reason: str | None,
             rng: np.random.Generator, owner: str) -> Opp:  # fmt: skip
    return Opp(a.account_id, f"{a.name} - renewal {close.year}", "renewal", a.segment, a.region,
               "closed_won" if won else "closed_lost", money(12 * mrr),
               close - dt.timedelta(days=int(rng.integers(45, 91))), close, owner, "inbound",
               None if won else reason, _note(rng))  # fmt: skip


def _open_pipeline(accounts: list[Account], rng: np.random.Generator) -> list[Opp]:
    out: list[Opp] = []
    recent = dt.date(2026, 6, 1)
    for seg in ("smb", "mid_market", "enterprise"):
        monthly = (
            sum(1 for a in accounts if a.segment == seg and not a.opening and a.start >= recent) / 6
        )
        n_open = max(3, round(3.5 * monthly / BASE_WIN[seg]))
        for _ in range(n_open):
            age = int(rng.integers(0, 150))
            created = DATA_END - dt.timedelta(days=age)
            if age < 20:
                p = [0.45, 0.35, 0.15, 0.05]
            elif age < 60:
                p = [0.15, 0.30, 0.35, 0.20]
            else:
                p = [0.05, 0.15, 0.35, 0.45]
            stage = OPEN_STAGES[int(rng.choice(4, p=p))]
            close = created + _cycle(rng, seg)
            if close < TODAY + dt.timedelta(days=5):
                close = TODAY + dt.timedelta(days=int(rng.integers(5, 65)))
            amount = money(ACV_MEDIAN[seg] * float(rng.lognormal(0, 0.5)))
            source = SOURCES[int(rng.choice(5, p=SOURCE_P[seg]))]
            owner = SALES_REPS[int(rng.integers(0, len(SALES_REPS)))]
            if rng.random() < 0.8:
                region = REGIONS[int(rng.choice(4, p=REGION_P[seg]))]
                out.append(Opp(None, _prospect_name(rng), "new_business", seg, region, stage, amount,
                               created, close, owner, source, None, _note(rng)))  # fmt: skip
            else:
                live = [a for a in accounts if a.segment == seg and a.subs[-1].end is None]
                if not live:
                    continue
                a = live[int(rng.integers(0, len(live)))]
                out.append(Opp(a.account_id, f"{a.name} - expansion", "expansion", seg, a.region, stage,
                               amount, created, close, owner, source, None, _note(rng)))  # fmt: skip
    return out
