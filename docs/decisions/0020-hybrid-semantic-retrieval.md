# 0020 - Hybrid retrieval over the semantic layer: vectors in pgvector, fused with BM25

Status: accepted (2026-12-07)

## Context
The keyword retriever matched tokens only, so indirect phrasing ("logos we lost", "how much did
we bill", "tickets answered slowly") missed the right tables and metrics. The agent's
`search_schema` and `search_metrics` tools are its only route from a business question to the
warehouse, so retrieval misses become wrong or refused answers.

## Decision
- **Documents**: one per table (with column names), column (table context, type, description,
  synonyms), metric (label, description, synonyms, dimensions, source tables), dimension,
  verified query and ambiguous term. Each document records the tables, columns and metrics it
  supports (metric and verified-query tables come from parsing their SQL with sqlglot).
  Rankings are computed over documents and projected onto `SchemaHit` / `MetricHit`; hits are
  deduped, every table with a column hit also gets a table hit, and at most 4 column hits per
  table are returned so one wide table cannot crowd out the rest.
- **Ranking**: reciprocal rank fusion (k=60) of cosine similarity and BM25 with a light stemmer,
  stopword removal and synonym expansion (a query containing a synonym phrase also searches the
  canonical name of the metric, column or dimension that owns it). Scores are scaled to (0, 1].
- **Embeddings**: fastembed with `settings.embedding_model` (BAAI/bge-small-en-v1.5, 384 d) and
  `settings.fastembed_cache_dir`, or the deterministic `hash` backend (blake2b feature hashing
  of stemmed words, bigrams and character trigrams) used by tests and offline runs.
- **Storage**: tables `semantic_index_meta` and `semantic_index_docs` in the app-state database
  (`vector` column without a fixed dimension; ~150 documents, so an exact scan beats an ANN
  index). The index is keyed by `sha256(document ids + texts + format version + backend +
  model + dim)`: it is rebuilt only when one of those changes, and the 4 most recent
  fingerprints are kept. Building runs under a session advisory lock, so concurrent starters
  embed once and the others find the finished index (meta and documents are committed in one
  transaction; meta present means complete). All access is sync psycopg (ADR 0004).
- **Fallback**: `build_retriever` returns `HybridRetriever` and falls back to `KeywordRetriever`
  with a logged warning if the embedding model or the database is unavailable. `Container.close`
  closes the retriever's pool.
- The `SemanticRetriever` protocol stays synchronous; `InMemoryVectorStore` has the same
  ranking semantics and backs unit tests and `retrieval_eval`.

## Measured quality
`uv run python -m analyst.semantic.retrieval_eval` over `tests/data/retrieval_cases.yaml`
(56 questions; 35 with expected metrics). Recall@k is the share of expected items in the top k
distinct tables or metrics; MRR is over the first expected item found.

Before tuning the YAML descriptions and synonyms:

| retriever | tables R@1 / R@5 / MRR | metrics R@1 / R@5 / MRR |
|---|---|---|
| keyword | 0.586 / 0.866 / 0.730 | 0.571 / 0.824 / 0.694 |
| hybrid(hash) | 0.711 / 0.955 / 0.863 | 0.595 / 0.900 / 0.739 |
| hybrid(fastembed) | 0.747 / 1.000 / 0.890 | 0.695 / 0.971 / 0.814 |

With the current YAML (synonyms and descriptions added where retrieval missed):

| retriever | tables R@1 / R@3 / R@5 / MRR | metrics R@1 / R@3 / R@5 / MRR |
|---|---|---|
| keyword | 0.586 / 0.798 / 0.866 / 0.727 | 0.643 / 0.771 / 0.867 / 0.745 |
| hybrid(hash) | 0.693 / 0.929 / 0.991 / 0.859 | 0.652 / 0.857 / 0.914 / 0.788 |
| hybrid(fastembed) | 0.747 / 0.929 / 1.000 / 0.891 | 0.738 / 0.914 / 0.971 / 0.851 |

A unit test pins floors for hybrid(hash) (tables R@5 >= 0.95, MRR >= 0.85; metrics R@5 >= 0.90,
MRR >= 0.77) and requires it to beat keyword on MRR. The unit tests never load fastembed. The
hash backend must be selected for every test that builds a container (`EMBEDDING_BACKEND=hash`
in the test environment); otherwise `build_retriever` loads fastembed and downloads the model
when the cache is empty, then falls back to keyword retrieval when offline.

## Consequences
- The tuning loop is the eval: change YAML, rerun, read the misses (`--misses`). The case set
  was written before tuning. Synonyms that copy a test question's wording are kept out (a unit
  test pins the known echoes), but common synonyms such as "run rate", "churn rate" and
  "paying customers" also appear in test questions, the set is small, and the YAML was tuned
  against it as well: treat the numbers as a regression guard, not an unbiased estimate.
- Remaining misses are genuinely indirect ("average revenue per customer by plan" does not
  surface `plans`; "recurring revenue lost to downgrades" ranks `mrr_movements` below 5 with
  fastembed). Fixing them is a YAML/description job, not a retrieval-code job.
- Editing any description or synonym changes the fingerprint and re-embeds ~150 short texts on
  the next start (about a second with hash, a few seconds with fastembed).
- Metric hits are never filtered by a score threshold: the tool always returns the closest k, and
  the agent judges relevance from the metric definitions.

## Index invalidation and pruning
- The hash model label includes a digest of the token pattern, stopword set and stemmer source
  (`text.normalisation_version`), so editing any of them re-embeds instead of leaving stale vectors.
- Index pruning keeps the 4 most recently *used* fingerprints (`last_used_at`, refreshed on every
  reuse). A running process whose index was pruned anyway rebuilds it on the next empty search
  rather than degrading to lexical-only results.
