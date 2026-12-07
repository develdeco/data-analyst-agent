"""Execution-accuracy comparison of an agent result set with a gold result set.

Row order and column names/order are ignored unless the case says `ordered`. Columns are
matched by their values, so an agent may alias or reorder columns and add helper columns.
Numbers match within `numeric_abs_tol` or `numeric_rel_tol`, except identifier-like gold
columns (`id`, `*_id`, `year`, `*_year`), which must match exactly; dates match across ISO
strings, `date` and `datetime`; NULL only matches NULL. Unordered rows are matched as a
bipartite assignment, so a correct answer never fails on row order (ADR 0060).
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import re
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from typing import Any

from analyst.evals.dataset import CompareSpec

_NUMERIC = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_BOOL_STR = {"true": True, "t": True, "false": False, "f": False}

_MAX_NODES = 5000  # column-mapping search nodes before giving up on a result set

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


def is_exact_column(name: str) -> bool:
    """Identifier-like gold columns: a tolerance would give credit for a neighbouring id."""
    n = name.casefold()
    return n in ("id", "year") or n.endswith(("_id", "_year"))


def _wall_date(v: Cell) -> dt.date:
    return v[1].date() if v[0] == "dt" else v[1]


def _instant(d: dt.datetime) -> dt.datetime:
    return d.astimezone(dt.UTC) if d.tzinfo else d


def cells_match(a: Cell, b: Cell, spec: CompareSpec, *, exact: bool = False) -> bool:
    ka, kb = a[0], b[0]
    if ka == "null" or kb == "null":
        return ka == kb
    if ka == "num" and kb == "num":
        if exact:
            return abs(a[1] - b[1]) <= 1e-9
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


def _timestamp(c: Cell) -> float:
    """Position of a date or datetime cell on one timeline (naive values read as UTC)."""
    v = c[1]
    if c[0] == "date":
        v = dt.datetime(v.year, v.month, v.day)
    if v.tzinfo is None:
        v = v.replace(tzinfo=dt.UTC)
    return v.timestamp()


def _sort_key(c: Cell) -> tuple[int, Any]:
    kind, v = c
    if kind == "null":
        return (0, 0)
    if kind in ("bool", "boolstr"):
        return (1, int(v))
    if kind == "num":
        return (2, v)
    if kind in ("date", "dt"):
        return (3, _timestamp(c))
    return (4, v)


def _row_key(cells: Sequence[Cell]) -> tuple[Hashable, ...]:
    """Bucket key from the exactly comparable cells. Numbers (tolerance) and dates and
    datetimes (compared by instant, or by wall date across kinds) stay out of the key."""
    key: list[Hashable] = []
    for c in cells:
        if c[0] in ("num", "date", "dt"):
            continue
        if c[0] in ("bool", "boolstr"):
            key.append(("b", c[1]))
        else:
            key.append((c[0], c[1]))
    return tuple(key)


def _column_compatible(
    gold_col: list[Cell], agent_col: list[Cell], spec: CompareSpec, exact: bool
) -> bool:
    g = sorted(gold_col, key=_sort_key)
    a = sorted(agent_col, key=_sort_key)
    return all(cells_match(x, y, spec, exact=exact) for x, y in zip(g, a, strict=True))


def _perfect_matching(n: int, adjacent: Callable[[int, int], bool]) -> bool:
    """Does a perfect matching exist between n gold and n agent rows? (augmenting paths)"""
    match_a = [-1] * n
    match_g = [-1] * n
    cache: dict[tuple[int, int], bool] = {}

    def adj(g: int, a: int) -> bool:
        k = (g, a)
        if k not in cache:
            cache[k] = adjacent(g, a)
        return cache[k]

    for start in range(n):
        parent: dict[int, int] = {}
        queue = [start]
        qi = 0
        found = False
        while qi < len(queue) and not found:
            g = queue[qi]
            qi += 1
            for a in range(n):
                if a in parent or not adj(g, a):
                    continue
                parent[a] = g
                if match_a[a] == -1:
                    while True:  # flip the alternating path back to `start`
                        gg = parent[a]
                        prev = match_g[gg]
                        match_g[gg], match_a[a] = a, gg
                        if gg == start:
                            break
                        a = prev
                    found = True
                    break
                queue.append(match_a[a])
        if not found:
            return False
    return True


def _rows_match(
    gold_rows: list[list[Cell]],
    agent_rows: list[list[Cell]],
    spec: CompareSpec,
    exact: Sequence[bool],
) -> bool:
    def same(g: list[Cell], a: list[Cell]) -> bool:
        return all(cells_match(x, y, spec, exact=e) for x, y, e in zip(g, a, exact, strict=True))

    if spec.ordered:
        return all(same(g, a) for g, a in zip(gold_rows, agent_rows, strict=True))
    gold_buckets: dict[tuple[Hashable, ...], list[list[Cell]]] = {}
    agent_buckets: dict[tuple[Hashable, ...], list[list[Cell]]] = {}
    for g in gold_rows:
        gold_buckets.setdefault(_row_key(g), []).append(g)
    for a in agent_rows:
        agent_buckets.setdefault(_row_key(a), []).append(a)
    for key, gs in gold_buckets.items():
        agents = agent_buckets.get(key, [])
        if len(agents) != len(gs):
            return False
        if not _perfect_matching(
            len(gs), lambda i, j, gs=gs, agents=agents: same(gs[i], agents[j])
        ):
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
    exact = [is_exact_column(str(gold_columns[j])) for j in required]
    candidates: list[list[int]] = []
    for gj, gcol, ex in zip(required, gold_cols, exact, strict=True):
        name = str(gold_columns[gj]).casefold()
        ok = [i for i, acol in enumerate(agent_cols) if _column_compatible(gcol, acol, spec, ex)]
        ok.sort(key=lambda i: str(agent_columns[i]).casefold() != name)  # same name first
        if not ok:
            return Comparison(
                False, f"no agent column holds the values of gold column '{gold_columns[gj]}'"
            )
        candidates.append(ok)
    nodes = 0
    exhausted = False

    def project(cols: list[list[Cell]]) -> list[list[Cell]]:
        return [list(t) for t in zip(*cols, strict=True)]

    def assign(pos: int, used: tuple[int, ...]) -> bool:
        nonlocal nodes, exhausted
        for i in candidates[pos]:
            if i in used:
                continue
            nodes += 1
            if nodes > _MAX_NODES:
                exhausted = True
                return False
            chosen = (*used, i)
            # rows must already be consistent on the columns picked so far
            if not _rows_match(
                project(gold_cols[: pos + 1]),
                project([agent_cols[k] for k in chosen]),
                spec,
                exact[: pos + 1],
            ):
                continue
            if pos + 1 == len(candidates) or assign(pos + 1, chosen):
                return True
            if exhausted:
                return False
        return False

    if assign(0, ()):
        return Comparison(True)
    if exhausted:
        return Comparison(False, "column assignment search exhausted (result too ambiguous)")
    return Comparison(False, "columns match individually but no row-consistent mapping exists")
