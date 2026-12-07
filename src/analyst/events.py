"""Events streamed from a run to the client over SSE (and recorded in run steps).

The web app mirrors these shapes in `web/src/api/types.ts`; keep both in sync.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, TypeAdapter

from analyst.domain import Answer, AnswerStatus, ChartArtifact, QueryRecord


class RunStarted(BaseModel):
    type: Literal["run_started"] = "run_started"
    run_id: str
    thread_id: str
    kind: Literal["ask", "report"]
    role: str


class Status(BaseModel):
    """Coarse progress: classifying, planning, retrieving, querying, verifying, writing."""

    type: Literal["status"] = "status"
    stage: str
    message: str = ""


class Narration(BaseModel):
    """Model text produced between tool calls (its visible reasoning about next steps)."""

    type: Literal["narration"] = "narration"
    text: str


class ToolCall(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    tool: str
    input: dict[str, Any] = Field(default_factory=dict)


class SqlExecuted(BaseModel):
    """A SQL attempt finished (ok, rejected by the validator, or failed in the database)."""

    type: Literal["sql"] = "sql"
    query: QueryRecord


class ChartReady(BaseModel):
    type: Literal["chart"] = "chart"
    chart: ChartArtifact


class Clarification(BaseModel):
    type: Literal["clarification"] = "clarification"
    question: str
    options: list[str] = Field(default_factory=list)


class AnswerReady(BaseModel):
    type: Literal["answer"] = "answer"
    answer: Answer


class ReportSection(BaseModel):
    type: Literal["report_section"] = "report_section"
    index: int
    title: str
    markdown: str
    chart_ids: list[str] = Field(default_factory=list)
    query_ids: list[str] = Field(default_factory=list)


class ReportReady(BaseModel):
    type: Literal["report"] = "report"
    report_id: str
    title: str
    markdown: str


class ErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    message: str


class RunFinished(BaseModel):
    type: Literal["run_finished"] = "run_finished"
    run_id: str
    status: AnswerStatus
    cost_usd: float
    latency_ms: float
    sql_attempts: int
    trace_url: str | None = None


Event = Annotated[
    RunStarted
    | Status
    | Narration
    | ToolCall
    | SqlExecuted
    | ChartReady
    | Clarification
    | AnswerReady
    | ReportSection
    | ReportReady
    | ErrorEvent
    | RunFinished,
    Field(discriminator="type"),
]

EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)
