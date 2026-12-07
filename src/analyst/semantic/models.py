"""Pydantic models for `semantic/semantic_layer.yaml`."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ColumnDef(BaseModel):
    name: str
    type: str
    description: str = ""
    synonyms: list[str] = Field(default_factory=list)
    sensitive: bool = False


class TableDef(BaseModel):
    name: str  # schema-qualified, e.g. analytics.accounts
    description: str = ""
    primary_key: list[str] = Field(default_factory=list)
    grain: str = ""
    columns: list[ColumnDef] = Field(default_factory=list)

    def column(self, name: str) -> ColumnDef | None:
        return next((c for c in self.columns if c.name == name), None)


class JoinDef(BaseModel):
    left: str  # schema.table.column
    right: str
    relationship: Literal["many_to_one", "one_to_one", "one_to_many", "many_to_many"]


class DimensionDef(BaseModel):
    name: str
    expr: str
    description: str = ""
    values: list[str] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)


class MetricDef(BaseModel):
    name: str
    label: str
    description: str
    synonyms: list[str] = Field(default_factory=list)
    unit: str = ""
    sql: str
    series_sql: str | None = None
    dimensions: list[str] = Field(default_factory=list)


class AmbiguousTerm(BaseModel):
    term: str
    candidates: list[str]
    resolution: Literal["clarify", "default"]
    default: str | None = None
    note: str = ""


class VerifiedQuery(BaseModel):
    question: str
    sql: str


class CalendarDef(BaseModel):
    current_date: str
    data_complete_through: str
    data_starts: str
    reporting_timezone: str
    week_starts_on: str = "monday"
    notes: str = ""


class CompanyDef(BaseModel):
    name: str
    description: str = ""


class SemanticLayer(BaseModel):
    version: int
    company: CompanyDef
    calendar: CalendarDef
    conventions: list[str] = Field(default_factory=list)
    tables: list[TableDef]
    joins: list[JoinDef] = Field(default_factory=list)
    dimensions: list[DimensionDef] = Field(default_factory=list)
    metrics: list[MetricDef] = Field(default_factory=list)
    ambiguous_terms: list[AmbiguousTerm] = Field(default_factory=list)
    verified_queries: list[VerifiedQuery] = Field(default_factory=list)

    def table(self, name: str) -> TableDef | None:
        wanted = name.lower() if "." in name else f"analytics.{name.lower()}"
        return next((t for t in self.tables if t.name == wanted), None)

    def metric(self, name: str) -> MetricDef | None:
        return next((m for m in self.metrics if m.name == name), None)

    def joins_for(self, table: str) -> list[JoinDef]:
        prefix = f"{table}."
        return [j for j in self.joins if j.left.startswith(prefix) or j.right.startswith(prefix)]

    def table_details(self, name: str) -> dict[str, object] | None:
        """Everything a `get_table_details` tool shows: columns (type, description, synonyms,
        sensitive flag), keys, grain and the joins touching the table."""
        table = self.table(name.strip())
        if table is None:
            return None
        return {
            **table.model_dump(),
            "joins": [j.model_dump() for j in self.joins_for(table.name)],
        }
