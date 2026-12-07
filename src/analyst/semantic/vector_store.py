"""Vector storage for the semantic index: pgvector in the app-state database, plus an
in-memory twin with identical ranking semantics (unit tests and offline evaluation)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any, Protocol

import numpy as np
import psycopg
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

from analyst.semantic.embeddings import Vector

log = logging.getLogger(__name__)

# One process builds an index at a time; others wait on this lock, then find it complete.
_LOCK_KEY = 0x53454D49  # "SEMI"
_KEEP_FINGERPRINTS = 4

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS semantic_index_meta (
        fingerprint text PRIMARY KEY,
        backend     text NOT NULL,
        model       text NOT NULL,
        dim         integer NOT NULL,
        doc_count   integer NOT NULL,
        created_at  timestamptz NOT NULL DEFAULT now()
    )
    """,
    # Pruning orders by last use, so an index a running process still serves is never the
    # oldest. Added separately so databases created before this column keep working.
    "ALTER TABLE semantic_index_meta"
    " ADD COLUMN IF NOT EXISTS last_used_at timestamptz NOT NULL DEFAULT now()",
    """
    CREATE TABLE IF NOT EXISTS semantic_index_docs (
        fingerprint text NOT NULL REFERENCES semantic_index_meta (fingerprint) ON DELETE CASCADE,
        doc_id      text NOT NULL,
        content     text NOT NULL,
        embedding   vector NOT NULL,
        PRIMARY KEY (fingerprint, doc_id)
    )
    """,
)

EmbedFn = Callable[[list[str]], list[Vector]]


class VectorStore(Protocol):
    def ensure_index(
        self,
        fingerprint: str,
        items: Sequence[tuple[str, str]],
        embed: EmbedFn,
        *,
        backend: str,
        model: str,
        dim: int,
    ) -> bool:
        """Make sure the index for `fingerprint` exists; embed only when it does not.
        Returns True when this call built it."""
        ...

    def search(self, fingerprint: str, query: Vector, limit: int) -> list[tuple[str, float]]:
        """(doc_id, cosine similarity), best first."""
        ...

    def close(self) -> None: ...


class InMemoryVectorStore:
    def __init__(self) -> None:
        self._indexes: dict[str, tuple[list[str], np.ndarray[Any, Any]]] = {}

    def ensure_index(
        self,
        fingerprint: str,
        items: Sequence[tuple[str, str]],
        embed: EmbedFn,
        *,
        backend: str,
        model: str,
        dim: int,
    ) -> bool:
        if fingerprint in self._indexes:
            return False
        vectors = embed([text for _, text in items])
        self._indexes[fingerprint] = ([i for i, _ in items], np.vstack(vectors))
        return True

    def search(self, fingerprint: str, query: Vector, limit: int) -> list[tuple[str, float]]:
        ids, matrix = self._indexes[fingerprint]
        q = query / (float(np.linalg.norm(query)) or 1.0)
        norms = np.linalg.norm(matrix, axis=1)
        norms[norms == 0] = 1.0
        sims = (matrix @ q) / norms
        order = np.argsort(-sims, kind="stable")[:limit]
        return [(ids[int(i)], float(sims[i])) for i in order]

    def close(self) -> None:
        self._indexes.clear()


class PgVectorStore:
    """pgvector tables `semantic_index_meta` / `semantic_index_docs`, created idempotently.

    The index is keyed by a fingerprint of (layer content, embedding backend, model); a
    changed fingerprint builds a new index, an unchanged one is reused as-is. A session
    advisory lock serialises builders, so two processes starting together embed once.
    """

    def __init__(self, dsn: str, *, pool_size: int = 4) -> None:
        self._dsn = dsn
        self._pool_size = pool_size
        self._pool: ConnectionPool[Any] | None = None
        # What this process indexed last, so a pruned index can be rebuilt on demand.
        self._built: dict[str, tuple[Sequence[tuple[str, str]], EmbedFn, str, str, int]] = {}

    def ensure_index(
        self,
        fingerprint: str,
        items: Sequence[tuple[str, str]],
        embed: EmbedFn,
        *,
        backend: str,
        model: str,
        dim: int,
    ) -> bool:
        self._built[fingerprint] = (items, embed, backend, model, dim)
        built = False
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            conn.execute("SELECT pg_advisory_lock(%s)", (_LOCK_KEY,))
            try:
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
                register_vector(conn)
                for ddl in _DDL:
                    conn.execute(ddl)  # type: ignore[arg-type]
                row = conn.execute(
                    "SELECT 1 FROM semantic_index_meta WHERE fingerprint = %s", (fingerprint,)
                ).fetchone()
                if row is not None:
                    conn.execute(
                        "UPDATE semantic_index_meta SET last_used_at = now()"
                        " WHERE fingerprint = %s",
                        (fingerprint,),
                    )
                else:
                    vectors = embed([text for _, text in items])
                    with conn.transaction():
                        conn.execute(
                            "INSERT INTO semantic_index_meta"
                            " (fingerprint, backend, model, dim, doc_count)"
                            " VALUES (%s, %s, %s, %s, %s)",
                            (fingerprint, backend, model, dim, len(items)),
                        )
                        with conn.cursor() as cur:
                            cur.executemany(
                                "INSERT INTO semantic_index_docs"
                                " (fingerprint, doc_id, content, embedding)"
                                " VALUES (%s, %s, %s, %s)",
                                [
                                    (fingerprint, doc_id, text, vec)
                                    for (doc_id, text), vec in zip(items, vectors, strict=True)
                                ],
                            )
                        conn.execute(
                            "DELETE FROM semantic_index_meta WHERE fingerprint NOT IN ("
                            " SELECT fingerprint FROM semantic_index_meta"
                            " ORDER BY last_used_at DESC, fingerprint LIMIT %s)",
                            (_KEEP_FINGERPRINTS,),
                        )
                    built = True
                    log.info("built semantic index %s (%d documents)", fingerprint, len(items))
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,))
        self._open_pool()
        return built

    def _open_pool(self) -> None:
        if self._pool is None:
            pool: ConnectionPool[Any] = ConnectionPool(
                self._dsn,
                min_size=1,
                max_size=self._pool_size,
                configure=register_vector,
                open=False,
            )
            pool.open(wait=True, timeout=30)
            self._pool = pool

    def search(self, fingerprint: str, query: Vector, limit: int) -> list[tuple[str, float]]:
        if self._pool is None:
            raise RuntimeError("ensure_index must run before search")
        rows = self._query(fingerprint, query, limit)
        if not rows and fingerprint in self._built:
            # An index always holds documents, so no rows means another process pruned it
            # (newer layer versions were built after this one started). Rebuild instead of
            # silently serving lexical-only results.
            log.warning("semantic index %s was pruned; rebuilding it", fingerprint)
            items, embed, backend, model, dim = self._built[fingerprint]
            self.ensure_index(fingerprint, items, embed, backend=backend, model=model, dim=dim)
            rows = self._query(fingerprint, query, limit)
        return [(str(r[0]), float(r[1])) for r in rows]

    def _query(self, fingerprint: str, query: Vector, limit: int) -> list[tuple[Any, ...]]:
        assert self._pool is not None
        with self._pool.connection() as conn:
            return conn.execute(
                "SELECT doc_id, 1 - (embedding <=> %s) AS similarity"
                " FROM semantic_index_docs WHERE fingerprint = %s"
                " ORDER BY embedding <=> %s, doc_id LIMIT %s",
                (query, fingerprint, query, limit),
            ).fetchall()

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None
