"""Turn a semantic layer into retrievable documents.

Every document is mapped back to what it supports: tables, columns and/or metrics. The
retriever ranks documents, then projects the ranking onto `SchemaHit` / `MetricHit`.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from analyst.semantic.models import SemanticLayer
from analyst.semantic.templates import SAMPLE_PARAMS, render_template

DocKind = Literal["table", "column", "metric", "dimension", "verified_query", "ambiguous_term"]

# Bump when the text templates below change shape, so stored vectors are rebuilt.
DOCUMENT_FORMAT_VERSION = 1


@dataclass(frozen=True)
class Document:
    id: str
    kind: DocKind
    text: str
    tables: tuple[str, ...] = ()
    columns: tuple[tuple[str, str], ...] = ()  # (table, column)
    metrics: tuple[str, ...] = ()


@dataclass(frozen=True)
class SynonymRule:
    """When `phrase` occurs in a query, also search for `expansion` (the canonical name)."""

    phrase: str
    expansion: str


@dataclass(frozen=True)
class DocumentSet:
    documents: list[Document]
    synonym_rules: list[SynonymRule] = field(default_factory=list)

    def fingerprint_material(self) -> str:
        parts = [f"v{DOCUMENT_FORMAT_VERSION}"]
        for d in self.documents:
            parts.append(f"{d.id}\x1f{d.text}")
        return "\x1e".join(parts)


def content_fingerprint(doc_set: DocumentSet, *, backend: str, model: str) -> str:
    h = hashlib.sha256()
    h.update(doc_set.fingerprint_material().encode())
    h.update(f"\x1d{backend}\x1d{model}".encode())
    return h.hexdigest()[:32]


def sql_tables(sql: str) -> list[str]:
    """Schema-qualified real tables a SQL text reads (CTE names excluded)."""
    try:
        root = sqlglot.parse_one(sql, dialect="postgres")
    except SqlglotError:
        return []
    ctes = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    found: list[str] = []
    for t in root.find_all(exp.Table):
        if not t.name or (not t.db and t.name.lower() in ctes):
            continue
        name = f"{t.db}.{t.name}".lower() if t.db else t.name.lower()
        if name not in found:
            found.append(name)
    return found


_DIM_COLUMN = re.compile(r"\b((?:analytics|raw)\.\w+)\.(\w+)\b")


def _qualified_columns(expr: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(2)) for m in _DIM_COLUMN.finditer(expr)]


def _also_called(synonyms: list[str]) -> str:
    return f" Also called: {', '.join(synonyms)}." if synonyms else ""


def build_documents(layer: SemanticLayer) -> DocumentSet:
    docs: list[Document] = []
    rules: list[SynonymRule] = []
    known_tables = {t.name for t in layer.tables}

    for t in layer.tables:
        short = t.name.split(".", 1)[-1]
        cols = ", ".join(c.name for c in t.columns)
        text = f"Table {t.name} ({short.replace('_', ' ')}). {t.description} Grain: {t.grain}."
        text += f" Columns: {cols}."
        docs.append(Document(id=f"table:{t.name}", kind="table", text=text, tables=(t.name,)))
        for c in t.columns:
            ctext = (
                f"Column {c.name} of table {t.name} ({short.replace('_', ' ')}), {c.type}. "
                f"{c.description}{_also_called(c.synonyms)}"
            )
            docs.append(
                Document(
                    id=f"column:{t.name}.{c.name}",
                    kind="column",
                    text=ctext,
                    tables=(t.name,),
                    columns=((t.name, c.name),),
                )
            )
            rules.extend(SynonymRule(s, f"{c.name} {short}") for s in c.synonyms)

    for d in layer.dimensions:
        cols = [(t, c) for t, c in _qualified_columns(d.expr) if t in known_tables]
        tables = tuple(dict.fromkeys(t for t, _ in cols))
        text = f"Dimension {d.name}: {d.description}"
        if d.values:
            text += f" Values: {', '.join(d.values)}."
        text += _also_called(d.synonyms)
        if cols:
            text += f" Defined on {', '.join(f'{t}.{c}' for t, c in cols)}."
        docs.append(
            Document(
                id=f"dimension:{d.name}",
                kind="dimension",
                text=text,
                tables=tables,
                columns=tuple(cols),
            )
        )
        rules.extend(SynonymRule(s, d.name) for s in d.synonyms)

    for m in layer.metrics:
        try:
            tables = tuple(sql_tables(render_template(m.sql, SAMPLE_PARAMS)))
        except KeyError:
            tables = ()
        text = f"Metric {m.name}: {m.label}. {m.description}{_also_called(m.synonyms)}"
        if m.dimensions:
            text += f" Can be broken down by: {', '.join(m.dimensions)}."
        if tables:
            text += f" Computed from: {', '.join(tables)}."
        docs.append(
            Document(
                id=f"metric:{m.name}",
                kind="metric",
                text=text,
                tables=tables,
                metrics=(m.name,),
            )
        )
        rules.extend(SynonymRule(s, f"{m.name} {m.label}") for s in m.synonyms)

    for i, v in enumerate(layer.verified_queries):
        tables = tuple(sql_tables(v.sql))
        text = f"Example question: {v.question} Answered from: {', '.join(tables)}."
        docs.append(
            Document(id=f"verified_query:{i}", kind="verified_query", text=text, tables=tables)
        )

    metric_names = {m.name for m in layer.metrics}
    for a in layer.ambiguous_terms:
        metrics: list[str] = []
        tables_: list[str] = []
        columns: list[tuple[str, str]] = []
        for cand in a.candidates:
            if cand in metric_names:
                metrics.append(cand)
                metric = layer.metric(cand)
                if metric is not None:
                    tables_.extend(sql_tables(render_template(metric.sql, SAMPLE_PARAMS)))
            elif "." in cand:
                table, col = cand.rsplit(".", 1)
                full = table if "." in table else f"analytics.{table}"
                if full in known_tables:
                    columns.append((full, col))
                    tables_.append(full)
        text = (
            f"Ambiguous term '{a.term}': could mean {', '.join(a.candidates)}. "
            f"{a.note} Resolution: {a.resolution}."
        )
        docs.append(
            Document(
                id=f"ambiguous_term:{a.term}",
                kind="ambiguous_term",
                text=text,
                tables=tuple(dict.fromkeys(tables_)),
                columns=tuple(columns),
                metrics=tuple(metrics),
            )
        )

    return DocumentSet(documents=docs, synonym_rules=rules)
