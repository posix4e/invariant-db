"""Unsupervised semantic clustering, cluster synthesis, and canonical linking."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import duckdb
import numpy as np
from sklearn.cluster import HDBSCAN

from invariant_miner.query import DOMAIN_SIGNAL_KEYWORDS


class ClusterSynthesizer(Protocol):
    """Protocol for synthesizing cluster summaries, structural hints, and domain tags."""

    def synthesize(
        self,
        *,
        member_vars: list[str],
        sample_exprs: list[str],
        source_kinds: list[str],
    ) -> dict[str, Any]:
        """Return `{label, summary, structural_hint, domain_hints}` for a cluster."""


_STRUCTURAL_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Conserved", ("total", "sum", "supply", "conservation", "balance_before", "net")),
    ("NonNegative", ("balance", "withdraw", "debit", "available", ">= 0", "> 0", "nonneg")),
    (
        "Bounded",
        ("capacity", "limit", "max", "min", "quota", "threshold", "rate", "slippage", "<=", "<"),
    ),
    (
        "Monotonic",
        ("epoch", "term", "nonce", "seq", "version", "offset", "height", "timestamp", "monotonic"),
    ),
    ("Exclusive", ("owner", "holder", "lease", "lock", "leader", "exclusive")),
    ("Idempotent", ("idempoten", "retry", "dedup", "processed", "seen")),
    ("Referential", ("foreign", "references", "exists", "valid", "parent", "index")),
    ("DisjointAlloc", ("disjoint", "overlap", "interval", "slot", "booking", "exclude")),
    ("RoundTrip", ("encode", "decode", "roundtrip", "serialize", "deserialize")),
    ("Frame", ("tenant", "isolated", "untouched", "frame", "partition")),
)


_MIN_TOKEN_SUPPORT_DENOM = 10  # >= 10% cluster support (tiny clusters <= 10 accept 1 hit)
_MIN_OP_SUPPORT_DENOM = 4  # >= 25% of sample_exprs must contain an operator cue
_WORD_TO_OP_WEIGHT = 4  # exact integer weight for word_share + 0.25 * op_share


class DeterministicClusterSynthesizer:
    """Rule-based placeholder labeller used until a cluster has been reviewed.

    It only looks at whole name tokens and at operators, never at substrings of identifiers
    (so `borrow_rate` does not make a cluster "rate limiting"). Cues are scored by cluster
    frequency with a minimum support floor rather than first-match over the token union so
    a stray token in a large Leiden cluster cannot hijack the label. Its labels are prefixed
    `Unreviewed:`; curated labels, noise tags and canonical links come from the reviewed label
    file applied by `cluster_review.apply_cluster_labels`.
    """

    def synthesize(
        self,
        *,
        member_vars: list[str],
        sample_exprs: list[str],
        source_kinds: list[str],
    ) -> dict[str, Any]:
        """Synthesize placeholder metadata from frequency-weighted name tokens and operators.

        Identifier cues require at least 10% support relative to cluster scale
        (``max(len(source_kinds), top_token_count, 1)``), so tiny clusters (1-10 members)
        still match on a single whole token while stray hits in large clusters are ignored.
        Operator cues require at least 25% support across ``sample_exprs`` and are weighted
        at 0.25x identifier share. Ties break deterministically by ``_STRUCTURAL_RULES``
        order, falling back to ``"Bounded"`` when no rule passes the support floor.
        ``domain_hints`` are filtered by the same 10% token support floor and ranked by
        descending token frequency (breaking ties by ``DOMAIN_SIGNAL_KEYWORDS`` order),
        falling back to ``["general"]``.
        """
        var_counts = Counter(member_vars)
        top_vars = [v for v, _ in var_counts.most_common(4)]
        cue_counts = Counter(v.lower() for v in member_vars)
        top_count = cue_counts.most_common(1)[0][1] if cue_counts else 0
        cluster_scale = max(len(source_kinds), top_count, 1)

        lowered_exprs = [expr.lower() for expr in sample_exprs]
        n_samples = len(lowered_exprs)
        sample_scale = max(n_samples, 1)

        structural_hint = "Bounded"
        best_score = 0
        for pattern, cues in _STRUCTURAL_RULES:
            word_cues = {c for c in cues if c.isidentifier()}
            symbol_cues = [c for c in cues if not c.isidentifier()]

            word_hits = sum(cue_counts[c] for c in word_cues)
            if word_hits * _MIN_TOKEN_SUPPORT_DENOM < cluster_scale:
                word_hits = 0

            op_hits = 0
            if symbol_cues and n_samples:
                matched_samples = sum(
                    1 for expr in lowered_exprs if any(sym in expr for sym in symbol_cues)
                )
                if matched_samples * _MIN_OP_SUPPORT_DENOM >= n_samples:
                    op_hits = matched_samples

            # Exact integer scaling of (word_hits / cluster_scale) + 0.25 * (op_hits / n_samples)
            # avoids float drift so ties break deterministically by _STRUCTURAL_RULES order.
            score = _WORD_TO_OP_WEIGHT * word_hits * sample_scale + op_hits * cluster_scale
            if score > best_score:
                best_score = score
                structural_hint = pattern

        domain_scores: list[tuple[int, int, str]] = []
        for idx, (dom, kws) in enumerate(DOMAIN_SIGNAL_KEYWORDS.items()):
            hits = sum(cue_counts[k] for k in set(kws))
            if hits > 0 and hits * _MIN_TOKEN_SUPPORT_DENOM >= cluster_scale:
                domain_scores.append((-hits, idx, dom))
        domain_scores.sort()
        domains = [dom for _, _, dom in domain_scores[:4]] or ["general"]

        kind_summary = ", ".join(k for k, _ in Counter(source_kinds).most_common(2))
        var_desc = ", ".join(top_vars[:3]) if top_vars else "state fields"
        label = f"Unreviewed: {structural_hint} guard on {var_desc}"
        summary = (
            f"Unreviewed cluster ({kind_summary}) whose most frequent names are {var_desc}. "
            f"Representative expressions: {'; '.join(sample_exprs[:2])[:220]}"
        )
        return {
            "label": label[:120],
            "summary": summary,
            "structural_hint": structural_hint,
            "domain_hints": domains,
        }


@dataclass(frozen=True)
class DeduplicatedSignatures:
    """Unique normalized expression buckets mapped back to predicate row indices."""

    keys: list[str]
    member_groups: list[list[int]]
    sig_matrix: np.ndarray


def _normalize_matrix(mat: np.ndarray) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[0] == 0:
        return arr
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    safe = np.where(norms > 0, norms, 1.0)
    return (arr / safe).astype(np.float32)


def dedupe_for_clustering(
    pred_ids: Sequence[str],
    repo_ids: Sequence[str],
    norm_exprs: Sequence[str],
    mat: np.ndarray,
    *,
    variable_names: Sequence[Sequence[str]] | None = None,
) -> DeduplicatedSignatures:
    """Collapse identical normalized expressions into unit-norm centroid buckets.

    Under ADR-7, non-permissive repositories store identifier-abstracted shapes in
    ``normalized_expr`` (replacing project identifiers with positional placeholders
    ``v1``, ``v2``, ...), so semantically distinct predicates can share the same expression
    text. Pass ``variable_names`` to include each row's sorted unique lowercase identifier
    tokens (tab-separated) in the bucket key and avoid collapsing unrelated ADR-7 shapes.
    """
    del pred_ids, repo_ids  # kept on signature for future stratified dedupe keys
    if variable_names is not None and len(variable_names) != len(norm_exprs):
        raise ValueError(
            f"variable_names length ({len(variable_names)}) does not match "
            f"norm_exprs length ({len(norm_exprs)})"
        )
    if len(norm_exprs) == 0:
        return DeduplicatedSignatures(
            keys=[],
            member_groups=[],
            sig_matrix=np.empty((0, mat.shape[1] if mat.ndim == 2 else 0), dtype=np.float32),
        )

    groups: dict[str, list[int]] = {}
    for idx, expr in enumerate(norm_exprs):
        key = " ".join((expr or "").strip().lower().split())
        if not key:
            key = f"__empty_{idx}"
        elif variable_names is not None:
            tokens = sorted(
                {tok.strip().lower() for tok in variable_names[idx] if tok and tok.strip()}
            )
            if tokens:
                # Tab cannot appear in whitespace-collapsed `key`, keeping keys collision-free.
                key = f"{key}\t{','.join(tokens)}"
        groups.setdefault(key, []).append(idx)

    keys = sorted(groups)
    member_groups = [groups[k] for k in keys]
    sig_vecs = [mat[idxs].mean(axis=0) for idxs in member_groups]
    sig_mat = _normalize_matrix(np.vstack(sig_vecs))
    return DeduplicatedSignatures(keys=keys, member_groups=member_groups, sig_matrix=sig_mat)


def _chunked_executemany(
    conn: duckdb.DuckDBPyConnection,
    sql: str,
    rows: list[tuple[Any, ...]],
    *,
    chunk_size: int = 25_000,
) -> None:
    if not rows:
        return
    step = max(1, int(chunk_size))
    for start in range(0, len(rows), step):
        conn.executemany(sql, rows[start : start + step])


def _build_cluster_rows(
    groups: Sequence[list[int]],
    *,
    algorithm: str,
    pred_ids: Sequence[str],
    repo_ids: Sequence[str],
    source_kinds: Sequence[str],
    exprs: Sequence[str],
    norm_exprs: Sequence[str],
    var_lists: Sequence[list[str]],
    mat: np.ndarray,
    synth: ClusterSynthesizer,
    min_repos: int = 1,
    min_distinct_exprs: int = 1,
    drop_noise: bool = False,
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], int, int]:
    cluster_rows: list[tuple[Any, ...]] = []
    membership_rows: list[tuple[Any, ...]] = []
    tier2_clusters = 0
    noise_clusters = 0

    for indices in groups:
        distinct_repos = {repo_ids[i] for i in indices}
        distinct_exprs = {
            " ".join((norm_exprs[i] or exprs[i] or "").strip().lower().split()) for i in indices
        } - {""}
        is_noise = len(distinct_repos) < min_repos or len(distinct_exprs) < min_distinct_exprs
        if is_noise and drop_noise:
            noise_clusters += 1
            continue

        sub_mat = mat[indices]
        centroid = sub_mat.mean(axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm > 0:
            centroid = centroid / norm
        centroid_list = centroid.astype(np.float32).tolist()

        member_vars = [v for i in indices for v in var_lists[i]]
        sample_exprs = [exprs[i] for i in indices[:6]]
        member_kinds = [source_kinds[i] for i in indices]

        # The id is derived from the full member set, so it is independent of algorithm label
        # numbering and changes whenever membership changes: a reviewed label can never be
        # applied silently to a different set of predicates.
        member_key = "|".join(sorted(pred_ids[i] for i in indices))
        cid_hash = hashlib.sha256(f"members:{member_key}".encode()).hexdigest()[:12]
        cluster_id = f"cluster:{cid_hash}"
        meta = synth.synthesize(
            member_vars=member_vars,
            sample_exprs=sample_exprs,
            source_kinds=member_kinds,
        )
        structural_hint = "Noise" if is_noise else meta["structural_hint"]
        if is_noise:
            noise_clusters += 1
        else:
            tier2_clusters += 1

        cluster_rows.append(
            (
                cluster_id,
                algorithm,
                meta["label"],
                meta["summary"],
                structural_hint,
                meta["domain_hints"],
                len(indices),
                centroid_list,
            )
        )

        # Confidence = cosine similarity to normalized centroid (since rows are L2-normalized)
        for i in indices:
            vec = mat[i]
            vnorm = float(np.linalg.norm(vec))
            conf = float(np.dot(vec / vnorm, centroid)) if vnorm > 0 else 0.5
            membership_rows.append((cluster_id, pred_ids[i], max(0.0, min(1.0, conf))))

    return cluster_rows, membership_rows, tier2_clusters, noise_clusters


def cluster_predicates_leiden(
    conn: duckdb.DuckDBPyConnection,
    *,
    min_cluster_size: int = 5,
    min_repos: int = 2,
    min_distinct_exprs: int = 3,
    k_neighbors: int = 20,
    min_similarity: float = 0.78,
    resolution: float = 1.5,
    seed: int = 42,
    threads: int = 0,
    drop_noise: bool = False,
    synthesizer: ClusterSynthesizer | None = None,
) -> dict[str, Any]:
    """Cluster `mined_predicates` via structural pre-dedupe, HNSW k-NN graph, and Leiden.

    Requires optional `[scale]` dependencies (`hnswlib`, `igraph`, `leidenalg`).
    """
    try:
        import hnswlib
        import igraph as ig
        import leidenalg
    except ImportError as exc:
        raise ImportError(
            "Leiden clustering requires optional [scale] dependencies. "
            'Install with: pip install -e "./miner[scale]"'
        ) from exc

    rows = conn.execute(
        """
        SELECT
            predicate_id,
            repo_id,
            source_kind,
            raw_expression,
            COALESCE(raw_expression, normalized_expr) AS expr_text,
            COALESCE(normalized_expr, raw_expression) AS norm_text,
            variable_names,
            embedding
        FROM mined_predicates
        WHERE embedding IS NOT NULL
        ORDER BY predicate_id ASC
        """
    ).fetchall()
    if not rows:
        return {
            "predicates": 0,
            "unique_signatures": 0,
            "raw_communities": 0,
            "clusters": 0,
            "tier2_clusters": 0,
            "noise_clusters": 0,
            "filtered_too_small": 0,
            "memberships": 0,
            "coverage_pct": 0.0,
        }

    synth = synthesizer or DeterministicClusterSynthesizer()
    pred_ids = [r[0] for r in rows]
    repo_ids = [r[1] for r in rows]
    source_kinds = [r[2] for r in rows]
    exprs = [r[4] or "" for r in rows]
    norm_exprs = [r[5] or "" for r in rows]
    var_lists = [r[6] or [] for r in rows]
    mat = _normalize_matrix(np.array([r[7] for r in rows], dtype=np.float32))

    # Disambiguate ADR-7 identifier-abstracted rows (`raw_expression IS NULL`) by their
    # identifier bag while preserving expression-only dedupe for permissive rows.
    has_abstracted = any(r[3] is None for r in rows)
    dedup_vars = [r[6] or [] if r[3] is None else () for r in rows] if has_abstracted else None
    dedup = dedupe_for_clustering(pred_ids, repo_ids, norm_exprs, mat, variable_names=dedup_vars)
    n_sigs = len(dedup.keys)
    dim = int(dedup.sig_matrix.shape[1]) if n_sigs else 0

    communities: list[list[int]] = []
    if n_sigs >= 2 and dim > 0:
        index = hnswlib.Index(space="cosine", dim=dim)
        ef_c = min(200, max(50, n_sigs))
        index.init_index(
            max_elements=n_sigs,
            ef_construction=ef_c,
            M=32,
            random_seed=seed,
        )
        if threads > 0:
            index.set_num_threads(threads)
        index.add_items(dedup.sig_matrix, list(range(n_sigs)))
        k_query = min(max(2, k_neighbors + 1), n_sigs)
        index.set_ef(max(ef_c, k_query * 2))
        labels_knn, distances_knn = index.knn_query(dedup.sig_matrix, k=k_query)

        edges: dict[tuple[int, int], float] = {}
        for u in range(n_sigs):
            for v_raw, dist in zip(labels_knn[u], distances_knn[u], strict=True):
                v = int(v_raw)
                if v == u or v < 0:
                    continue
                sim = 1.0 - float(dist)
                if sim < min_similarity:
                    continue
                a, b = (u, v) if u < v else (v, u)
                prev = edges.get((a, b))
                if prev is None or sim > prev:
                    edges[(a, b)] = sim

        graph = ig.Graph(n=n_sigs, edges=list(edges.keys()), directed=False)
        if edges:
            graph.es["weight"] = list(edges.values())
            partition = leidenalg.find_partition(
                graph,
                leidenalg.RBConfigurationVertexPartition,
                weights="weight",
                resolution_parameter=resolution,
                seed=seed,
            )
            communities = [list(c) for c in partition]
        else:
            communities = [[i] for i in range(n_sigs)]
    elif n_sigs == 1:
        communities = [[0]]

    expanded_groups: list[list[int]] = []
    filtered_too_small = 0
    for sig_indices in communities:
        pred_indices = sorted(i for sig_i in sig_indices for i in dedup.member_groups[sig_i])
        if len(pred_indices) < min_cluster_size:
            filtered_too_small += 1
            continue
        expanded_groups.append(pred_indices)

    # Clear previous cluster state cleanly
    conn.execute("DELETE FROM invariant_cluster_links")
    conn.execute("DELETE FROM cluster_memberships")
    conn.execute("DELETE FROM invariant_clusters")

    cluster_rows, membership_rows, tier2_clusters, noise_clusters = _build_cluster_rows(
        expanded_groups,
        algorithm="leiden",
        pred_ids=pred_ids,
        repo_ids=repo_ids,
        source_kinds=source_kinds,
        exprs=exprs,
        norm_exprs=norm_exprs,
        var_lists=var_lists,
        mat=mat,
        synth=synth,
        min_repos=min_repos,
        min_distinct_exprs=min_distinct_exprs,
        drop_noise=drop_noise,
    )

    _chunked_executemany(
        conn,
        """
        INSERT INTO invariant_clusters (
            cluster_id, algorithm, label, summary, structural_hint,
            domain_hints, member_count, centroid
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        cluster_rows,
    )
    _chunked_executemany(
        conn,
        """
        INSERT INTO cluster_memberships (cluster_id, predicate_id, confidence)
        VALUES (?, ?, ?)
        """,
        membership_rows,
    )

    coverage_pct = round(100.0 * len(membership_rows) / len(rows), 2) if rows else 0.0
    return {
        "predicates": len(rows),
        "unique_signatures": n_sigs,
        "raw_communities": len(communities),
        "clusters": len(cluster_rows),
        "tier2_clusters": tier2_clusters,
        "noise_clusters": noise_clusters,
        "filtered_too_small": filtered_too_small,
        "memberships": len(membership_rows),
        "coverage_pct": coverage_pct,
    }


def assign_to_existing_clusters(
    conn: duckdb.DuckDBPyConnection,
    *,
    assign_threshold: float = 0.85,
    threads: int = 0,
    seed: int = 42,
) -> dict[str, int]:
    """Attach unclustered predicates to nearest non-Noise cluster centroids above threshold.

    Incremental assignment intentionally keeps each cluster's existing ``cluster_id``
    (unlike full re-clustering, which hashes the full member set so reviewed labels never
    silently apply to a different membership) and does not recompute stored centroids; it
    only appends ``cluster_memberships`` rows and increments ``member_count``. Run full
    re-clustering when centroids should be refreshed or IDs re-derived from new members.

    Raises:
        ImportError: If the optional ``[scale]`` dependency ``hnswlib`` is missing.
        ValueError: If stored cluster centroids or unclustered predicate embeddings have
            empty, inconsistent, or mismatched dimensions.
    """
    try:
        import hnswlib
    except ImportError as exc:
        raise ImportError(
            "assign_to_existing_clusters requires optional [scale] dependencies. "
            'Install with: pip install -e "./miner[scale]"'
        ) from exc

    cluster_rows = conn.execute(
        """
        SELECT cluster_id, centroid, COALESCE(member_count, 0)
        FROM invariant_clusters
        WHERE centroid IS NOT NULL
          AND COALESCE(structural_hint, '') <> 'Noise'
        ORDER BY cluster_id ASC
        """
    ).fetchall()
    unclustered = conn.execute(
        """
        SELECT mp.predicate_id, mp.embedding
        FROM mined_predicates AS mp
        LEFT JOIN cluster_memberships AS cm
            ON cm.predicate_id = mp.predicate_id
        WHERE cm.predicate_id IS NULL
          AND mp.embedding IS NOT NULL
        ORDER BY mp.predicate_id ASC
        """
    ).fetchall()

    if not cluster_rows or not unclustered:
        return {"assigned": 0, "unassigned": len(unclustered)}

    centroid_dims = {len(r[1]) for r in cluster_rows}
    if len(centroid_dims) > 1:
        raise ValueError(
            f"Inconsistent stored cluster centroid dimensions: {sorted(centroid_dims)}"
        )
    dim = next(iter(centroid_dims))
    if dim == 0:
        raise ValueError("Stored cluster centroids cannot be empty (dimension 0)")

    query_dims = {len(r[1]) for r in unclustered}
    if len(query_dims) > 1:
        raise ValueError(
            f"Inconsistent unclustered predicate embedding dimensions: {sorted(query_dims)} "
            f"(expected {dim} to match stored cluster centroids)"
        )
    q_dim = next(iter(query_dims))
    if q_dim != dim:
        raise ValueError(
            f"Embedding dimension mismatch: stored cluster centroids have dimension {dim}, "
            f"but unclustered predicate embeddings have dimension {q_dim}"
        )

    cids = [r[0] for r in cluster_rows]
    counts = {r[0]: int(r[2]) for r in cluster_rows}
    centroids = _normalize_matrix(np.array([r[1] for r in cluster_rows], dtype=np.float32))
    q_ids = [r[0] for r in unclustered]
    q_vecs = _normalize_matrix(np.array([r[1] for r in unclustered], dtype=np.float32))

    index = hnswlib.Index(space="cosine", dim=dim)
    index.init_index(
        max_elements=len(cids),
        ef_construction=min(200, max(50, len(cids))),
        M=32,
        random_seed=seed,
    )
    if threads > 0:
        index.set_num_threads(threads)
    index.add_items(centroids, list(range(len(cids))))
    index.set_ef(max(50, min(200, len(cids))))

    nn_idx, nn_dist = index.knn_query(q_vecs, k=1)

    new_memberships: list[tuple[str, str, float]] = []
    added_counts: Counter[str] = Counter()
    for pid, idx_arr, dist_arr in zip(q_ids, nn_idx, nn_dist, strict=True):
        c_idx = int(idx_arr[0])
        sim = 1.0 - float(dist_arr[0])
        if sim >= assign_threshold:
            cid = cids[c_idx]
            conf = max(0.0, min(1.0, sim))
            new_memberships.append((cid, pid, conf))
            added_counts[cid] += 1

    if new_memberships:
        _chunked_executemany(
            conn,
            "INSERT INTO cluster_memberships (cluster_id, predicate_id, confidence) VALUES (?, ?, ?)",
            new_memberships,
        )
        conn.executemany(
            "UPDATE invariant_clusters SET member_count = ? WHERE cluster_id = ?",
            [(counts[cid] + delta, cid) for cid, delta in added_counts.items()],
        )

    assigned = len(new_memberships)
    return {"assigned": assigned, "unassigned": len(unclustered) - assigned}


def cluster_predicates(
    conn: duckdb.DuckDBPyConnection,
    *,
    algorithm: str = "hdbscan",
    min_cluster_size: int = 8,
    min_samples: int = 3,
    min_repos: int = 2,
    min_distinct_exprs: int = 3,
    k_neighbors: int = 20,
    min_similarity: float = 0.78,
    resolution: float = 1.5,
    seed: int = 42,
    threads: int = 0,
    drop_noise: bool = False,
    synthesizer: ClusterSynthesizer | None = None,
) -> dict[str, Any]:
    """Cluster `mined_predicates.embedding` with HDBSCAN (default) or ANN+Leiden."""
    if algorithm == "leiden":
        return cluster_predicates_leiden(
            conn,
            min_cluster_size=min_cluster_size,
            min_repos=min_repos,
            min_distinct_exprs=min_distinct_exprs,
            k_neighbors=k_neighbors,
            min_similarity=min_similarity,
            resolution=resolution,
            seed=seed,
            threads=threads,
            drop_noise=drop_noise,
            synthesizer=synthesizer,
        )
    if algorithm != "hdbscan":
        raise ValueError(f"Unsupported clustering algorithm: {algorithm!r}")

    rows = conn.execute(
        """
        SELECT
            predicate_id,
            repo_id,
            source_kind,
            COALESCE(raw_expression, normalized_expr) AS expr_text,
            COALESCE(normalized_expr, raw_expression) AS norm_text,
            variable_names,
            embedding
        FROM mined_predicates
        WHERE embedding IS NOT NULL
        ORDER BY predicate_id ASC
        """
    ).fetchall()
    if not rows:
        return {"predicates": 0, "clusters": 0, "memberships": 0}

    synth = synthesizer or DeterministicClusterSynthesizer()
    pred_ids = [r[0] for r in rows]
    repo_ids = [r[1] for r in rows]
    source_kinds = [r[2] for r in rows]
    exprs = [r[3] or "" for r in rows]
    norm_exprs = [r[4] or "" for r in rows]
    var_lists = [r[5] or [] for r in rows]
    mat = np.array([r[6] for r in rows], dtype=np.float32)

    if len(rows) >= min_cluster_size:
        eff_min_samples = min(min_samples, max(1, min_cluster_size - 1))
        clusterer = HDBSCAN(
            min_cluster_size=min_cluster_size,
            min_samples=eff_min_samples,
            metric="euclidean",
            copy=True,
        )
        labels = clusterer.fit_predict(mat)
    else:
        labels = np.zeros(len(rows), dtype=int)

    # Clear previous cluster state cleanly
    conn.execute("DELETE FROM invariant_cluster_links")
    conn.execute("DELETE FROM cluster_memberships")
    conn.execute("DELETE FROM invariant_clusters")

    grouped: dict[int, list[int]] = {}
    for idx, lbl in enumerate(labels.tolist()):
        if lbl < 0:
            continue
        grouped.setdefault(lbl, []).append(idx)

    groups = [grouped[lbl] for lbl in sorted(grouped)]
    cluster_rows, membership_rows, _tier2, _noise = _build_cluster_rows(
        groups,
        algorithm="hdbscan",
        pred_ids=pred_ids,
        repo_ids=repo_ids,
        source_kinds=source_kinds,
        exprs=exprs,
        norm_exprs=norm_exprs,
        var_lists=var_lists,
        mat=mat,
        synth=synth,
        min_repos=1,
        min_distinct_exprs=1,
        drop_noise=False,
    )

    _chunked_executemany(
        conn,
        """
        INSERT INTO invariant_clusters (
            cluster_id, algorithm, label, summary, structural_hint,
            domain_hints, member_count, centroid
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        cluster_rows,
    )
    _chunked_executemany(
        conn,
        """
        INSERT INTO cluster_memberships (cluster_id, predicate_id, confidence)
        VALUES (?, ?, ?)
        """,
        membership_rows,
    )

    return {
        "predicates": len(rows),
        "clusters": len(cluster_rows),
        "memberships": len(membership_rows),
    }


def link_clusters_to_canonical(
    conn: duckdb.DuckDBPyConnection,
    *,
    min_confidence_ratio: float = 0.75,
) -> int:
    """Link high-affinity empirical clusters to curated Tier 1 `canonical_invariants`."""
    clusters = conn.execute(
        """
        SELECT cluster_id, label, structural_hint, domain_hints, summary
        FROM invariant_clusters
        ORDER BY member_count DESC
        """
    ).fetchall()
    canonicals = conn.execute(
        """
        SELECT invariant_id, structural_pattern, domains, when_to_use, summary
        FROM canonical_invariants
        ORDER BY invariant_id ASC
        """
    ).fetchall()

    links: list[tuple[str, str, str]] = []
    for cid, label, hint, dom_hints, c_summary in clusters:
        c_tokens = set((label + " " + (c_summary or "")).lower().split())
        c_domains = set(dom_hints or [])
        best_inv: str | None = None
        best_score = 0.0
        for inv_id, pattern, domains, when_to_use, _inv_summary in canonicals:
            score = 0.0
            if hint and pattern and hint == pattern:
                score += 0.5
            if c_domains.intersection(domains or []):
                score += 0.25
            w_tokens = {w.lower() for w in (when_to_use or [])}
            if c_tokens.intersection(w_tokens):
                score += 0.25
            if score > best_score:
                best_score = score
                best_inv = inv_id
        if best_inv is not None and best_score >= min_confidence_ratio:
            links.append(
                (
                    best_inv,
                    cid,
                    f"Auto-linked via structural_pattern + domain overlap (score={best_score:.2f})",
                )
            )

    if links:
        conn.executemany(
            """
            INSERT OR IGNORE INTO invariant_cluster_links (invariant_id, cluster_id, support_notes)
            VALUES (?, ?, ?)
            """,
            links,
        )
    return len(links)
