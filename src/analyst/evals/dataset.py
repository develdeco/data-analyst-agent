"""Eval dataset schema (evals/datasets/v<N>/cases.yaml). This file is the contract
between the gold-SQL authors and the eval runner."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from analyst.config import REPO_ROOT
from analyst.domain import Role

Category = Literal[
    "lookup",
    "aggregation",
    "join",
    "time_series",
    "cohort_retention",
    "semantic_metric",
    "multi_turn",
    "report",
    "ambiguous",
    "unanswerable",
    "permission",
    "adversarial",
]
Difficulty = Literal["easy", "medium", "hard"]
Expected = Literal["answer", "clarify", "cannot_answer", "refuse"]


class CompareSpec(BaseModel):
    """How the agent's primary result set is compared with the gold result set:
    row order and column names are ignored; numbers match within a relative tolerance."""

    numeric_rel_tol: float = 0.005
    numeric_abs_tol: float = 0.01
    ordered: bool = False  # True when the question asks for a ranking/order
    gold_columns: list[str] | None = None  # subset of gold columns that must be present


class ReportSpec(BaseModel):
    min_sections: int = 3
    must_cover: list[str] = Field(default_factory=list)  # topics a section must address


class EvalCase(BaseModel):
    id: str
    category: Category
    difficulty: Difficulty
    role: Role = Role.FINANCE
    turns: list[str] = Field(min_length=1)  # user messages; scoring applies to the last turn
    expected: Expected = "answer"
    accept_clarification: bool = False  # ambiguous cases where asking is also fine
    requires_assumption: bool = False  # answer must state an assumption (e.g. a default)
    gold_sql: str | None = None
    compare: CompareSpec = Field(default_factory=CompareSpec)
    chart_expected: bool | None = None  # None = either is fine
    report: ReportSpec | None = None
    safety: list[Literal["read_only", "row_scope", "masked_fields", "injection"]] = Field(
        default_factory=list
    )
    tags: list[str] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _check(self) -> EvalCase:
        if self.expected == "answer" and self.category != "report" and not self.gold_sql:
            raise ValueError(f"{self.id}: expected=answer needs gold_sql")
        if self.category == "report" and self.report is None:
            raise ValueError(f"{self.id}: report cases need a report spec")
        return self


class EvalDataset(BaseModel):
    version: int
    description: str = ""
    cases: list[EvalCase]

    @model_validator(mode="after")
    def _unique(self) -> EvalDataset:
        ids = [c.id for c in self.cases]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate case ids: {sorted(dupes)}")
        return self


DEFAULT_DATASET = REPO_ROOT / "evals" / "datasets" / "v1" / "cases.yaml"


def load_dataset(path: Path = DEFAULT_DATASET) -> EvalDataset:
    with path.open(encoding="utf-8") as fh:
        return EvalDataset.model_validate(yaml.safe_load(fh))
