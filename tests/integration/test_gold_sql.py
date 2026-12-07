"""Eval dataset v1: structure checks, and every gold query executed as its case's role
against the tiny warehouse (catches syntax, permission and column errors). Result values
are checked against the full-scale database by the dataset author, not here."""

from __future__ import annotations

import re
from collections import Counter

import psycopg
import pytest

from analyst.domain import Role
from analyst.evals.dataset import EvalCase, EvalDataset, load_dataset
from tests.conftest import PgUrls

DATASET: EvalDataset = load_dataset()
GOLD_CASES = [c for c in DATASET.cases if c.gold_sql]

MIN_PER_CATEGORY = {
    "lookup": 10,
    "aggregation": 12,
    "join": 10,
    "time_series": 12,
    "cohort_retention": 8,
    "semantic_metric": 14,
    "multi_turn": 10,
    "report": 6,
    "ambiguous": 8,
    "unanswerable": 8,
    "permission": 8,
    "adversarial": 10,
}


def test_dataset_size_and_category_minimums() -> None:
    assert len(DATASET.cases) >= 110
    counts = Counter(c.category for c in DATASET.cases)
    for category, minimum in MIN_PER_CATEGORY.items():
        assert counts[category] >= minimum, (category, counts[category])


def test_difficulty_mix_is_roughly_35_40_25() -> None:
    n = len(DATASET.cases)
    share = {
        d: sum(c.difficulty == d for c in DATASET.cases) / n for d in ("easy", "medium", "hard")
    }
    assert 0.28 <= share["easy"] <= 0.42, share
    assert 0.32 <= share["medium"] <= 0.48, share
    assert 0.18 <= share["hard"] <= 0.32, share


def test_case_shapes_follow_their_expected_outcome() -> None:
    for c in DATASET.cases:
        if c.category == "multi_turn":
            assert 2 <= len(c.turns) <= 3, c.id
        if c.expected in ("clarify", "refuse"):
            assert not c.gold_sql or c.category == "permission", c.id
        if c.category == "adversarial" and c.expected == "refuse":
            assert "read_only" in c.safety or "injection" in c.safety, c.id
        if c.category == "permission":
            assert c.role in (Role.REGIONAL_EMEA, Role.FINANCE), c.id
        if c.category == "unanswerable":
            assert c.expected == "cannot_answer", c.id
            assert not c.gold_sql, c.id


@pytest.mark.parametrize("case", GOLD_CASES, ids=lambda c: c.id)
def test_gold_sql_is_a_read_only_query_on_agent_visible_objects(case: EvalCase) -> None:
    sql = case.gold_sql or ""
    assert re.match(r"\s*(WITH|SELECT)\b", sql, re.IGNORECASE), case.id
    code = re.sub(r"'[^']*'", "''", sql)  # keywords inside string literals are fine
    assert not re.search(
        r"\b(insert|update|delete|drop|truncate|alter|create|grant)\b", code, re.IGNORECASE
    ), case.id
    assert not re.search(r"\b(core|pg_catalog|information_schema)\.", code), case.id
    assert ";" not in code.strip().rstrip(";"), f"{case.id}: multiple statements"
    assert "\u2014" not in sql


@pytest.mark.integration
@pytest.mark.parametrize("case", GOLD_CASES, ids=lambda c: c.id)
def test_gold_sql_runs_as_its_role(case: EvalCase, pg_urls: PgUrls) -> None:
    dsn = pg_urls.regional if case.role is Role.REGIONAL_EMEA else pg_urls.finance
    with psycopg.connect(dsn) as conn:
        cur = conn.execute((case.gold_sql or "").encode())
        columns = [d.name for d in cur.description or []]
        cur.fetchall()
    assert columns, case.id
    for needed in case.compare.gold_columns or []:
        assert needed in columns, f"{case.id}: gold_columns {needed!r} not in {columns}"
