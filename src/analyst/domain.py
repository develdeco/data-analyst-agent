"""Shared types that cross module boundaries (agent, warehouse, api, appstate, evals).

Changing anything here changes a contract: update every caller, its tests and the
`web/src/api/types.ts` mirror in the same change.
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import uuid
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

type JSONScalar = str | int | float | bool | None


class Role(StrEnum):
    """Demo roles. Each maps to its own SELECT-only Postgres login (see warehouse/sql)."""

    FINANCE = "finance"
    REGIONAL_EMEA = "regional_emea"


ROLE_DESCRIPTIONS: dict[Role, str] = {
    Role.FINANCE: "Finance analyst: sees every region; contact fields visible.",
    Role.REGIONAL_EMEA: (
        "Regional manager (EMEA): sees EMEA rows only; contact fields "
        "(emails, phone numbers, contact names) are masked."
    ),
}


def to_jsonable(value: Any) -> JSONScalar:
    """Convert a database value to a JSON-safe scalar used everywhere downstream."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, decimal.Decimal):
        f = float(value)
        return int(f) if value == value.to_integral_value() and abs(f) < 2**53 else f
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    return str(value)


class Column(BaseModel):
    name: str
    type: str


class QueryResult(BaseModel):
    """Rows returned by the warehouse, already JSON-safe."""

    columns: list[Column]
    rows: list[list[JSONScalar]]
    row_count: int
    truncated: bool = False
    duration_ms: float = 0.0


QueryStatus = Literal["ok", "rejected", "error"]


class QueryRecord(BaseModel):
    """One SQL attempt by the agent: what it asked for, what ran, what came back."""

    query_id: str
    attempt: int
    purpose: str = ""
    sql: str
    executed_sql: str | None = None
    status: QueryStatus
    error: str | None = None
    columns: list[Column] = Field(default_factory=list)
    rows: list[list[JSONScalar]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    duration_ms: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)


class ChartArtifact(BaseModel):
    chart_id: str
    query_id: str
    title: str = ""
    spec: dict[str, Any]
    valid: bool = True
    errors: list[str] = Field(default_factory=list)


class Verification(BaseModel):
    """Result of the numeric-faithfulness check on the written answer."""

    numbers_checked: int = 0
    unverified: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unverified


AnswerStatus = Literal["answered", "needs_clarification", "cannot_answer", "refused", "error"]


class Answer(BaseModel):
    status: AnswerStatus
    answer_markdown: str = ""
    assumptions: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)
    primary_query_id: str | None = None
    query_ids: list[str] = Field(default_factory=list)
    chart_ids: list[str] = Field(default_factory=list)
    verification: Verification = Field(default_factory=Verification)


class LLMUsage(BaseModel):
    model: str
    purpose: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0


RunKind = Literal["ask", "report"]


class RunSummary(BaseModel):
    """Everything the Review screen and the eval runner need about one run."""

    run_id: str
    thread_id: str
    kind: RunKind
    role: Role
    question: str
    status: AnswerStatus | Literal["running"]
    answer: Answer | None = None
    queries: list[QueryRecord] = Field(default_factory=list)
    charts: list[ChartArtifact] = Field(default_factory=list)
    usage: list[LLMUsage] = Field(default_factory=list)
    sql_attempts: int = 0
    failed_sql_attempts: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    trace_id: str | None = None
    trace_url: str | None = None
    agent_model: str = ""
    classifier_model: str = ""
    created_at: dt.datetime | None = None
