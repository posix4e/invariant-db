"""Two-stage hybrid Autogram + BM25 + optional vector ranker across Tier 1 and Tier 2."""

from __future__ import annotations

import threading
import weakref
from dataclasses import dataclass, field
from typing import Any

import duckdb

from invariant_miner.query.bm25 import (
    _UNIT_IDF_REFERENCE,
    CONFIDENCE_THRESHOLD,
    SCORE_HALF_SATURATION,
    _Bm25Corpus,
    _length_scale,
    _matched_surface_terms,
    _query_weights,
    calibrated_lexical_score,
    confidence_threshold_for,
)
from invariant_miner.query.lexicon import _CONCEPT_PREFIX, _analyze, _stem
from invariant_miner.query.vss import DenseCandidateIndex

# Default Stage-1 candidate pool size per retrieval channel (lexical postings and, when
# `query_embedding` is supplied, dense cosine/HNSW) over Tier 2 unmapped clusters before
# Stage-2 exact length-normalized BM25 + concept-lexicon rescoring. All Tier 1 canonical
# cards are always retained in Stage 2 (small fixed count).
DEFAULT_CANDIDATE_POOL = 100


@dataclass
class QueryHit:
    """Single ranked hit from the hybrid Autogram + BM25 (+ optional vector) ranker."""

    tier: str
    item_id: str
    name: str
    structural_pattern: str | None
    domains: list[str]
    summary: str
    formalized: bool
    empirical_predicate_count: int
    lean_symbols: list[str]
    when_to_use: list[str]
    common_exceptions: list[str]
    inductive_helpers: list[str]
    score: float
    bm25_score: float
    autogram_score: float
    vector_score: float
    confident: bool = False
    matched_terms: list[str] = field(default_factory=list)
    rank_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize hit to JSON-friendly dictionary."""
        return {
            "tier": self.tier,
            "id": self.item_id,
            "name": self.name,
            "structural_pattern": self.structural_pattern,
            "domains": self.domains,
            "summary": self.summary,
            "formalized": self.formalized,
            "empirical_predicate_count": self.empirical_predicate_count,
            "lean_symbols": self.lean_symbols,
            "when_to_use": self.when_to_use,
            "common_exceptions": self.common_exceptions,
            "inductive_helpers": self.inductive_helpers,
            "score": round(self.score, 4),
            "confident": self.confident,
            "matched_terms": self.matched_terms,
            "bm25_score": round(self.bm25_score, 4),
            "autogram_score": round(self.autogram_score, 4),
            "vector_score": round(self.vector_score, 4),
        }


def _check_filter(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string, got {type(value).__name__}")
    return value or None


def _build_filter_sets(
    items: list[dict[str, Any]],
) -> tuple[dict[str, frozenset[int]], dict[str, frozenset[int]]]:
    by_domain: dict[str, list[int]] = {}
    by_pattern: dict[str, list[int]] = {}
    for idx, item in enumerate(items):
        for dom in item["domains"]:
            by_domain.setdefault(dom, []).append(idx)
        pat = item["structural_pattern"]
        if pat:
            by_pattern.setdefault(pat, []).append(idx)
    return (
        {k: frozenset(v) for k, v in by_domain.items()},
        {k: frozenset(v) for k, v in by_pattern.items()},
    )


class _TierIndex:
    """Cached metadata, filter bitsets, lazy BM25 corpora, and lazy vector indexes per tier."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items
        self.by_domain, self.by_pattern = _build_filter_sets(items)
        self.corpora: dict[bool, _Bm25Corpus] = {}
        self.vec_indexes: dict[int, DenseCandidateIndex] = {}

    def corpus(self, expand_concepts: bool) -> _Bm25Corpus:
        cached = self.corpora.get(expand_concepts)
        if cached is None:
            cached = _Bm25Corpus(
                [
                    _analyze(item["card_text"], expand_concepts=expand_concepts).terms
                    for item in self.items
                ]
            )
            self.corpora[expand_concepts] = cached
        return cached

    def allowed_indices(
        self,
        domain: str | None,
        structural_pattern: str | None,
    ) -> frozenset[int] | None:
        if domain is None and structural_pattern is None:
            return None
        allowed: frozenset[int] | None = None
        if domain is not None:
            allowed = self.by_domain.get(domain, frozenset())
            if not allowed:
                return allowed
        if structural_pattern is not None:
            pat_set = self.by_pattern.get(structural_pattern, frozenset())
            allowed = pat_set if allowed is None else allowed.intersection(pat_set)
        return allowed


@dataclass
class _CatalogSnapshot:
    fingerprint: tuple[Any, ...]
    last_txid: int | None
    canonical: _TierIndex
    clusters: _TierIndex | None = None


_CACHE_LOCK = threading.Lock()
_INDEX_CACHE: weakref.WeakKeyDictionary[duckdb.DuckDBPyConnection, _CatalogSnapshot] = (
    weakref.WeakKeyDictionary()
)


def clear_index_cache() -> None:
    """Clear the per-connection in-memory retrieval index cache."""
    with _CACHE_LOCK:
        _INDEX_CACHE.clear()


def _txid_pair(conn: duckdb.DuckDBPyConnection) -> tuple[int, int] | None:
    """Read two consecutive DuckDB transaction IDs to detect writes or open transactions.

    In autocommit mode with no intervening statements since `prev_txid`, `t1 == prev_txid + 1`
    and `t2 == t1 + 1`. Any intervening write (or `BEGIN; ...; COMMIT;`) advances `t1` by at
    least 2, and an open `BEGIN` transaction keeps `t2 == t1`.
    """
    try:
        r1 = conn.execute("SELECT txid_current()").fetchone()
        r2 = conn.execute("SELECT txid_current()").fetchone()
    except duckdb.Error:
        return None
    if r1 is None or r2 is None:
        return None
    return int(r1[0]), int(r2[0])


def _catalog_fingerprint(conn: duckdb.DuckDBPyConnection) -> tuple[Any, ...]:
    """Content digest over the four catalog tables so in-place updates invalidate caches."""
    row = conn.execute(
        """
        SELECT
            (SELECT COUNT(*) FROM canonical_invariants),
            (SELECT COUNT(*) FROM invariant_clusters),
            (SELECT COUNT(*) FROM invariant_cluster_links),
            (SELECT COUNT(*) FROM lean_bindings),
            (
                SELECT BIT_XOR(hash(
                    invariant_id, name, structural_pattern, domains, summary,
                    when_to_use, common_exceptions, inductive_helpers, embedding
                ))
                FROM canonical_invariants
            ),
            (
                SELECT BIT_XOR(hash(
                    cluster_id, label, structural_hint, domain_hints, summary,
                    member_count, centroid
                ))
                FROM invariant_clusters
            ),
            (
                SELECT BIT_XOR(hash(invariant_id, cluster_id))
                FROM invariant_cluster_links
            ),
            (
                SELECT BIT_XOR(hash(binding_id, invariant_id, lean_module, lean_symbol))
                FROM lean_bindings
            )
        """
    ).fetchone()
    assert row is not None
    return tuple(row)


def _fetch_canonical_rows(conn: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT invariant_id, name, structural_pattern, domains, summary, when_to_use,
               common_exceptions, inductive_helpers, empirical_predicate_count, lean_symbols
        FROM v_agent_invariant_catalog
        ORDER BY invariant_id ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for inv_id, name, pattern, domains, summary, w2u, excs, helpers, emp, syms in rows:
        domains, w2u, excs, helpers, syms = (
            list(x or []) for x in (domains, w2u, excs, helpers, syms)
        )
        out.append(
            {
                "tier": "canonical",
                "id": inv_id,
                "name": name,
                "structural_pattern": pattern,
                "domains": domains,
                "summary": summary,
                "formalized": len(syms) > 0,
                "empirical_predicate_count": int(emp or 0),
                "lean_symbols": syms,
                "when_to_use": w2u,
                "common_exceptions": excs,
                "inductive_helpers": helpers,
                "card_text": " ".join(
                    [
                        inv_id, name, pattern or "", " ".join(domains), summary,
                        " ".join(w2u), " ".join(excs), " ".join(helpers),
                    ]
                ),
            }
        )  # fmt: skip
    return out


def _fetch_cluster_rows(conn: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT cluster_id, label, structural_hint, domain_hints, summary, member_count
        FROM v_agent_unmapped_clusters
        ORDER BY cluster_id ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for cid, label, hint, dom_hints, summary, member_count in rows:
        dom_hints = list(dom_hints or [])
        summary_str = summary or ""
        out.append(
            {
                "tier": "empirical_cluster",
                "id": cid,
                "name": label,
                "structural_pattern": hint,
                "domains": dom_hints,
                "summary": summary_str,
                "formalized": False,
                "empirical_predicate_count": int(member_count or 0),
                "lean_symbols": [],
                "when_to_use": [],
                "common_exceptions": [],
                "inductive_helpers": [],
                "card_text": " ".join(
                    [cid, label, hint or "", " ".join(dom_hints), summary_str]
                ),
            }
        )
    return out


def _record_txid(conn: duckdb.DuckDBPyConnection) -> int | None:
    pair = _txid_pair(conn)
    if pair is None:
        return None
    t1, t2 = pair
    return t2 if t2 == t1 + 1 else None


def _get_snapshot(
    conn: duckdb.DuckDBPyConnection,
    *,
    need_clusters: bool,
) -> _CatalogSnapshot:
    """Return a fresh cached `_CatalogSnapshot` for `conn`, rebuilding on any table change."""
    with _CACHE_LOCK:
        snap = _INDEX_CACHE.get(conn)

    if snap is not None and snap.last_txid is not None:
        pair = _txid_pair(conn)
        if pair is not None and pair[0] == snap.last_txid + 1 and pair[1] == pair[0] + 1:
            if need_clusters and snap.clusters is None:
                snap.clusters = _TierIndex(_fetch_cluster_rows(conn))
                snap.last_txid = _record_txid(conn)
            else:
                snap.last_txid = pair[1]
            return snap

    fp = _catalog_fingerprint(conn)
    if snap is not None and snap.fingerprint == fp:
        if need_clusters and snap.clusters is None:
            snap.clusters = _TierIndex(_fetch_cluster_rows(conn))
        snap.last_txid = _record_txid(conn)
        return snap

    canonical = _TierIndex(_fetch_canonical_rows(conn))
    clusters = _TierIndex(_fetch_cluster_rows(conn)) if need_clusters else None
    new_snap = _CatalogSnapshot(
        fingerprint=fp,
        last_txid=_record_txid(conn),
        canonical=canonical,
        clusters=clusters,
    )
    with _CACHE_LOCK:
        _INDEX_CACHE[conn] = new_snap
    return new_snap


def _get_vector_index(
    conn: duckdb.DuckDBPyConnection,
    snap: _CatalogSnapshot,
    tier: str,
    dim: int,
) -> DenseCandidateIndex:
    """Lazily load embeddings/centroids of length `dim` for `tier` into a cached index."""
    tier_index = snap.canonical if tier == "canonical" else snap.clusters
    assert tier_index is not None
    cached = tier_index.vec_indexes.get(dim)
    if cached is not None:
        return cached

    id_to_pos = {item["id"]: pos for pos, item in enumerate(tier_index.items)}
    if tier == "canonical":
        rows = conn.execute(
            """
            SELECT invariant_id, embedding
            FROM v_agent_invariant_catalog
            WHERE embedding IS NOT NULL AND length(embedding) = ?
            ORDER BY invariant_id ASC
            """,
            [dim],
        ).fetchall()
        use_hnsw: bool | None = False
    else:
        rows = conn.execute(
            """
            SELECT cluster_id, centroid
            FROM v_agent_unmapped_clusters
            WHERE centroid IS NOT NULL AND length(centroid) = ?
            ORDER BY cluster_id ASC
            """,
            [dim],
        ).fetchall()
        use_hnsw = None

    doc_indices: list[int] = []
    vectors: list[list[float]] = []
    for item_id, vec in rows:
        pos = id_to_pos.get(item_id)
        if pos is not None and vec is not None:
            doc_indices.append(pos)
            vectors.append(vec)
    vindex = DenseCandidateIndex(doc_indices, vectors, dim, use_hnsw=use_hnsw)
    tier_index.vec_indexes[dim] = vindex
    # Refresh last_txid because loading vectors executed a SELECT on `conn`.
    snap.last_txid = _record_txid(conn)
    return vindex


def card_texts(
    conn: duckdb.DuckDBPyConnection,
    *,
    include_unmapped_clusters: bool = False,
) -> dict[str, str]:
    """Return `{item_id: card text}` exactly as the ranker indexes it (for baselines/audits)."""
    snap = _get_snapshot(conn, need_clusters=include_unmapped_clusters)
    out = {item["id"]: item["card_text"] for item in snap.canonical.items}
    if include_unmapped_clusters and snap.clusters is not None:
        out.update({item["id"]: item["card_text"] for item in snap.clusters.items})
    return out


def suggest_invariants(
    conn: duckdb.DuckDBPyConnection,
    query_text: str,
    *,
    query_embedding: list[float] | None = None,
    domain: str | None = None,
    structural_pattern: str | None = None,
    include_unmapped_clusters: bool = True,
    limit: int = 10,
    expand_concepts: bool = True,
    candidate_pool: int | None = DEFAULT_CANDIDATE_POOL,
) -> dict[str, Any]:
    """Rank catalog items for a code/DDL/spec snippet using two-stage retrieval.

    **Stage 1 (candidate generation, cached per connection snapshot):**

    * All Tier 1 canonical cards matching the filters are always retained (small fixed count).
    * For Tier 2 unmapped clusters (`include_unmapped_clusters=True`), an in-memory inverted
      postings index pulls up to `max(candidate_pool, limit)` filter-matching clusters ranked
      by exact BM25 upper bound (`candidate_pool=None` keeps every cluster with positive
      lexical overlap). Documents sharing zero terms with the query are skipped.
    * When a Python caller passes `query_embedding` (the CLI and MCP server never do), Stage 1
      unions the lexical pool with the top `max(candidate_pool, limit)` dense cosine neighbors
      via `DenseCandidateIndex` (`hnswlib` HNSW when installed and `N >= HNSW_MIN_ITEMS`,
      vectorized NumPy cosine fallback otherwise).

    **Stage 2 (exact rescoring & tier-calibrated ranking):**

    * `bm25_score`: exact raw BM25 of the query's identifier tokens against the card text,
      rescaled across tiers so a unique term carries the same IDF weight in both tiers.
    * `score = e / (e + SCORE_HALF_SATURATION)`, a fixed squash to `[0, 1)` where `e` is
      `bm25_score * _length_scale(weights)` (unchanged up to `QUERY_SIZE_REFERENCE`, scaled by
      `sqrt(QUERY_SIZE_REFERENCE / size)` above it). Raw `score` and `bm25_score` are never
      adjusted for tier thresholds or filters.
    * With `query_embedding`, `score = 0.7 * lexical + 0.3 * cosine`.
    * A hit is `confident` when `lexical >= confidence_threshold_for(tier, n_clusters=N)`:
      `CONFIDENCE_THRESHOLD` (`0.5`) for canonical cards, `CLUSTER_CONFIDENCE_THRESHOLD`
      (`0.59`) for Tier 2 clusters up to `CLUSTER_COUNT_REFERENCE` (`167`), and logarithmically
      scaled in evidence space above `167` to control multiple-comparisons false positives.
    * Cross-tier ordering places confident hits before unconfident leads on lexical queries
      (so an unconfident Tier 2 cluster can never displace a confident Tier 1 canonical card).
      Once a Tier 2 cluster clears its multiple-comparisons confidence bar `t_2(N)`, confident
      hits across both tiers compare by raw `score`. Among unconfident leads, when the top
      canonical hit is corroborated by at least two matched terms (`len(matched_terms) >= 2`),
      Tier 2 leads are placed on the canonical evidence scale via
      `calibrated_lexical_score(e, tier, n_clusters=N)` (`e / e*_tier(N)`), preventing
      incidental large-pool cluster matches from outranking multi-term canonical leads; when no
      canonical lead matches two or more terms, unconfident leads compare by raw `score` so
      single-term stray canonical overlaps do not displace multi-term Tier 2 matches. In both
      regimes `length_scale` cancels out across tiers and raw `score` stays monotonic within
      each tier. Exact ties break by `autogram_score`, `canonical` tier, `formalized`,
      `empirical_predicate_count`, and `item_id`.
    """
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError(f"limit must be an integer, got {type(limit).__name__}")
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}")
    if candidate_pool is not None:
        if isinstance(candidate_pool, bool) or not isinstance(candidate_pool, int):
            raise TypeError(
                f"candidate_pool must be an integer or None, got {type(candidate_pool).__name__}"
            )
        if candidate_pool < 1:
            raise ValueError(f"candidate_pool must be >= 1, got {candidate_pool}")
    if not isinstance(query_text, str):
        raise TypeError(f"query_text must be a string, got {type(query_text).__name__}")
    domain = _check_filter("domain", domain)
    structural_pattern = _check_filter("structural_pattern", structural_pattern)

    report: dict[str, Any] = {
        "results": [],
        "no_confident_match": True,
        "confidence_threshold": CONFIDENCE_THRESHOLD,
    }
    query = _analyze(query_text, expand_concepts=expand_concepts)
    if not query.terms and query_embedding is None:
        return report

    weights = _query_weights(query)
    length_scale = _length_scale(weights)
    surface = query.surface
    literal_terms = [t for t in weights if not t.startswith(_CONCEPT_PREFIX)]

    snap = _get_snapshot(conn, need_clusters=include_unmapped_clusters)
    canon_items = snap.canonical.items
    canon_corpus = snap.canonical.corpus(expand_concepts) if canon_items else None
    canonical_unit = (
        min(canon_corpus.unit_idf, _UNIT_IDF_REFERENCE) if canon_corpus is not None else None
    )
    n_clusters = len(snap.clusters.items) if (include_unmapped_clusters and snap.clusters) else 0
    cluster_threshold = confidence_threshold_for("empirical_cluster", n_clusters=n_clusters)
    if include_unmapped_clusters:
        report["cluster_confidence_threshold"] = round(cluster_threshold, 4)

    dim = len(query_embedding) if query_embedding is not None else 0
    pool_size = None if candidate_pool is None else max(candidate_pool, limit)

    hits: list[QueryHit] = []

    def _score_tier(
        tier_name: str,
        tier_index: _TierIndex,
        *,
        prune: bool,
        calibrate_unconfident: bool = False,
    ) -> None:
        if not tier_index.items:
            return
        allowed = tier_index.allowed_indices(domain, structural_pattern)
        if allowed is not None and not allowed:
            return

        corpus = tier_index.corpus(expand_concepts)
        tier_scale = 1.0
        if canonical_unit is not None and corpus.unit_idf > 0:
            tier_scale = canonical_unit / corpus.unit_idf
        tier_threshold = (
            cluster_threshold if tier_name == "empirical_cluster" else CONFIDENCE_THRESHOLD
        )

        vindex: DenseCandidateIndex | None = None
        q_unit = None
        if query_embedding is not None and dim > 0:
            vindex = _get_vector_index(conn, snap, tier_name, dim)
            if vindex.size > 0:
                q_unit = vindex.normalize_query(query_embedding)

        if not prune:
            # Tier 1 canonical cards: retain all filter-matching cards (never pruned).
            if allowed is None:
                positions: list[int] | range = range(len(tier_index.items))
            else:
                positions = sorted(allowed)
        else:
            lex_cands = corpus.candidate_indices(weights, pool_size=pool_size, allowed=allowed)
            if vindex is not None and q_unit is not None:
                vec_k = len(tier_index.items) if pool_size is None else pool_size
                vec_cands = vindex.top_k(query_embedding, vec_k, allowed=allowed, q_unit=q_unit)  # type: ignore[arg-type]
                if vec_cands:
                    positions = sorted(set(lex_cands) | set(vec_cands))
                else:
                    positions = lex_cands
            else:
                positions = lex_cands

        for pos in positions:
            item = tier_index.items[pos]
            bm25_raw, matched = corpus.score(weights, query.triggers, pos) if weights else (0.0, [])
            bm25_val = bm25_raw * tier_scale
            evidence = bm25_val * length_scale
            lexical = evidence / (evidence + SCORE_HALF_SATURATION)
            vec_val = vindex.exact_similarity(pos, q_unit) if vindex is not None else 0.0
            combined = lexical if query_embedding is None else 0.7 * lexical + 0.3 * vec_val
            if combined <= 0.0:
                continue

            is_confident = lexical >= tier_threshold
            if tier_name == "empirical_cluster" and not is_confident and calibrate_unconfident:
                cal_lex = calibrated_lexical_score(evidence, tier_name, n_clusters=n_clusters)
            else:
                cal_lex = lexical
            rank_score = cal_lex if query_embedding is None else 0.7 * cal_lex + 0.3 * vec_val

            if matched:
                covered = {t for t in matched if not t.startswith(_CONCEPT_PREFIX)}
                covered.update(
                    _stem(tok)
                    for t in matched
                    if t.startswith(_CONCEPT_PREFIX)
                    for tok in surface[t].split()
                )
                coverage = len(covered.intersection(literal_terms)) / max(len(literal_terms), 1)
            else:
                coverage = 0.0

            hits.append(
                QueryHit(
                    tier=item["tier"],
                    item_id=item["id"],
                    name=item["name"],
                    structural_pattern=item["structural_pattern"],
                    domains=list(item["domains"]),
                    summary=item["summary"],
                    formalized=item["formalized"],
                    empirical_predicate_count=item["empirical_predicate_count"],
                    lean_symbols=list(item["lean_symbols"]),
                    when_to_use=list(item["when_to_use"]),
                    common_exceptions=list(item["common_exceptions"]),
                    inductive_helpers=list(item["inductive_helpers"]),
                    score=combined,
                    bm25_score=bm25_val,
                    autogram_score=coverage,
                    vector_score=vec_val,
                    confident=is_confident,
                    matched_terms=_matched_surface_terms(matched, surface) if matched else [],
                    rank_score=rank_score,
                )
            )

    _score_tier("canonical", snap.canonical, prune=False)
    canon_corroborated = False
    if hits:
        best_canon = min(
            hits,
            key=lambda h: (
                -h.bm25_score,
                -h.autogram_score,
                0 if h.formalized else 1,
                -h.empirical_predicate_count,
                h.item_id,
            ),
        )
        canon_corroborated = len(best_canon.matched_terms) >= 2
    if include_unmapped_clusters and snap.clusters is not None:
        _score_tier(
            "empirical_cluster",
            snap.clusters,
            prune=True,
            calibrate_unconfident=canon_corroborated,
        )

    lexical_only = query_embedding is None
    hits.sort(
        key=lambda h: (
            (0 if h.confident else 1) if lexical_only else 0,
            -h.rank_score,
            -h.autogram_score,
            0 if h.tier == "canonical" else 1,
            0 if h.formalized else 1,
            -h.empirical_predicate_count,
            h.item_id,
        )
    )
    # `no_confident_match` reflects the returned `top` slice so callers never observe
    # `no_confident_match=False` when every hit in `results` has `confident=False`.
    top = hits[:limit]
    report["results"] = [h.to_dict() for h in top]
    report["no_confident_match"] = not any(h.confident for h in top)
    return report


def hybrid_query(
    conn: duckdb.DuckDBPyConnection,
    query_text: str,
    *,
    query_embedding: list[float] | None = None,
    domain: str | None = None,
    structural_pattern: str | None = None,
    include_unmapped_clusters: bool = True,
    limit: int = 10,
    candidate_pool: int | None = DEFAULT_CANDIDATE_POOL,
) -> list[dict[str, Any]]:
    """Run hybrid Autogram + BM25 + optional cosine-similarity retrieval across both tiers.

    Returns the ranked hits of `suggest_invariants` (which also reports
    `no_confident_match`). Each hit carries a `score` on one scale for every query, whatever
    its length, a `confident` flag and the `matched_terms` that produced it. An empty query
    returns no hits.
    """
    return suggest_invariants(
        conn,
        query_text,
        query_embedding=query_embedding,
        domain=domain,
        structural_pattern=structural_pattern,
        include_unmapped_clusters=include_unmapped_clusters,
        limit=limit,
        candidate_pool=candidate_pool,
    )["results"]
