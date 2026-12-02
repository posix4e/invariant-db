"""Pluggable embedding providers and DuckDB upsert helpers."""

from __future__ import annotations

import hashlib
from typing import Protocol

import duckdb
import httpx
import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize


class EmbeddingProvider(Protocol):
    """Protocol for batch text embedding providers."""

    model_name: str

    def fit_embed(self, texts: list[str]) -> list[list[float]]:
        """Fit (if stateful) and embed `texts` into float vectors."""

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query string into the same vector space."""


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
        if dense.shape[1] < self.n_components:
            pad = np.zeros((dense.shape[0], self.n_components - dense.shape[1]), dtype=np.float32)
            dense = np.hstack([dense, pad])

        normed = normalize(dense, norm="l2").astype(np.float32)
        return [row.tolist() for row in normed]

    def embed_query(self, text: str) -> list[float]:
        """Embed a query into the fitted LSA space."""
        tfidf = self._vectorizer.transform([text])
        if self._svd is not None:
            dense = self._svd.transform(tfidf)
        else:
            n_features = tfidf.shape[1]
            dense = tfidf.toarray()[:, : max(1, min(self.n_components, n_features))]
        if dense.shape[1] < self.n_components:
            pad = np.zeros((dense.shape[0], self.n_components - dense.shape[1]), dtype=np.float32)
            dense = np.hstack([dense, pad])
        normed = normalize(dense, norm="l2").astype(np.float32)
        return normed[0].tolist()


class OpenAIEmbeddingProvider:
    """OpenAI-compatible `/v1/embeddings` HTTP provider."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "text-embedding-3-small",
        base_url: str = "https://api.openai.com/v1",
        batch_size: int = 128,
    ) -> None:
        self.api_key = api_key
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.batch_size = batch_size

    def _request_batch(self, batch: list[str]) -> list[list[float]]:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{self.base_url}/embeddings",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": self.model_name, "input": batch},
            )
            resp.raise_for_status()
            payload = resp.json()
            items = sorted(payload["data"], key=lambda x: x["index"])
            return [item["embedding"] for item in items]

    def fit_embed(self, texts: list[str]) -> list[list[float]]:
        """Batch-embed `texts` via HTTP."""
        out: list[list[float]] = []
        for idx in range(0, len(texts), self.batch_size):
            out.extend(self._request_batch(texts[idx : idx + self.batch_size]))
        return out

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query via HTTP."""
        return self._request_batch([text])[0]


def stable_text_hash(text: str) -> str:
    """Short stable SHA-256 prefix for tracking incremental embedding state."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def upsert_predicate_embeddings(
    conn: duckdb.DuckDBPyConnection,
    predicate_ids: list[str],
    model_name: str,
    vectors: list[list[float]],
) -> int:
    """Update `mined_predicates` embedding columns cleanly via a temporary staging table."""
    if not predicate_ids:
        return 0
    conn.execute(
        """
        CREATE TEMP TABLE IF NOT EXISTS _tmp_pred_emb (
            predicate_id VARCHAR PRIMARY KEY,
            embedding_model VARCHAR,
            embedding FLOAT[]
        )
        """
    )
    conn.execute("DELETE FROM _tmp_pred_emb")
    conn.executemany(
        "INSERT INTO _tmp_pred_emb VALUES (?, ?, ?)",
        list(zip(predicate_ids, [model_name] * len(predicate_ids), vectors, strict=True)),
    )
    conn.execute(
        """
        UPDATE mined_predicates AS mp
        SET embedding_model = t.embedding_model,
            embedding = t.embedding
        FROM _tmp_pred_emb AS t
        WHERE mp.predicate_id = t.predicate_id
        """
    )
    return len(predicate_ids)
