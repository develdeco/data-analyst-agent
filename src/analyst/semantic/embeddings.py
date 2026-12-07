"""Embedding backends: fastembed (real model) and a deterministic offline hash backend."""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

from analyst.config import Settings
from analyst.semantic.text import normalisation_version, terms, words

Vector = NDArray[np.float32]

HASH_DIM = 384


class Embedder(Protocol):
    @property
    def backend(self) -> str: ...

    @property
    def model(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]: ...

    def embed_query(self, text: str) -> Vector: ...


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
    value = int.from_bytes(digest, "big")
    return value % dim, 1.0 if (value >> 40) & 1 else -1.0


class HashEmbedder:
    """Feature-hashing bag of stemmed words, word bigrams and character trigrams.

    Deterministic across processes and platforms (blake2b, not `hash()`), needs no model
    download, and still captures lexical and sub-word overlap. Tests and offline runs use it.
    """

    backend = "hash"
    # The label covers the text normalisation too: vectors are built from `terms`.
    model = f"hash-v1-{normalisation_version()}"

    def __init__(self, dim: int = HASH_DIM) -> None:
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def _embed(self, text: str) -> Vector:
        vec = np.zeros(self._dim, dtype=np.float32)
        stems = terms(text)
        for t in stems:
            i, s = _bucket(f"w:{t}", self._dim)
            vec[i] += s
        for a, b in itertools.pairwise(stems):
            i, s = _bucket(f"b:{a} {b}", self._dim)
            vec[i] += 0.5 * s
        for w in words(text):
            padded = f"^{w}$"
            for j in range(len(padded) - 2):
                i, s = _bucket(f"c:{padded[j : j + 3]}", self._dim)
                vec[i] += 0.25 * s
        norm = float(np.linalg.norm(vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return vec / norm

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> Vector:
        return self._embed(text)


class FastEmbedEmbedder:
    """fastembed ONNX model (default BAAI/bge-small-en-v1.5), loaded once per process."""

    backend = "fastembed"

    def __init__(self, model: str, cache_dir: Path) -> None:
        from fastembed import TextEmbedding

        cache_dir.mkdir(parents=True, exist_ok=True)
        self._model_name = model
        self._model = TextEmbedding(model, cache_dir=str(cache_dir))
        self._dim = int(self._model.embedding_size)

    @property
    def model(self) -> str:
        return self._model_name

    @property
    def dim(self) -> int:
        return self._dim

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        return [np.asarray(v, dtype=np.float32) for v in self._model.passage_embed(list(texts))]

    def embed_query(self, text: str) -> Vector:
        return np.asarray(next(iter(self._model.query_embed(text))), dtype=np.float32)


def build_embedder(settings: Settings) -> Embedder:
    """Raises if the backend cannot load (callers decide whether to fall back)."""
    if settings.embedding_backend == "hash":
        return HashEmbedder()
    return FastEmbedEmbedder(settings.embedding_model, settings.fastembed_cache_dir)
