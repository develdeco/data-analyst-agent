"""Constants and time helpers shared by the seed generator modules.

All DATE columns are America/New_York business dates and all timestamps are UTC. The
New York offset is computed here from the US DST rules instead of a tz database so the
output is identical on every OS.
"""

from __future__ import annotations

import datetime as dt

import numpy as np

DATA_START = dt.date(2024, 12, 1)
DATA_END = dt.date(2026, 11, 30)  # inclusive
TODAY = dt.date(2026, 12, 1)
HISTORY_START = dt.date(2023, 7, 1)  # earliest subscription start of the opening book

PRICE_CHANGE_DATE = dt.date(2025, 9, 1)
PRICE_WINDOW_END = dt.date(2025, 12, 1)  # exclusive: Sep-Nov 2025 churn shock

OUTAGE_REGION = "EMEA"
OUTAGE_DAYS = (dt.date(2026, 6, 10), dt.date(2026, 6, 11), dt.date(2026, 6, 12))
RAW_WINDOW_START = dt.date(2026, 9, 2)  # last 90 days ending DATA_END

PLAN_ROWS = [
    (1, "starter", "Starter", 1),
    (2, "growth", "Growth", 2),
    (3, "business", "Business", 3),
    (4, "enterprise", "Enterprise", 4),
]
PRICE_HISTORY: list[tuple[int, dt.date, dt.date | None, float]] = [
    (1, dt.date(2023, 1, 1), None, 15.0),
    (2, dt.date(2023, 1, 1), PRICE_CHANGE_DATE, 30.0),
    (2, PRICE_CHANGE_DATE, None, 37.5),
    (3, dt.date(2023, 1, 1), None, 55.0),
    (4, dt.date(2023, 1, 1), None, 90.0),
]

REGIONS = ["NA", "EMEA", "APAC", "LATAM"]
SEGMENTS = ["smb", "mid_market", "enterprise"]
SEGMENT_PLAN_RANGE = {"smb": (1, 3), "mid_market": (2, 4), "enterprise": (3, 4)}


def list_price(plan_id: int, day: dt.date) -> float:
    for pid, start, end, price in PRICE_HISTORY:
        if pid == plan_id and start <= day and (end is None or day < end):
            return price
    raise ValueError(f"no price for plan {plan_id} on {day}")


def add_months(day: dt.date, months: int) -> dt.date:
    """Add whole months; callers keep day-of-month <= 28 so the result is always valid."""
    total = day.year * 12 + (day.month - 1) + months
    return dt.date(total // 12, total % 12 + 1, day.day)


def _nth_sunday(year: int, month: int, n: int) -> dt.date:
    first = dt.date(year, month, 1)
    return first + dt.timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def ny_offset_hours(utc: dt.datetime) -> int:
    """UTC offset of America/New_York at a UTC instant (-4 during DST, else -5)."""
    year = utc.year
    start = dt.datetime.combine(_nth_sunday(year, 3, 2), dt.time(7), tzinfo=dt.UTC)
    end = dt.datetime.combine(_nth_sunday(year, 11, 1), dt.time(6), tzinfo=dt.UTC)
    return -4 if start <= utc < end else -5


def ny_date(utc: dt.datetime) -> dt.date:
    """Reporting-time-zone business date of a UTC timestamp."""
    return (utc + dt.timedelta(hours=ny_offset_hours(utc))).date()


def ts(day: dt.date, seconds: int = 0) -> dt.datetime:
    """UTC timestamp `seconds` after 00:00 UTC on `day`."""
    return dt.datetime.combine(day, dt.time(), tzinfo=dt.UTC) + dt.timedelta(seconds=int(seconds))


def local_to_utc(day: dt.date, seconds: int = 0) -> dt.datetime:
    """UTC instant `seconds` after local midnight in New York on `day` (avoid 02:00 switches)."""
    midnight = dt.datetime.combine(day, dt.time(), tzinfo=dt.UTC)
    probe = midnight + dt.timedelta(hours=12)
    return midnight + dt.timedelta(hours=-ny_offset_hours(probe), seconds=int(seconds))


CUTOFF_UTC = local_to_utc(TODAY, 0)  # "now": nothing happens after this instant


def child_rng(seed: int, *keys: int) -> np.random.Generator:
    return np.random.default_rng([seed, *keys])


def money(x: float) -> float:
    return round(float(x), 2)
