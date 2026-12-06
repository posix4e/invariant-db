"""Pluggable embedding providers and DuckDB upsert helpers."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Protocol

import duckdb
import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize

from invariant_miner.db import stage_update

# Matches the Stage 1 pilot where Leiden `min_similarity=0.78` was calibrated;
# recalibrate `min_similarity` if switching to a more anisotropic model like
# `BAAI/bge-small-en-v1.5`.
DEFAULT_FASTEMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


class EmbeddingProvider(Protocol):
    """Protocol for batch text embedding providers."""

    model_name: str

    def fit_embed(self, texts: list[str]) -> list[list[float]]:
        """Fit (if stateful) and embed `texts` into float vectors."""

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query string into the same vector space."""


def _pad_and_normalize(dense: np.ndarray, n_components: int) -> np.ndarray:
    """Zero-pad `dense` to `n_components` width and L2-normalize rows as float32."""
    if dense.shape[1] < n_components:
        pad = np.zeros((dense.shape[0], n_components - dense.shape[1]), dtype=np.float32)
        dense = np.hstack([dense, pad])
    return normalize(dense, norm="l2").astype(np.float32)


class LocalLSAEmbeddingProvider:
    """Deterministic local TF-IDF + TruncatedSVD dense embedding provider (no API key)."""

    def __init__(self, n_components: int = 128, random_state: int = 42) -> None:
        self.n_components = n_components
        self.random_state = random_state
        self.model_name = f"local-lsa-{n_components}"
        self._vectorizer = TfidfVectorizer(
            ngram_range=(1, 2),
            min_df=1,
            max_features=20_000,
            sublinear_tf=True,
        )
        self._svd: TruncatedSVD | None = None
        self._effective_dim = n_components

    def fit_embed(self, texts: list[str]) -> list[list[float]]:
        """Fit TF-IDF + SVD on `texts` and return L2-normalized vectors."""
        if not texts:
            return []
        tfidf = self._vectorizer.fit_transform(texts)
        n_features = tfidf.shape[1]
        n_samples = tfidf.shape[0]
        eff_dim = min(self.n_components, max(1, n_features - 1), max(1, n_samples - 1))
        self._effective_dim = eff_dim
        if eff_dim >= 2 and n_features > 2 and n_samples > 2:
            self._svd = TruncatedSVD(n_components=eff_dim, random_state=self.random_state)
            dense = self._svd.fit_transform(tfidf)
        else:
            self._svd = None
            dense = tfidf.toarray()[:, : max(1, min(self.n_components, n_features))]

        # Pad to consistent n_components width so FLOAT[D] HNSW projection works uniformly.
        normed = _pad_and_normalize(dense, self.n_components)
        return [row.tolist() for row in normed]

    def embed_query(self, text: str) -> list[float]:
        """Embed a query into the fitted LSA space."""
        tfidf = self._vectorizer.transform([text])
        if self._svd is not None:
            dense = self._svd.transform(tfidf)
        else:
            n_features = tfidf.shape[1]
            dense = tfidf.toarray()[:, : max(1, min(self.n_components, n_features))]
        normed = _pad_and_normalize(dense, self.n_components)
        return normed[0].tolist()


class FastEmbedProvider:
    """Frozen dense code/text embedding provider powered by fastembed (ONNX Runtime).

    Requires optional `[scale]` dependencies (`pip install -e "./miner[scale]"`).
    """

    def __init__(
        self,
        model_name: str = DEFAULT_FASTEMBED_MODEL,
        *,
        threads: int | None = None,
        batch_size: int = 64,
        parallel: int | None = None,
        cache_dir: str | Path | None = None,
    ) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise ImportError(
                "FastEmbedProvider requires optional [scale] dependencies. "
                'Install with: pip install -e "./miner[scale]"'
            ) from exc

        eff_threads = threads
        if parallel is not None and parallel > 1 and eff_threads is None:
            eff_threads = 1

        kwargs: dict[str, Any] = {}
        if eff_threads is not None and eff_threads > 0:
            kwargs["threads"] = eff_threads
        if cache_dir is not None:
            kwargs["cache_dir"] = str(cache_dir)

        self.model_name = model_name
        self.batch_size = max(1, int(batch_size))
        self.parallel = parallel if (parallel is not None and parallel > 0) else None
        self._embedder = TextEmbedding(model_name=model_name, **kwargs)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Embed `texts` into L2-normalized float vectors, deduplicating and length-sorting."""
        if not texts:
            return []
        unique_texts: list[str] = []
        idx_map: dict[str, int] = {}
        order: list[int] = []
        for text in texts:
            pos = idx_map.get(text)
            if pos is None:
                pos = len(unique_texts)
                idx_map[text] = pos
                unique_texts.append(text)
            order.append(pos)

        # Length-sorting keeps sequence padding tight inside each transformer batch.
        sorted_indices = sorted(range(len(unique_texts)), key=lambda i: len(unique_texts[i]))
        sorted_texts = [unique_texts[i] for i in sorted_indices]

        t0 = time.monotonic()
        total_unique = len(sorted_texts)
        sorted_vecs: list[np.ndarray] = []
        for vec in self._embedder.embed(
            sorted_texts,
            batch_size=self.batch_size,
            parallel=self.parallel,
        ):
            sorted_vecs.append(vec)
            done = len(sorted_vecs)
            if total_unique >= 10_000 and (done % 10_000 == 0 or done == total_unique):
                elapsed = time.monotonic() - t0
                rate = done / max(elapsed, 1e-6)
                print(
                    f"[embed] {done}/{total_unique} unique cards ({rate:.1f}/s, {elapsed:.1f}s)",
                    file=sys.stderr,
                )

        raw_ordered: list[np.ndarray | None] = [None] * total_unique
        for orig_pos, vec in zip(sorted_indices, sorted_vecs, strict=True):
            raw_ordered[orig_pos] = vec
        raw = np.asarray(raw_ordered, dtype=np.float32)
        normed = normalize(raw, norm="l2").astype(np.float32)
        rows = [row.tolist() for row in normed]
        return [rows[pos] for pos in order]

    def fit_embed(self, texts: list[str]) -> list[list[float]]:
        """Embed `texts` into the frozen embedding space."""
        return self.embed_batch(texts)

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query string into the same vector space."""
        return self.embed_batch([text])[0]


def create_embedding_provider(
    backend: str = "lsa",
    *,
    n_components: int = 128,
    model_name: str = DEFAULT_FASTEMBED_MODEL,
    threads: int | None = None,
    batch_size: int = 64,
    parallel: int | None = None,
    cache_dir: str | Path | None = None,
) -> EmbeddingProvider:
    """Instantiate either zero-dep `lsa` or dense ONNX `fastembed` embedding provider."""
    if backend == "lsa":
        return LocalLSAEmbeddingProvider(n_components=n_components)
    if backend == "fastembed":
        return FastEmbedProvider(
            model_name=model_name,
            threads=threads,
            batch_size=batch_size,
            parallel=parallel,
            cache_dir=cache_dir,
        )
    raise ValueError(f"Unsupported embedding backend: {backend!r} (expected 'lsa' or 'fastembed')")


def upsert_predicate_embeddings(
    conn: duckdb.DuckDBPyConnection,
    predicate_ids: list[str],
    model_name: str,
    vectors: list[list[float]],
    *,
    chunk_size: int = 25_000,
) -> int:
    """Update `mined_predicates` embedding columns cleanly via chunked staging updates."""
    if not predicate_ids:
        return 0
    total = len(predicate_ids)
    step = max(1, int(chunk_size))
    for start in range(0, total, step):
        end = min(start + step, total)
        rows = list(
            zip(
                predicate_ids[start:end],
                [model_name] * (end - start),
                vectors[start:end],
                strict=True,
            )
        )
        stage_update(
            conn,
            temp_table="_tmp_pred_emb",
            columns_ddl="predicate_id VARCHAR PRIMARY KEY, embedding_model VARCHAR, embedding FLOAT[]",
            rows=rows,
            update_sql="""
                UPDATE mined_predicates AS mp
                SET embedding_model = t.embedding_model,
                    embedding = t.embedding
                FROM _tmp_pred_emb AS t
                WHERE mp.predicate_id = t.predicate_id
            """,
        )
    return total
