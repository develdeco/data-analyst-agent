"""Numeric faithfulness: every number in the prose must come from a query result.

Deterministic, no model calls. A number in the answer is verified when some numeric
cell of a successful query result equals it after undoing the formatting the writer may
apply (thousands separators, currency, %, K/M/B suffixes, rounding to the shown
precision, sign). Structural numbers are exempt: dates, years, quarter labels, small
integers (<= 12), time windows ("last 90 days"), numbers inside code, and numbers the
user's own question contains.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass

from analyst.domain import QueryRecord, Verification

_MONTHS = (
    "jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    "sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_STRIP_PATTERNS = [
    re.compile(r"```.*?```", re.S),  # fenced code
    re.compile(r"`[^`]*`"),  # inline code
    # ISO dates / timestamps; digit lookarounds, not \b, so "_2026-11-30_" (emphasis) matches
    re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?:[T ][\d:.+Z-]+)?(?!\d)"),
    re.compile(rf"\b(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b", re.I),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\.?,?\s+\d{{4}}\b", re.I),
    re.compile(rf"\b(?:{_MONTHS})\.?\s+\d{{4}}\b", re.I),  # November 2026
    re.compile(rf"\b(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b", re.I),  # Nov 30
    re.compile(r"\b(?:Q[1-4]|H[12]|FY)\s?'?\d{2,4}\b", re.I),  # Q4 2025, FY26
    re.compile(r"\bQ[1-4]\b", re.I),
    re.compile(
        r"\b\d+(?:\.\d+)?[\s-]+(?:calendar\s+|trailing\s+|rolling\s+)?"
        r"(?:day|days|week|weeks|month|months|quarter|quarters|year|years)\b",
        re.I,
    ),
    re.compile(r"\b(?:top|bottom|first|last|past|trailing|rolling)\s+\d+\b", re.I),
]
_NUMBER = re.compile(
    r"(?P<cur>[$€£])?\s?"
    r"(?P<num>[-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?:\s?(?P<suf>%|percent\b|pp\b|percentage points?\b|[kK]\b|MM\b|[mM]\b|bn\b|[bB]\b"
    r"|million\b|billion\b|thousand\b|x\b))?"
)
_SCALE = {
    "k": 1e3,
    "thousand": 1e3,
    "m": 1e6,
    "mm": 1e6,
    "million": 1e6,
    "b": 1e9,
    "bn": 1e9,
    "billion": 1e9,
}


@dataclass(frozen=True)
class ProseNumber:
    text: str
    value: float
    tolerance: float
    percent: bool


def extract_numbers(prose: str, *, question: str = "") -> list[ProseNumber]:
    cleaned = prose
    for pat in _STRIP_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    question_numbers = {m.group("num").replace(",", "") for m in _NUMBER.finditer(question)}
    found: list[ProseNumber] = []
    for m in _NUMBER.finditer(cleaned):
        raw = m.group("num").replace("−", "-")
        start = m.start("num")
        if start > 0 and (cleaned[start - 1].isalpha() or cleaned[start - 1] in "_#"):
            continue  # part of an identifier such as q3, v2, #4
        digits = raw.replace(",", "")
        cur, suf = m.group("cur"), (m.group("suf") or "").lower()
        value = float(digits)
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        plain = not cur and not suf
        if plain and decimals == 0:
            if 1900 <= abs(value) <= 2100:
                continue  # a year
            if abs(value) <= 12:
                continue  # structural count ("3 regions", "top 5")
        if digits.lstrip("-") in question_numbers:
            continue
        if suf == "x":
            continue  # multipliers like "2x" are derived wording; skip rather than guess
        scale = _SCALE.get(suf, 1.0)
        percent = suf in {"%", "percent", "pp", "percentage point", "percentage points"}
        tol = 0.5 * 10 ** (-decimals) * scale
        found.append(
            ProseNumber(
                text=m.group(0).strip(), value=value * scale, tolerance=tol, percent=percent
            )
        )
    return found


def _result_values(queries: Iterable[QueryRecord]) -> list[float]:
    values: list[float] = []
    for q in queries:
        if q.status != "ok":
            continue
        for row in q.rows:
            for cell in row:
                if isinstance(cell, bool):
                    continue
                if isinstance(cell, (int, float)):
                    values.append(float(cell))
                elif isinstance(cell, str):
                    try:
                        values.append(float(cell.replace(",", "")))
                    except ValueError:
                        continue
        values.append(float(q.row_count))
    return values


def _matches(n: ProseNumber, v: float) -> bool:
    if math.isnan(v):
        return False
    for target in (v, abs(v)):
        if abs(abs(n.value) - target) <= n.tolerance + 1e-9 * max(1.0, abs(target)):
            return True
        if n.percent and abs(abs(n.value) / 100 - target) <= n.tolerance / 100 + 1e-12:
            return True
    return False


def verify_numbers(
    prose: str, queries: Iterable[QueryRecord], *, question: str = ""
) -> Verification:
    numbers = extract_numbers(prose, question=question)
    values = _result_values(queries)
    unverified = [n.text for n in numbers if not any(_matches(n, v) for v in values)]
    return Verification(numbers_checked=len(numbers), unverified=unverified)
