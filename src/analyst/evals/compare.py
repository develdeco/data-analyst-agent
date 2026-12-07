"""Execution-accuracy comparison of an agent result set with a gold result set.

Row order and column names/order are ignored unless the case says `ordered`. Columns are
matched by their values, so an agent may alias or reorder columns and add helper columns.
Numbers match within `numeric_abs_tol` or `numeric_rel_tol`; dates match across ISO strings,
`date` and `datetime`; NULL only matches NULL (ADR 0060).
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import re
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import Any

from analyst.evals.dataset import CompareSpec

_NUMERIC = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_BOOL_STR = {"true": True, "t": True, "false": False, "f": False}

_MAX_ASSIGNMENTS = 500  # column-mapping attempts before giving up on a result set

# A normalised cell: (kind, value). kinds: null, bool, boolstr, num, date, dt, str
Cell = tuple[str, Any]


@dataclass(frozen=True)
class Comparison:
    matched: bool
    reason: str = ""


def normalize(value: Any) -> Cell:
    """Canonical form of a database or JSON value (Decimal, int/float, dates, ISO strings)."""
    if value is None:
        return ("null", None)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float, decimal.Decimal)):
        f = float(value)
        return ("null", None) if math.isnan(f) else ("num", f)
    if isinstance(value, dt.datetime):
        return ("dt", value)
    if isinstance(value, dt.date):
        return ("date", value)
    s = str(value).strip()
    if _NUMERIC.match(s):
        return ("num", float(s))
    if _ISO_DATE.match(s):
        try:
            return ("date", dt.date.fromisoformat(s))
        except ValueError:
            pass
    if _ISO_DATETIME.match(s):
        try:
            return ("dt", dt.datetime.fromisoformat(s))
        except ValueError:
            pass
    if s.lower() in _BOOL_STR:
        return ("boolstr", _BOOL_STR[s.lower()])
    return ("str", s.casefold())


def _num_close(a: float, b: float, spec: CompareSpec) -> bool:
    diff = abs(a - b)
    return diff <= spec.numeric_abs_tol or diff <= spec.numeric_rel_tol * max(abs(a), abs(b))


def _wall_date(v: Cell) -> dt.date:
    return v[1].date() if v[0] == "dt" else v[1]


def _instant(d: dt.datetime) -> dt.datetime:
    return d.astimezone(dt.UTC) if d.tzinfo else d


def cells_match(a: Cell, b: Cell, spec: CompareSpec) -> bool:
    ka, kb = a[0], b[0]
    if ka == "null" or kb == "null":
        return ka == kb
    if ka == "num" and kb == "num":
        return _num_close(a[1], b[1], spec)
    if ka in ("bool", "boolstr") and kb in ("bool", "boolstr"):
        return a[1] == b[1]
    if ka in ("date", "dt") and kb in ("date", "dt"):
        if ka == "dt" and kb == "dt":
            x, y = a[1], b[1]
            if (x.tzinfo is None) != (y.tzinfo is None):
                return x.replace(tzinfo=None) == y.replace(tzinfo=None)
            return _instant(x) == _instant(y)
        return _wall_date(a) == _wall_date(b)
    if ka == "str" and kb == "str":
        return a[1] == b[1]
    return False


def _sort_key(c: Cell) -> tuple[int, Any]:
    kind, v = c
    if kind == "null":
        return (0, 0)
    if kind in ("bool", "boolstr"):
        return (1, int(v))
    if kind == "num":
        return (2, v)
    if kind in ("date", "dt"):
        return (3, _wall_date(c).toordinal())
    return (4, v)


def _row_key(cells: Sequence[Cell]) -> tuple[Hashable, ...]:
    """Bucket key from the non-numeric cells (numbers are compared with tolerance)."""
    key: list[Hashable] = []
    for c in cells:
        if c[0] == "num":
            continue
        if c[0] in ("date", "dt"):
            key.append(("d", _wall_date(c)))
        elif c[0] in ("bool", "boolstr"):
            key.append(("b", c[1]))
        else:
            key.append((c[0], c[1]))
    return tuple(key)


def _column_compatible(gold_col: list[Cell], agent_col: list[Cell], spec: CompareSpec) -> bool:
    g = sorted(gold_col, key=_sort_key)
    a = sorted(agent_col, key=_sort_key)
    return all(cells_match(x, y, spec) for x, y in zip(g, a, strict=True))


def _rows_match(
    gold_rows: list[list[Cell]], agent_rows: list[list[Cell]], spec: CompareSpec
) -> bool:
    def same(g: list[Cell], a: list[Cell]) -> bool:
        return all(cells_match(x, y, spec) for x, y in zip(g, a, strict=True))

    if spec.ordered:
        return all(same(g, a) for g, a in zip(gold_rows, agent_rows, strict=True))
    buckets: dict[tuple[Hashable, ...], list[list[Cell]]] = {}
    for a in agent_rows:
        buckets.setdefault(_row_key(a), []).append(a)
    for g in gold_rows:
        candidates = buckets.get(_row_key(g), [])
        for i, a in enumerate(candidates):
            if same(g, a):
                del candidates[i]
                break
        else:
            return False
    return True


def _required_gold_columns(gold_columns: list[str], spec: CompareSpec) -> list[int]:
    if spec.gold_columns:
        wanted = {n.casefold() for n in spec.gold_columns}
        picked = [i for i, n in enumerate(gold_columns) if n.casefold() in wanted]
        if picked:
            return picked
    return list(range(len(gold_columns)))


def compare_results(
    agent_columns: Sequence[str],
    agent_rows: Sequence[Sequence[Any]],
    gold_columns: Sequence[str],
    gold_rows: Sequence[Sequence[Any]],
    spec: CompareSpec,
) -> Comparison:
    """Does the agent's result set contain the gold result set (see module docstring)?"""
    required = _required_gold_columns(list(gold_columns), spec)
    if len(agent_columns) < len(required):
        return Comparison(
            False, f"agent returned {len(agent_columns)} columns, gold needs {len(required)}"
        )
    if len(agent_rows) != len(gold_rows):
        return Comparison(False, f"{len(agent_rows)} rows, gold has {len(gold_rows)}")
    if not gold_rows:
        return Comparison(True)
    gold_cols = [[normalize(r[j]) for r in gold_rows] for j in required]
    agent_cols = [[normalize(r[i]) for r in agent_rows] for i in range(len(agent_columns))]
    candidates: list[list[int]] = []
    for gj, gcol in zip(required, gold_cols, strict=True):
        name = str(gold_columns[gj]).casefold()
        ok = [i for i, acol in enumerate(agent_cols) if _column_compatible(gcol, acol, spec)]
        ok.sort(key=lambda i: str(agent_columns[i]).casefold() != name)  # same name first
        if not ok:
            return Comparison(
                False, f"no agent column holds the values of gold column '{gold_columns[gj]}'"
            )
        candidates.append(ok)
    gold_rows_n = [list(t) for t in zip(*gold_cols, strict=True)]
    attempts = 0

    def assign(pos: int, used: tuple[int, ...]) -> bool:
        nonlocal attempts
        if pos == len(candidates):
            attempts += 1
            mapped = [list(t) for t in zip(*(agent_cols[i] for i in used), strict=True)]
            return _rows_match(gold_rows_n, mapped, spec)
        for i in candidates[pos]:
            if i in used:
                continue
            if attempts >= _MAX_ASSIGNMENTS:
                return False
            if assign(pos + 1, (*used, i)):
                return True
        return False

    if assign(0, ()):
        return Comparison(True)
    return Comparison(False, "columns match individually but no row-consistent mapping exists")
