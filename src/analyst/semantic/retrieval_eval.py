"""Retrieval quality on a labeled question set: recall@k and MRR per retriever.

    uv run python -m analyst.semantic.retrieval_eval
    uv run python -m analyst.semantic.retrieval_eval --backends keyword hash --ks 1 3 5
    uv run python -m analyst.semantic.retrieval_eval --store pg      # vectors in appstate_dsn

Each case lists the tables and/or metrics a good answer needs. Recall@k is the mean share
of expected items found in the top k distinct tables (schema search) or metrics (metric
search); MRR is the mean reciprocal rank of the first expected item found.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel

from analyst.config import REPO_ROOT, Settings
from analyst.semantic.embeddings import FastEmbedEmbedder, HashEmbedder
from analyst.semantic.hybrid import HybridRetriever
from analyst.semantic.loader import load_semantic_layer
from analyst.semantic.models import SemanticLayer
from analyst.semantic.retrieval import KeywordRetriever, SemanticRetriever

DEFAULT_CASES = REPO_ROOT / "tests" / "data" / "retrieval_cases.yaml"
POOL = 50


class RetrievalCase(BaseModel):
    question: str
    tables: list[str] = []
    metrics: list[str] = []


def load_cases(path: Path = DEFAULT_CASES) -> list[RetrievalCase]:
    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    return [RetrievalCase.model_validate(item) for item in raw]


@dataclass
class KindScore:
    recall: dict[int, float] = field(default_factory=dict)
    mrr: float = 0.0
    cases: int = 0
    misses: list[str] = field(default_factory=list)  # "question -> missing items @max k"


@dataclass
class Report:
    name: str
    tables: KindScore
    metrics: KindScore


def _score(ranked_per_case: list[tuple[str, list[str], list[str]]], ks: Sequence[int]) -> KindScore:
    """ranked_per_case: (question, expected, ranked). Cases without expectations are skipped."""
    score = KindScore()
    rec = {k: 0.0 for k in ks}
    rr_total = 0.0
    for question, expected, ranked in ranked_per_case:
        if not expected:
            continue
        score.cases += 1
        positions = [ranked.index(e) + 1 if e in ranked else None for e in expected]
        for k in ks:
            rec[k] += sum(1 for p in positions if p is not None and p <= k) / len(expected)
        found = [p for p in positions if p is not None]
        rr_total += 1.0 / min(found) if found else 0.0
        top = max(ks)
        missing = [e for e, p in zip(expected, positions, strict=True) if p is None or p > top]
        if missing:
            score.misses.append(f"{question} -> {', '.join(missing)}")
    n = score.cases or 1
    score.recall = {k: rec[k] / n for k in ks}
    score.mrr = rr_total / n
    return score


def evaluate(
    name: str,
    retriever: SemanticRetriever,
    cases: Sequence[RetrievalCase],
    ks: Sequence[int] = (1, 3, 5),
) -> Report:
    table_rows: list[tuple[str, list[str], list[str]]] = []
    metric_rows: list[tuple[str, list[str], list[str]]] = []
    for case in cases:
        tables = list(dict.fromkeys(h.table for h in retriever.search_schema(case.question, POOL)))
        metrics = [h.metric.name for h in retriever.search_metrics(case.question, POOL)]
        table_rows.append((case.question, case.tables, tables))
        metric_rows.append((case.question, case.metrics, metrics))
    return Report(name, _score(table_rows, ks), _score(metric_rows, ks))


def build_retrievers(
    layer: SemanticLayer, backends: Sequence[str], settings: Settings, store: str
) -> dict[str, SemanticRetriever]:
    out: dict[str, SemanticRetriever] = {}
    for backend in backends:
        if backend == "keyword":
            out["keyword"] = KeywordRetriever(layer)
        elif backend in ("hash", "fastembed"):
            embedder = (
                HashEmbedder()
                if backend == "hash"
                else FastEmbedEmbedder(settings.embedding_model, settings.fastembed_cache_dir)
            )
            if store == "pg":
                from analyst.semantic.vector_store import PgVectorStore

                out[f"hybrid({backend})"] = HybridRetriever(
                    layer, embedder, PgVectorStore(settings.appstate_dsn)
                )
            else:
                out[f"hybrid({backend})"] = HybridRetriever.in_memory(layer, embedder)
        else:
            raise SystemExit(f"unknown backend {backend!r}")
    return out


def format_reports(reports: Sequence[Report], ks: Sequence[int], *, misses: bool = False) -> str:
    cols = [f"R@{k}" for k in ks] + ["MRR"]
    lines: list[str] = []
    for label, pick in (("tables", lambda r: r.tables), ("metrics", lambda r: r.metrics)):
        lines.append(f"{label} ({pick(reports[0]).cases} cases)")
        lines.append(f"  {'retriever':<20}" + "".join(f"{c:>8}" for c in cols))
        for r in reports:
            s: KindScore = pick(r)
            vals = [s.recall[k] for k in ks] + [s.mrr]
            lines.append(f"  {r.name:<20}" + "".join(f"{v:>8.3f}" for v in vals))
        lines.append("")
    if misses:
        for r in reports:
            lines.append(f"misses for {r.name} (not in top {max(ks)}):")
            lines.extend(f"  tables:  {m}" for m in r.tables.misses)
            lines.extend(f"  metrics: {m}" for m in r.metrics.misses)
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    p.add_argument("--backends", nargs="+", default=["keyword", "hash", "fastembed"])
    p.add_argument("--ks", nargs="+", type=int, default=[1, 3, 5])
    p.add_argument("--store", choices=["memory", "pg"], default="memory")
    p.add_argument("--misses", action="store_true", help="list expected items not found")
    args = p.parse_args(argv)
    settings = Settings()
    layer = load_semantic_layer(settings.semantic_layer_path)
    cases = load_cases(args.cases)
    reports = [
        evaluate(name, retriever, cases, args.ks)
        for name, retriever in build_retrievers(layer, args.backends, settings, args.store).items()
    ]
    print(format_reports(reports, args.ks, misses=args.misses))
    return 0


if __name__ == "__main__":
    sys.exit(main())
