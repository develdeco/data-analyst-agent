"""Types of the report workflow: the plan the model writes, what each section produced,
and the document the exports render."""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import BaseModel

from analyst.domain import AnswerStatus, ChartArtifact, LLMUsage, QueryRecord, Verification

MIN_SECTIONS = 3
MAX_SECTIONS = 6


class SectionPlan(BaseModel):
    title: str
    goal: str
    questions: list[str]  # what the section must answer, in business terms
    metrics: list[str]  # semantic-layer metric names the section should use


class ReportPlan(BaseModel):
    title: str
    sections: list[SectionPlan]


class ReportSummary(BaseModel):
    summary_markdown: str


@dataclass
class SectionOutcome:
    """What one researched section hands back to the report."""

    index: int
    title: str
    status: AnswerStatus
    markdown: str
    chart_ids: list[str] = field(default_factory=list)
    query_ids: list[str] = field(default_factory=list)
    verification: Verification = field(default_factory=Verification)
    queries: list[QueryRecord] = field(default_factory=list)
    charts: list[ChartArtifact] = field(default_factory=list)
    usage: list[LLMUsage] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return self.status in ("error", "refused")


@dataclass
class SectionDoc:
    title: str
    markdown: str
    status: AnswerStatus = "answered"
    chart_ids: list[str] = field(default_factory=list)
    query_ids: list[str] = field(default_factory=list)


@dataclass
class ReportDocument:
    """Everything the Markdown and HTML exports need. Plain data, no model calls."""

    title: str
    brief: str
    summary_markdown: str
    sections: list[SectionDoc]
    charts: list[ChartArtifact]
    queries: list[QueryRecord]
    role: str = ""
    data_through: str = ""
    notes: list[str] = field(default_factory=list)  # notices shown under the summary
