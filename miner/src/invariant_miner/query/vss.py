"""DuckDB VSS projection materialization and optional in-memory HNSW dense candidate index.

Everything in this module is strictly offline and API-only: the CLI and MCP server never
embed queries or touch vector columns. When a Python caller supplies `query_embedding` on a
hydrated DB, `DenseCandidateIndex` accelerates Stage-1 dense candidate generation using
`hnswlib` when installed (the optional `[scale]` extra) and falls back cleanly to exact
vectorized NumPy cosine similarity otherwise.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import duckdb
import numpy as np

_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Below this many indexed vectors, a single contiguous NumPy matrix-vector product is both
# faster than HNSW traversal and exact.
HNSW_MIN_ITEMS = 64
_HNSW_M = 16
_HNSW_EF_CONSTRUCTION = 100
_HNSW_SEED = 42


def _try_import_hnswlib() -> Any | None:
    try:
        import hnswlib  # type: ignore[import-not-found]
    except ImportError:
        return None
    return hnswlib


def _normalize_query(query_embedding: Sequence[float], dim: int) -> np.ndarray | None:
    """Return a unit `float32` vector of shape `(dim,)`, or `None` if invalid/zero-norm."""
    if len(query_embedding) != dim or dim <= 0:
        return None
    q64 = np.asarray(query_embedding, dtype=np.float64)
    if q64.ndim != 1 or q64.shape[0] != dim or not np.all(np.isfinite(q64)):
        return None
    norm = float(np.linalg.norm(q64))
    if norm <= 0.0:
        return None
    return (q64 / norm).astype(np.float32)


class DenseCandidateIndex:
    """Cached cosine candidate generator over fixed-dimension embeddings/centroids.

    Uses an in-memory deterministic `hnswlib` cosine index when `hnswlib` is installed and
    at least `HNSW_MIN_ITEMS` valid non-zero vectors are present (or `use_hnsw=True`), and
    falls back to exact vectorized NumPy cosine similarity otherwise. Stage-2 always uses
    `exact_similarity` so scores match DuckDB `list_cosine_similarity` regardless of backend.
    """

    def __init__(
        self,
        doc_indices: Sequence[int],
        vectors: Sequence[Sequence[float]],
        dim: int,
        *,
        use_hnsw: bool | None = None,
    ) -> None:
        self.dim = dim
        valid_ids: list[int] = []
        valid_vecs: list[np.ndarray] = []
        for doc_idx, vec in zip(doc_indices, vectors, strict=True):
            if len(vec) != dim:
                continue
            arr64 = np.asarray(vec, dtype=np.float64)
            if arr64.ndim != 1 or not np.all(np.isfinite(arr64)):
                continue
            norm = float(np.linalg.norm(arr64))
            if norm <= 0.0:
                continue
            valid_ids.append(int(doc_idx))
            valid_vecs.append((arr64 / norm).astype(np.float32))

        self.doc_ids = np.asarray(valid_ids, dtype=np.int64)
        self.row_of_doc: dict[int, int] = {doc_idx: row for row, doc_idx in enumerate(valid_ids)}
        if valid_vecs:
            self.unit_vecs = np.ascontiguousarray(np.vstack(valid_vecs), dtype=np.float32)
        else:
            self.unit_vecs = np.empty((0, dim), dtype=np.float32)

        self._hnsw: Any | None = None
        self.backend = "numpy"
        n_items = len(valid_ids)
        want_hnsw = (n_items >= HNSW_MIN_ITEMS) if use_hnsw is None else (use_hnsw and n_items > 0)
        if want_hnsw:
            hnswlib = _try_import_hnswlib()
            if hnswlib is not None:
                index = hnswlib.Index(space="cosine", dim=dim)
                index.init_index(
                    max_elements=n_items,
                    ef_construction=_HNSW_EF_CONSTRUCTION,
                    M=_HNSW_M,
                    random_seed=_HNSW_SEED,
                )
                index.set_num_threads(1)
                index.add_items(self.unit_vecs, np.arange(n_items, dtype=np.int64), num_threads=1)
                self._hnsw = index
                self.backend = "hnswlib"

    @property
    def size(self) -> int:
        return int(self.doc_ids.shape[0])

    def normalize_query(self, query_embedding: Sequence[float]) -> np.ndarray | None:
        return _normalize_query(query_embedding, self.dim)

    def exact_similarity(self, doc_idx: int, q_unit: np.ndarray | None) -> float:
        """Exact non-negative cosine similarity for `doc_idx` against normalized `q_unit`."""
        if q_unit is None:
            return 0.0
        row = self.row_of_doc.get(doc_idx)
        if row is None:
            return 0.0
        sim = float(np.dot(self.unit_vecs[row], q_unit))
        return max(0.0, sim)

    def _exact_top_k(
        self,
        q_unit: np.ndarray,
        k: int,
        allowed: frozenset[int] | None,
    ) -> list[int]:
        if allowed is None:
            sims = self.unit_vecs @ q_unit
            pos_rows = np.flatnonzero(sims > 0.0)
            if pos_rows.size == 0:
                return []
            if pos_rows.size > k:
                # Partition by highest similarity, then tie-break deterministically by doc_idx.
                cand_sims = sims[pos_rows]
                top_local = np.argpartition(cand_sims, -k)[-k:]
                # Include ties at the k-th similarity so deterministic doc_id ordering matches.
                cutoff = float(np.min(cand_sims[top_local]))
                pos_rows = pos_rows[cand_sims >= cutoff]
            pairs = [(int(self.doc_ids[r]), float(sims[r])) for r in pos_rows]
            pairs.sort(key=lambda item: (-item[1], item[0]))
            return [doc_idx for doc_idx, _ in pairs[:k]]

        rows = [self.row_of_doc[d] for d in allowed if d in self.row_of_doc]
        if not rows:
            return []
        row_arr = np.asarray(rows, dtype=np.int64)
        sims = self.unit_vecs[row_arr] @ q_unit
        pairs = [
            (int(self.doc_ids[r]), float(s))
            for r, s in zip(row_arr, sims, strict=True)
            if s > 0.0
        ]
        if not pairs:
            return []
        pairs.sort(key=lambda item: (-item[1], item[0]))
        return [doc_idx for doc_idx, _ in pairs[:k]]

    def top_k(
        self,
        query_embedding: Sequence[float] | np.ndarray,
        k: int,
        *,
        allowed: frozenset[int] | None = None,
        q_unit: np.ndarray | None = None,
    ) -> list[int]:
        """Return up to `k` document indices with highest positive cosine similarity."""
        if k <= 0 or self.size == 0:
            return []
        if allowed is not None and not allowed:
            return []
        unit_q = q_unit if q_unit is not None else self.normalize_query(query_embedding)
        if unit_q is None:
            return []

        n_items = self.size
        target_k = min(k, n_items)
        if self._hnsw is None:
            return self._exact_top_k(unit_q, target_k, allowed)

        if allowed is not None and len(allowed) <= max(target_k * 2, HNSW_MIN_ITEMS):
            return self._exact_top_k(unit_q, target_k, allowed)

        probe_k = target_k if allowed is None else min(n_items, max(target_k * 4, 128))
        self._hnsw.set_ef(max(probe_k * 2, 64))
        labels, distances = self._hnsw.knn_query(unit_q, k=probe_k, num_threads=1)
        out: list[int] = []
        for row, dist in zip(labels[0], distances[0], strict=True):
            sim = 1.0 - float(dist)
            if sim <= 0.0:
                continue
            doc_idx = int(self.doc_ids[int(row)])
            if allowed is not None and doc_idx not in allowed:
                continue
            out.append(doc_idx)
            if len(out) >= target_k:
                break

        if allowed is not None and len(out) < target_k and probe_k < n_items:
            return self._exact_top_k(unit_q, target_k, allowed)
        return out


def _validate_sql_ident(name: str) -> str:
    if not isinstance(name, str) or not _SQL_IDENT_RE.fullmatch(name):
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return name


def materialize_vss_table(
    conn: duckdb.DuckDBPyConnection,
    source_table: str,
    dim: int,
    target_table: str | None = None,
    create_hnsw: bool = False,
) -> dict[str, Any]:
    """Materialize a fixed-dimension `FLOAT[dim]` projection table for DuckDB VSS HNSW."""
    if isinstance(dim, bool) or not isinstance(dim, int):
        raise TypeError(f"dim must be an integer, got {type(dim).__name__}")
    if dim <= 0:
        raise ValueError("dim must be positive")
    config: dict[str, tuple[str, str]] = {
        "canonical_invariants": ("invariant_id", "embedding"),
        "mined_predicates": ("predicate_id", "embedding"),
        "invariant_clusters": ("cluster_id", "centroid"),
    }
    if source_table not in config:
        raise ValueError(f"Unsupported source_table: {source_table}")

    pk_col, vec_col = config[source_table]
    dest = _validate_sql_ident(target_table if target_table is not None else f"{source_table}_vss_{dim}")
    idx_name = _validate_sql_ident(f"idx_{dest}_hnsw")

    conn.execute(f'DROP TABLE IF EXISTS "{dest}"')
    conn.execute(
        f"""
        CREATE TABLE "{dest}" (
            {pk_col} VARCHAR PRIMARY KEY,
            vec FLOAT[{dim}] NOT NULL
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO "{dest}" ({pk_col}, vec)
        SELECT {pk_col}, {vec_col}::FLOAT[{dim}]
        FROM {source_table}
        WHERE {vec_col} IS NOT NULL
          AND length({vec_col}) = {dim}
        """
    )

    row = conn.execute(f'SELECT COUNT(*) FROM "{dest}"').fetchone()
    row_count = int(row[0]) if row else 0

    hnsw_created = False
    hnsw_error: str | None = None
    if create_hnsw and row_count > 0:
        try:
            conn.execute("INSTALL vss")
            conn.execute("LOAD vss")
            conn.execute(
                f'CREATE INDEX "{idx_name}" ON "{dest}" USING HNSW (vec) WITH (metric = \'cosine\')'
            )
            hnsw_created = True
        except duckdb.Error as exc:
            hnsw_error = str(exc)

    return {
        "table": dest,
        "source_table": source_table,
        "dim": dim,
        "row_count": row_count,
        "hnsw_created": hnsw_created,
        "hnsw_error": hnsw_error,
    }
