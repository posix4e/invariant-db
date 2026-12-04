"""Hybrid Autogram + BM25 + optional vector ranker across canonical and cluster tiers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import duckdb

from invariant_miner.query.bm25 import (
    CONFIDENCE_THRESHOLD,
    SCORE_HALF_SATURATION,
    _Bm25Corpus,
    _length_scale,
    _matched_surface_terms,
    _query_weights,
    confidence_threshold_for,
)
from invariant_miner.query.lexicon import _CONCEPT_PREFIX, _analyze, _stem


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


def _fetch_candidates(
    conn: duckdb.DuckDBPyConnection,
    *,
    query_embedding: list[float] | None,
    include_unmapped_clusters: bool,
) -> list[dict[str, Any]]:
    """Load every searchable card (both tiers) with its optional cosine similarity."""

    def vec_expr(column: str) -> tuple[str, list[Any]]:
        if query_embedding is None:
            return "0.0::DOUBLE AS vec_sim", []
        dim = len(query_embedding)
        sql = (
            f"CASE WHEN {column} IS NOT NULL AND length({column}) = {dim} "
            f"THEN COALESCE(list_cosine_similarity({column}, ?::FLOAT[]), 0.0) "
            "ELSE 0.0 END AS vec_sim"
        )
        return sql, [query_embedding]

    candidates: list[dict[str, Any]] = []
    expr, params = vec_expr("embedding")
    rows = conn.execute(
        f"""
        SELECT invariant_id, name, structural_pattern, domains, summary, when_to_use,
               common_exceptions, inductive_helpers, empirical_predicate_count, lean_symbols,
               {expr}
        FROM v_agent_invariant_catalog
        ORDER BY invariant_id ASC
        """,
        params,
    ).fetchall()
    for inv_id, name, pattern, domains, summary, w2u, excs, helpers, emp, syms, vec in rows:
        domains, w2u, excs, helpers, syms = (
            list(x or []) for x in (domains, w2u, excs, helpers, syms)
        )
        candidates.append(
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
                    [inv_id, name, pattern or "", " ".join(domains), summary, " ".join(w2u),
                     " ".join(excs), " ".join(helpers)]
                ),
                "vec_sim": max(0.0, float(vec or 0.0)),
            }
        )  # fmt: skip

    if include_unmapped_clusters:
        expr, params = vec_expr("centroid")
        rows = conn.execute(
            f"""
            SELECT cluster_id, label, structural_hint, domain_hints, summary, member_count, {expr}
            FROM v_agent_unmapped_clusters
            ORDER BY cluster_id ASC
            """,
            params,
        ).fetchall()
        for cid, label, hint, dom_hints, summary, member_count, vec in rows:
            dom_hints = list(dom_hints or [])
            summary_str = summary or ""
            candidates.append(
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
                    "vec_sim": max(0.0, float(vec or 0.0)),
                }
            )
    return candidates


def card_texts(
    conn: duckdb.DuckDBPyConnection,
    *,
    include_unmapped_clusters: bool = False,
) -> dict[str, str]:
    """Return `{item_id: card text}` exactly as the ranker indexes it (for baselines/audits)."""
    candidates = _fetch_candidates(
        conn, query_embedding=None, include_unmapped_clusters=include_unmapped_clusters
    )
    return {item["id"]: item["card_text"] for item in candidates}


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
) -> dict[str, Any]:
    """Rank catalog items for a code/DDL/spec snippet and say whether any match is confident.

    Scoring is the same function on every query, so scores are comparable across queries:

    * `bm25_score`: raw BM25 of the query's identifier tokens against the item's card text.
      Tokens are split by `tokenize_identifier` and lightly stemmed. Words in
      `GENERIC_CODE_WORDS` count at `GENERIC_WEIGHT`; a token the card lacks can still match
      through a `CONCEPT_LEXICON` synonym at `CONCEPT_WEIGHT`. Document statistics come from
      all cards of the item's tier, never from the query or its filters, and Tier 2 scores
      are rescaled so that a term unique to one card weighs the same in both tiers. It is
      a sum over the query's terms and so grows with the amount of text.
    * `score = e / (e + SCORE_HALF_SATURATION)`, a fixed squash to [0, 1), where `e` is
      `bm25_score` scaled for the size of the query: unchanged up to `QUERY_SIZE_REFERENCE`
      and multiplied by `sqrt(QUERY_SIZE_REFERENCE / size)` above it (see the comment on
      that constant). The scale is the same for every hit of a query, so it never changes
      their lexical order. No tier gets a bonus.
    * With `query_embedding`, `score = 0.7 * lexical + 0.3 * cosine`. The CLI and the MCP
      server never pass an embedding; this path is for API users who bring their own model.
    * `autogram_score` is the share of the query's identifier tokens found in the card
      (directly or through a concept). It is reported for inspection and breaks ties.
    * `matched_terms` lists the evidence: literal tokens, then `token~concept` synonym hits.

    A hit is `confident` when its lexical score reaches the threshold of its tier:
    `CONFIDENCE_THRESHOLD` for a canonical card, the stricter `CLUSTER_CONFIDENCE_THRESHOLD`
    for a Tier 2 cluster. There are many more clusters than cards, so the best of them
    scores higher on unrelated code; the higher bar keeps the query as a whole as rarely
    confident by accident with clusters as without. Scores and ranks are not adjusted, so
    a cluster that is not confident can be listed above a canonical card that is: read the
    flag, not the position. `confidence_threshold` in the result is the canonical one.

    Items with no evidence at all are not returned, so an empty or unrelated query returns
    no hits. `no_confident_match` is true when no returned hit is confident; whatever is
    returned then is a list of low-confidence leads, not suggestions.

    Because of the size scaling, unrelated code is no more likely to be called confident
    at 200 lines than at 6. The cost is that a few relevant lines inside a long unrelated
    file usually stay below the threshold: pass the relevant function, not the file.
    """
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError(f"limit must be an integer, got {type(limit).__name__}")
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}")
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

    candidates = _fetch_candidates(
        conn,
        query_embedding=query_embedding,
        include_unmapped_clusters=include_unmapped_clusters,
    )
    by_tier: dict[str, list[int]] = {}
    for idx, item in enumerate(candidates):
        by_tier.setdefault(item["tier"], []).append(idx)
    corpora = {
        tier: _Bm25Corpus(
            [
                _analyze(candidates[i]["card_text"], expand_concepts=expand_concepts).terms
                for i in idxs
            ]
        )
        for tier, idxs in by_tier.items()
    }
    canonical_unit = corpora["canonical"].unit_idf if "canonical" in corpora else None

    hits: list[QueryHit] = []
    for tier, idxs in by_tier.items():
        corpus = corpora[tier]
        tier_scale = 1.0
        if canonical_unit is not None and corpus.unit_idf > 0:
            tier_scale = canonical_unit / corpus.unit_idf
        for pos, cand_idx in enumerate(idxs):
            item = candidates[cand_idx]
            if domain and domain not in item["domains"]:
                continue
            if structural_pattern and item["structural_pattern"] != structural_pattern:
                continue
            bm25_raw, matched = corpus.score(weights, query.triggers, pos)
            bm25_val = bm25_raw * tier_scale
            evidence = bm25_val * length_scale
            lexical = evidence / (evidence + SCORE_HALF_SATURATION)
            vec_val = item["vec_sim"]
            combined = lexical if query_embedding is None else 0.7 * lexical + 0.3 * vec_val
            if combined <= 0.0:
                continue

            covered = {t for t in matched if not t.startswith(_CONCEPT_PREFIX)}
            covered.update(
                _stem(tok)
                for t in matched
                if t.startswith(_CONCEPT_PREFIX)
                for tok in surface[t].split()
            )
            coverage = len(covered.intersection(literal_terms)) / max(len(literal_terms), 1)
            hits.append(
                QueryHit(
                    tier=item["tier"],
                    item_id=item["id"],
                    name=item["name"],
                    structural_pattern=item["structural_pattern"],
                    domains=item["domains"],
                    summary=item["summary"],
                    formalized=item["formalized"],
                    empirical_predicate_count=item["empirical_predicate_count"],
                    lean_symbols=item["lean_symbols"],
                    when_to_use=item["when_to_use"],
                    common_exceptions=item["common_exceptions"],
                    inductive_helpers=item["inductive_helpers"],
                    score=combined,
                    bm25_score=bm25_val,
                    autogram_score=coverage,
                    vector_score=vec_val,
                    confident=lexical >= confidence_threshold_for(item["tier"]),
                    matched_terms=_matched_surface_terms(matched, surface),
                )
            )

    hits.sort(
        key=lambda h: (
            -h.score,
            -h.autogram_score,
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
    )["results"]
