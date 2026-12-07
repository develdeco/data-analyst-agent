"""Hybrid semantic retrieval: vector similarity fused with synonym-expanded BM25.

Documents (tables, columns, metrics, dimensions, verified queries, ambiguous terms) are
ranked once per query; the ranking is then projected onto `SchemaHit` or `MetricHit`
through each document's mapping back to the table, column or metric it supports.
"""

from __future__ import annotations

import logging
import math
from collections import Counter

from analyst.config import Settings
from analyst.semantic.documents import (
    Document,
    DocumentSet,
    build_documents,
    content_fingerprint,
)
from analyst.semantic.embeddings import Embedder, build_embedder
from analyst.semantic.models import SemanticLayer
from analyst.semantic.retrieval import MetricHit, SchemaHit
from analyst.semantic.text import terms
from analyst.semantic.vector_store import InMemoryVectorStore, PgVectorStore, VectorStore

log = logging.getLogger(__name__)

RRF_K = 60
CANDIDATES = 60  # per-ranker candidate depth before fusion
MAX_COLUMNS_PER_TABLE = 4


class Bm25:
    def __init__(self, docs: list[Document], *, k1: float = 1.2, b: float = 0.75) -> None:
        self._k1 = k1
        self._b = b
        self._tf = [Counter(terms(d.text)) for d in docs]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = (sum(self._len) / len(self._len)) if self._len else 1.0
        df: Counter[str] = Counter()
        for tf in self._tf:
            df.update(tf.keys())
        n = len(docs)
        self._idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def scores(self, query_terms: list[str]) -> list[float]:
        out = [0.0] * len(self._tf)
        for term, qtf in Counter(query_terms).items():
            idf = self._idf.get(term)
            if idf is None:
                continue
            for i, tf in enumerate(self._tf):
                f = tf.get(term, 0)
                if f:
                    norm = (
                        f
                        * (self._k1 + 1)
                        / (f + self._k1 * (1 - self._b + self._b * self._len[i] / self._avg))
                    )
                    out[i] += idf * norm * (1 + math.log(qtf))
        return out


def _contains(haystack: list[str], needle: tuple[str, ...]) -> bool:
    n = len(needle)
    return n > 0 and any(tuple(haystack[i : i + n]) == needle for i in range(len(haystack) - n + 1))


class HybridRetriever:
    """Implements `SemanticRetriever`. Build with `HybridRetriever.create` for pgvector."""

    def __init__(
        self,
        layer: SemanticLayer,
        embedder: Embedder,
        store: VectorStore,
        *,
        doc_set: DocumentSet | None = None,
        synonym_expansion: bool = True,
    ) -> None:
        self._layer = layer
        self._embedder = embedder
        self._store = store
        self._doc_set = doc_set or build_documents(layer)
        self._docs = self._doc_set.documents
        self._by_id = {d.id: d for d in self._docs}
        self._bm25 = Bm25(self._docs)
        self._rules = [
            (tuple(terms(r.phrase)), terms(r.expansion)) for r in self._doc_set.synonym_rules
        ]
        self._expand = synonym_expansion
        self.fingerprint = content_fingerprint(
            self._doc_set, backend=embedder.backend, model=f"{embedder.model}/{embedder.dim}"
        )
        self.index_built = store.ensure_index(
            self.fingerprint,
            [(d.id, d.text) for d in self._docs],
            lambda texts: embedder.embed_documents(texts),
            backend=embedder.backend,
            model=embedder.model,
            dim=embedder.dim,
        )

    @classmethod
    def create(cls, settings: Settings, layer: SemanticLayer) -> HybridRetriever:
        """Embedder from settings, vectors in the app-state database. Raises on failure."""
        embedder = build_embedder(settings)
        store = PgVectorStore(settings.appstate_dsn)
        try:
            return cls(layer, embedder, store)
        except Exception:
            store.close()
            raise

    @classmethod
    def in_memory(
        cls, layer: SemanticLayer, embedder: Embedder, *, synonym_expansion: bool = True
    ) -> HybridRetriever:
        return cls(layer, embedder, InMemoryVectorStore(), synonym_expansion=synonym_expansion)

    def close(self) -> None:
        self._store.close()

    # -- ranking ------------------------------------------------------------

    def _query_terms(self, query: str) -> list[str]:
        q = terms(query)
        if not self._expand:
            return q
        extra: list[str] = []
        for phrase, expansion in self._rules:
            if _contains(q, phrase):
                extra.extend(expansion)
        return q + extra

    def rank_documents(self, query: str) -> list[tuple[Document, float]]:
        """Fused ranking, best first; scores are scaled to (0, 1]."""
        if not query.strip():
            return []
        vec = self._embedder.embed_query(query)
        vector_ranked = [
            doc_id
            for doc_id, _ in self._store.search(self.fingerprint, vec, CANDIDATES)
            if doc_id in self._by_id
        ]
        lex = self._bm25.scores(self._query_terms(query))
        lex_ranked = [
            self._docs[i].id
            for i in sorted(range(len(lex)), key=lambda i: (-lex[i], i))[:CANDIDATES]
            if lex[i] > 0
        ]
        fused: dict[str, float] = {}
        for ranking in (vector_ranked, lex_ranked):
            for rank, doc_id in enumerate(ranking, start=1):
                fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (RRF_K + rank)
        top = 2.0 / (RRF_K + 1)
        ordered = sorted(fused.items(), key=lambda kv: (-kv[1], kv[0]))
        return [(self._by_id[doc_id], score / top) for doc_id, score in ordered]

    # -- SemanticRetriever ----------------------------------------------------

    def search_schema(self, query: str, k: int = 8) -> list[SchemaHit]:
        best: dict[tuple[str, str | None], float] = {}

        def offer(key: tuple[str, str | None], score: float) -> None:
            if score > best.get(key, 0.0):
                best[key] = score

        for doc, score in self.rank_documents(query):
            for table in doc.tables:
                offer((table, None), score)
            for table, column in doc.columns:
                offer((table, column), score)
        # Every table that has a column hit also appears as a table hit (slightly lower).
        for (table, column), score in list(best.items()):
            if column is not None:
                offer((table, None), score * 0.95)
        hits: list[SchemaHit] = []
        per_table: Counter[str] = Counter()
        for (table, column), score in sorted(
            best.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1] or "")
        ):
            if column is not None:
                if per_table[table] >= MAX_COLUMNS_PER_TABLE:
                    continue
                per_table[table] += 1
            hits.append(self._schema_hit(table, column, score))
        return hits[:k]

    def _schema_hit(self, table: str, column: str | None, score: float) -> SchemaHit:
        t = self._layer.table(table)
        description = ""
        if t is not None:
            if column is None:
                description = t.description
            else:
                c = t.column(column)
                description = c.description if c is not None else ""
        return SchemaHit(table=table, column=column, description=description, score=round(score, 4))

    def search_metrics(self, query: str, k: int = 5) -> list[MetricHit]:
        best: dict[str, float] = {}
        for doc, score in self.rank_documents(query):
            for name in doc.metrics:
                if score > best.get(name, 0.0):
                    best[name] = score
        out: list[MetricHit] = []
        for name, score in sorted(best.items(), key=lambda kv: (-kv[1], kv[0])):
            metric = self._layer.metric(name)
            if metric is not None:
                out.append(MetricHit(metric=metric, score=round(score, 4)))
        return out[:k]
