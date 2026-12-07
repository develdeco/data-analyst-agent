"""Retrieval over the semantic layer, exposed to the agent as tools.

`SemanticRetriever` is the contract. `KeywordRetriever` is a dependency-free baseline
(token overlap); the vector implementation (pgvector + fastembed) implements the same
protocol.
"""

from __future__ import annotations

import re
from typing import Protocol

from pydantic import BaseModel

from analyst.semantic.models import MetricDef, SemanticLayer


class SchemaHit(BaseModel):
    table: str
    column: str | None = None
    description: str = ""
    score: float = 0.0


class MetricHit(BaseModel):
    metric: MetricDef
    score: float = 0.0


class SemanticRetriever(Protocol):
    def search_schema(self, query: str, k: int = 8) -> list[SchemaHit]: ...

    def search_metrics(self, query: str, k: int = 5) -> list[MetricHit]: ...


_TOKEN = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> set[str]:
    out = set()
    for tok in _TOKEN.findall(text.lower()):
        out.add(tok)
        if tok.endswith("s") and len(tok) > 3:
            out.add(tok[:-1])
    return out


class KeywordRetriever:
    def __init__(self, layer: SemanticLayer) -> None:
        self._layer = layer
        self._schema_docs: list[tuple[SchemaHit, set[str]]] = []
        for table in layer.tables:
            doc = f"{table.name} {table.description} {table.grain}"
            self._schema_docs.append(
                (SchemaHit(table=table.name, description=table.description), tokens(doc))
            )
            for col in table.columns:
                doc = f"{table.name} {col.name} {col.description} {' '.join(col.synonyms)}"
                hit = SchemaHit(table=table.name, column=col.name, description=col.description)
                self._schema_docs.append((hit, tokens(doc)))
        self._metric_docs = [
            (m, tokens(f"{m.name} {m.label} {m.description} {' '.join(m.synonyms)}"))
            for m in layer.metrics
        ]

    def search_schema(self, query: str, k: int = 8) -> list[SchemaHit]:
        q = tokens(query)
        scored = [
            hit.model_copy(update={"score": len(q & doc) / (len(q) or 1)})
            for hit, doc in self._schema_docs
        ]
        scored = [h for h in scored if h.score > 0]
        scored.sort(key=lambda h: (-h.score, h.table, h.column or ""))
        return scored[:k]

    def search_metrics(self, query: str, k: int = 5) -> list[MetricHit]:
        q = tokens(query)
        scored = [
            MetricHit(metric=m, score=len(q & doc) / (len(q) or 1)) for m, doc in self._metric_docs
        ]
        scored = [h for h in scored if h.score > 0]
        scored.sort(key=lambda h: (-h.score, h.metric.name))
        return scored[:k]
