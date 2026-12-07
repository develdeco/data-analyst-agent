"""Semantic layer against real Postgres: templates execute as finance, and the pgvector index
is built once, reused, rebuilt on change and safe under concurrent startup."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import numpy as np
import psycopg
import pytest

from analyst.config import Settings
from analyst.container import build_retriever
from analyst.domain import Role
from analyst.semantic import SemanticLayer, load_semantic_layer
from analyst.semantic.embeddings import HashEmbedder
from analyst.semantic.hybrid import HybridRetriever
from analyst.semantic.templates import render_template
from analyst.semantic.vector_store import PgVectorStore
from analyst.sqlsafety.executor import GuardedExecutor
from analyst.sqlsafety.validator import SqlPolicy
from analyst.warehouse.postgres import PostgresWarehouse
from tests.conftest import PgUrls

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def layer() -> SemanticLayer:
    return load_semantic_layer(Settings().semantic_layer_path)


@pytest.fixture(scope="module")
def finance(pg_urls: PgUrls) -> Iterator[GuardedExecutor]:
    warehouse = PostgresWarehouse({Role.FINANCE: pg_urls.finance}, pool_size=2)
    yield GuardedExecutor(warehouse, role=Role.FINANCE, policy=SqlPolicy(), timeout_ms=30_000)
    warehouse.close()


def test_every_metric_template_and_verified_query_runs_as_finance(
    layer: SemanticLayer, finance: GuardedExecutor
) -> None:
    ran = 0
    for m in layer.metrics:
        for label, sql in ((m.name, m.sql), (f"{m.name} series", m.series_sql)):
            if sql is None:
                continue
            _, result = finance.run(render_template(sql))
            assert result.columns, label
            ran += 1
    for v in layer.verified_queries:
        _, result = finance.run(v.sql)
        assert result.columns, v.question
        ran += 1
    assert ran >= len(layer.metrics) + len(layer.verified_queries)


def test_core_metrics_return_numbers_on_the_tiny_warehouse(
    layer: SemanticLayer, finance: GuardedExecutor
) -> None:
    for name in ("mrr", "arr", "active_accounts", "billings"):
        metric = layer.metric(name)
        assert metric is not None
        _, result = finance.run(render_template(metric.sql))
        assert result.rows, name
        assert result.rows[0][0] is not None, name


@pytest.fixture
def clean_index(pg_urls: PgUrls) -> str:
    with psycopg.connect(pg_urls.appstate, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS semantic_index_docs")
        conn.execute("DROP TABLE IF EXISTS semantic_index_meta")
    return pg_urls.appstate


def counts(dsn: str) -> tuple[int, int]:
    with psycopg.connect(dsn) as conn:
        metas = conn.execute("SELECT count(*) FROM semantic_index_meta").fetchone()
        docs = conn.execute("SELECT count(*) FROM semantic_index_docs").fetchone()
    assert metas is not None
    assert docs is not None
    return int(metas[0]), int(docs[0])


def test_index_is_built_once_and_reused(layer: SemanticLayer, clean_index: str) -> None:
    first = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
    second = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
    try:
        assert first.index_built
        assert not second.index_built
        metas, docs = counts(clean_index)
        assert metas == 1
        assert docs == len(first._docs)
    finally:
        first.close()
        second.close()


def test_pgvector_ranking_matches_the_in_memory_twin(
    layer: SemanticLayer, clean_index: str
) -> None:
    pg = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
    memory = HybridRetriever.in_memory(layer, HashEmbedder())
    try:
        for q in ("logos we lost", "how much did we bill", "tickets answered slowly"):
            assert [(h.table, h.column) for h in pg.search_schema(q)] == [
                (h.table, h.column) for h in memory.search_schema(q)
            ]
            assert [h.metric.name for h in pg.search_metrics(q)] == [
                h.metric.name for h in memory.search_metrics(q)
            ]
    finally:
        pg.close()


def test_changed_layer_or_backend_builds_a_new_index(
    layer: SemanticLayer, clean_index: str
) -> None:
    base = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
    changed = layer.model_copy(deep=True)
    changed.metrics[0].synonyms.append("a brand new synonym")
    edited = HybridRetriever(changed, HashEmbedder(), PgVectorStore(clean_index))
    try:
        assert edited.index_built
        assert edited.fingerprint != base.fingerprint
        assert counts(clean_index)[0] == 2
        # the unchanged layer still finds its own index
        again = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
        assert not again.index_built
        again.close()
    finally:
        base.close()
        edited.close()


class SlowEmbedder(HashEmbedder):
    """Makes the build window wide enough for concurrent starters to overlap."""

    def embed_documents(self, texts):  # type: ignore[no-untyped-def]
        import time

        time.sleep(0.6)
        return super().embed_documents(texts)


def test_concurrent_startup_builds_the_index_once(layer: SemanticLayer, clean_index: str) -> None:
    built: list[bool] = []
    errors: list[BaseException] = []
    retrievers: list[HybridRetriever] = []
    barrier = threading.Barrier(4)

    def start() -> None:
        try:
            barrier.wait()
            r = HybridRetriever(layer, SlowEmbedder(), PgVectorStore(clean_index))
            retrievers.append(r)
            built.append(r.index_built)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    try:
        assert not errors, errors
        assert sorted(built) == [False, False, False, True]
        metas, docs = counts(clean_index)
        assert metas == 1
        assert docs == len(retrievers[0]._docs)
    finally:
        for r in retrievers:
            r.close()


def test_stored_vectors_are_the_embedder_output(layer: SemanticLayer, clean_index: str) -> None:
    retriever = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
    try:
        with psycopg.connect(clean_index) as conn:
            from pgvector.psycopg import register_vector

            register_vector(conn)
            row = conn.execute(
                "SELECT content, embedding FROM semantic_index_docs WHERE doc_id = %s",
                ("metric:mrr",),
            ).fetchone()
        assert row is not None
        expected = HashEmbedder().embed_documents([row[0]])[0]
        assert np.allclose(row[1].to_numpy(), expected, atol=1e-6)
    finally:
        retriever.close()


def test_build_retriever_returns_hybrid_when_the_stack_is_up(
    pg_urls: PgUrls, layer: SemanticLayer, clean_index: str
) -> None:
    settings = Settings(embedding_backend="hash", appstate_dsn=pg_urls.appstate)
    retriever = build_retriever(settings, layer)
    assert isinstance(retriever, HybridRetriever)
    try:
        assert retriever.search_metrics("annualized revenue")[0].metric.name == "arr"
    finally:
        retriever.close()


class WiderHashEmbedder(HashEmbedder):
    """Same algorithm, different dimension: stands in for another model or backend."""

    def __init__(self) -> None:
        super().__init__(dim=128)


def test_different_embedder_builds_a_second_index(layer: SemanticLayer, clean_index: str) -> None:
    base = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
    other = HybridRetriever(layer, WiderHashEmbedder(), PgVectorStore(clean_index))
    try:
        assert other.index_built
        assert other.fingerprint != base.fingerprint
        assert counts(clean_index) == (2, 2 * len(base._docs))
    finally:
        base.close()
        other.close()


def _edited(layer: SemanticLayer, n: int) -> SemanticLayer:
    edited = layer.model_copy(deep=True)
    edited.metrics[0].synonyms.append(f"synthetic synonym {n}")
    return edited


def test_running_retriever_survives_newer_builds(layer: SemanticLayer, clean_index: str) -> None:
    """Another process builds more than the kept number of newer indexes; the one still
    serving queries must keep working (it is rebuilt, not silently lexical-only)."""
    running = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
    newer = [
        HybridRetriever(_edited(layer, n), HashEmbedder(), PgVectorStore(clean_index))
        for n in range(6)
    ]
    try:
        with psycopg.connect(clean_index) as conn:
            kept = conn.execute(
                "SELECT count(*) FROM semantic_index_meta WHERE fingerprint = %s",
                (running.fingerprint,),
            ).fetchone()
        assert kept is not None
        assert kept[0] == 0  # pruned: it was not used recently
        query = running._embedder.embed_query("logos we lost last month")
        assert running._store.search(running.fingerprint, query, 5)  # rebuilt on demand
        assert counts(clean_index)[0] <= 4
    finally:
        running.close()
        for r in newer:
            r.close()


def test_reusing_an_index_marks_it_recently_used(layer: SemanticLayer, clean_index: str) -> None:
    old = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))
    others = [
        HybridRetriever(_edited(layer, n), HashEmbedder(), PgVectorStore(clean_index))
        for n in range(3)
    ]
    reused = HybridRetriever(layer, HashEmbedder(), PgVectorStore(clean_index))  # refreshes
    extra = HybridRetriever(_edited(layer, 99), HashEmbedder(), PgVectorStore(clean_index))
    try:
        assert not reused.index_built
        with psycopg.connect(clean_index) as conn:
            row = conn.execute(
                "SELECT count(*) FROM semantic_index_meta WHERE fingerprint = %s",
                (old.fingerprint,),
            ).fetchone()
        assert row is not None
        assert row[0] == 1  # kept: used more recently than the first synthetic builds
    finally:
        for r in (old, reused, extra, *others):
            r.close()
