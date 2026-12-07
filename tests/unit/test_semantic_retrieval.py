"""Hybrid retrieval over the semantic layer (offline hash embedder, in-memory vectors)."""

from __future__ import annotations

import numpy as np
import pytest

from analyst.config import REPO_ROOT, Settings
from analyst.semantic import KeywordRetriever, SemanticLayer, load_semantic_layer, text
from analyst.semantic.documents import build_documents, content_fingerprint, sql_tables
from analyst.semantic.embeddings import HashEmbedder, build_embedder
from analyst.semantic.hybrid import HybridRetriever
from analyst.semantic.retrieval_eval import evaluate, load_cases
from analyst.semantic.text import normalisation_version
from analyst.semantic.vector_store import InMemoryVectorStore


@pytest.fixture(scope="module")
def layer() -> SemanticLayer:
    return load_semantic_layer(REPO_ROOT / "semantic" / "semantic_layer.yaml")


@pytest.fixture(scope="module")
def retriever(layer: SemanticLayer) -> HybridRetriever:
    return HybridRetriever.in_memory(layer, HashEmbedder())


def test_documents_cover_every_layer_element(layer: SemanticLayer) -> None:
    docs = build_documents(layer).documents
    kinds = {k: [d for d in docs if d.kind == k] for k in {d.kind for d in docs}}
    assert len(kinds["table"]) == len(layer.tables)
    assert len(kinds["column"]) == sum(len(t.columns) for t in layer.tables)
    assert len(kinds["metric"]) == len(layer.metrics)
    assert len(kinds["dimension"]) == len(layer.dimensions)
    assert len(kinds["verified_query"]) == len(layer.verified_queries)
    assert len(kinds["ambiguous_term"]) == len(layer.ambiguous_terms)
    assert len({d.id for d in docs}) == len(docs)


def test_documents_map_back_to_what_they_support(layer: SemanticLayer) -> None:
    by_id = {d.id: d for d in build_documents(layer).documents}
    col = by_id["column:analytics.accounts.segment"]
    assert col.columns == (("analytics.accounts", "segment"),)
    assert "customer size" in col.text  # synonyms are part of the text
    mrr = by_id["metric:mrr"]
    assert mrr.metrics == ("mrr",)
    assert mrr.tables == ("analytics.subscriptions",)
    assert "run rate" in mrr.text
    revenue = by_id["ambiguous_term:revenue"]
    assert set(revenue.metrics) == {"mrr", "billings", "collections"}
    usage = by_id["ambiguous_term:usage"]
    assert ("analytics.daily_usage", "api_calls") in usage.columns
    verified = by_id["verified_query:1"]
    assert set(verified.tables) == {"analytics.subscriptions", "analytics.accounts"}


def test_sql_tables_excludes_ctes() -> None:
    sql = "WITH a AS (SELECT 1 FROM analytics.users) SELECT * FROM a JOIN analytics.plans p ON true"
    assert sorted(sql_tables(sql)) == ["analytics.plans", "analytics.users"]


def test_hash_embedder_is_deterministic_and_normalised() -> None:
    a, b = HashEmbedder(), HashEmbedder()
    v1 = a.embed_query("monthly recurring revenue")
    assert np.array_equal(v1, b.embed_query("monthly recurring revenue"))
    assert np.array_equal(v1, a.embed_documents(["monthly recurring revenue"])[0])
    assert v1.shape == (a.dim,)
    assert abs(float(np.linalg.norm(v1)) - 1.0) < 1e-5
    # related text is closer than unrelated text
    near = float(v1 @ a.embed_query("recurring revenue per month"))
    far = float(v1 @ a.embed_query("support ticket satisfaction"))
    assert near > far
    assert float(np.linalg.norm(a.embed_query(""))) == pytest.approx(1.0)


def test_hash_vectors_match_golden_values() -> None:
    """blake2b, not hash(): the vector for a word is the same in every process. If this fails
    the hash algorithm changed; bump the `hash-v1` label in HashEmbedder.model so stored
    vectors are rebuilt, then update the golden values."""
    v = HashEmbedder().embed_query("churn")
    nonzero = {int(i): round(float(v[i]), 4) for i in np.flatnonzero(v)}
    assert nonzero == {
        48: 0.2182,
        76: -0.2182,
        88: -0.2182,
        144: 0.2182,
        341: 0.8729,
        376: -0.2182,
    }


def test_hash_model_label_tracks_text_normalisation(monkeypatch: pytest.MonkeyPatch) -> None:
    before = normalisation_version()
    assert before in HashEmbedder.model
    monkeypatch.setattr(text, "STOPWORDS", text.STOPWORDS | {"extraword"})
    assert normalisation_version() != before


def test_fingerprint_changes_with_content_backend_and_model(layer: SemanticLayer) -> None:
    docs = build_documents(layer)
    base = content_fingerprint(docs, backend="hash", model="hash-v1")
    assert base == content_fingerprint(build_documents(layer), backend="hash", model="hash-v1")
    assert base != content_fingerprint(docs, backend="fastembed", model="hash-v1")
    assert base != content_fingerprint(docs, backend="hash", model="hash-v2")
    changed = layer.model_copy(deep=True)
    changed.metrics[0].synonyms.append("some brand new synonym")
    assert base != content_fingerprint(build_documents(changed), backend="hash", model="hash-v1")


def test_index_is_reused_when_nothing_changed(layer: SemanticLayer) -> None:
    store = InMemoryVectorStore()
    first = HybridRetriever(layer, HashEmbedder(), store)
    second = HybridRetriever(layer, HashEmbedder(), store)
    assert first.index_built is True
    assert second.index_built is False
    assert first.fingerprint == second.fingerprint


def test_metric_search_resolves_synonyms(retriever: HybridRetriever) -> None:
    assert retriever.search_metrics("annualized revenue")[0].metric.name == "arr"
    assert retriever.search_metrics("mrr bridge")[0].metric.name == "mrr_movements"
    assert retriever.search_metrics("NRR trailing twelve months")[0].metric.name == (
        "net_revenue_retention"
    )
    assert retriever.search_metrics("cash receipts by wire")[0].metric.name == "collections"


def test_ambiguous_revenue_surfaces_all_candidates(retriever: HybridRetriever) -> None:
    names = {h.metric.name for h in retriever.search_metrics("revenue", k=5)}
    assert {"mrr", "billings", "collections"} <= names


def test_schema_search_returns_tables_and_columns(retriever: HybridRetriever) -> None:
    hits = retriever.search_schema("what time zone is first response measured in tickets", k=8)
    assert hits
    assert hits[0].table == "analytics.support_tickets"
    assert any(h.column == "first_response_at" for h in hits)
    assert all(0.0 < h.score <= 1.0 for h in hits)
    for h in hits:
        assert h.description


def test_schema_hits_are_deduped_and_bounded(retriever: HybridRetriever) -> None:
    hits = retriever.search_schema("customer account segment region", k=10)
    keys = [(h.table, h.column) for h in hits]
    assert len(keys) == len(set(keys)) <= 10
    scores = [h.score for h in hits]
    assert scores == sorted(scores, reverse=True)
    per_table: dict[str, int] = {}
    for h in hits:
        if h.column:
            per_table[h.table] = per_table.get(h.table, 0) + 1
    assert max(per_table.values()) <= 4


def test_blank_and_unmatched_queries_do_not_crash(retriever: HybridRetriever) -> None:
    assert retriever.search_schema("   ") == []
    assert retriever.search_metrics("") == []
    assert isinstance(retriever.search_schema("zzzqqq xyzzy"), list)


def test_k_limits_results(retriever: HybridRetriever) -> None:
    assert len(retriever.search_metrics("revenue", k=2)) == 2
    assert len(retriever.search_schema("revenue", k=3)) == 3


def test_synonym_expansion_can_be_disabled(layer: SemanticLayer) -> None:
    on = HybridRetriever.in_memory(layer, HashEmbedder())
    off = HybridRetriever.in_memory(layer, HashEmbedder(), synonym_expansion=False)
    assert off._query_terms("NDR") == ["ndr"]
    assert len(on._query_terms("NDR")) > 1
    # "logos" is a synonym of active_accounts; only the expanded query leads with it.
    assert on.search_metrics("logos")[0].metric.name == "active_accounts"
    assert off.search_metrics("logos")[0].metric.name != "active_accounts"
    assert off.search_metrics("run rate")  # still works through the document text


def test_inactive_accounts_is_not_a_synonym_of_the_active_metric(layer: SemanticLayer) -> None:
    metric = layer.metric("product_active_accounts")
    assert metric is not None
    assert not any("inactive" in s.lower() for s in metric.synonyms)
    assert "complement" in metric.description


# Synonyms must not echo a question's distinctive wording from tests/data/retrieval_cases.yaml
# (ADR 0020): an echo makes the quality floor measure the copy. These known echoes stay out.
REMOVED_ECHOES = {
    "logos lost",
    "accounts that cancelled",
    "revenue retention",
    "upgrades",
    "downgrades",
    "upsell",
    "how much we bill",
    "average revenue per customer",
}


def test_removed_echo_synonyms_stay_removed(layer: SemanticLayer) -> None:
    present = {s.lower() for m in layer.metrics for s in m.synonyms}
    assert not present & REMOVED_ECHOES


def test_hash_backend_retrieval_quality_floor(layer: SemanticLayer) -> None:
    cases = load_cases()
    assert len(cases) >= 40
    hybrid = evaluate("hybrid(hash)", HybridRetriever.in_memory(layer, HashEmbedder()), cases)
    keyword = evaluate("keyword", KeywordRetriever(layer), cases)
    # Measured on 2026-12-07: tables R@5 0.991 MRR 0.859; metrics R@5 0.914 MRR 0.788.
    assert hybrid.tables.recall[5] >= 0.95
    assert hybrid.tables.mrr >= 0.85
    assert hybrid.metrics.recall[5] >= 0.90
    assert hybrid.metrics.mrr >= 0.77
    assert hybrid.tables.mrr > keyword.tables.mrr
    assert hybrid.metrics.mrr > keyword.metrics.mrr


def test_cases_only_name_real_tables_and_metrics(layer: SemanticLayer) -> None:
    for case in load_cases():
        for t in case.tables:
            assert layer.table(t) is not None, case.question
        for m in case.metrics:
            assert layer.metric(m) is not None, case.question


def test_build_embedder_hash_backend() -> None:
    assert isinstance(build_embedder(Settings(embedding_backend="hash")), HashEmbedder)
