"""Hybrid local-first retrieval and DuckDB VSS helpers for invariant-db."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import duckdb

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "into",
        "have",
        "has",
        "are",
        "was",
        "were",
        "not",
        "let",
        "const",
        "var",
        "def",
        "fn",
        "func",
        "function",
        "pub",
        "public",
        "private",
        "return",
        "true",
        "false",
        "none",
        "null",
        "self",
        "cls",
        "state",
        "act",
        "type",
        "int",
        "str",
        "string",
        "bool",
        "float",
        "uint",
        "uint256",
        "int64",
        "varchar",
        "if",
        "else",
        "elif",
        "while",
        "match",
        "struct",
        "class",
        "enum",
        "impl",
        "import",
        "assert",
        "require",
    }
)

DOMAIN_SIGNAL_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ledger": (
        "balance",
        "balances",
        "amount",
        "debit",
        "credit",
        "transfer",
        "mint",
        "burn",
        "supply",
        "fee",
        "clearing",
        "ledger",
        "account",
        "escrow",
        "hold",
        "reserved",
        "deposit",
        "withdraw",
    ),
    "auth": (
        "auth",
        "role",
        "roles",
        "rbac",
        "tenant",
        "permission",
        "permissions",
        "privilege",
        "capability",
        "scope",
        "acl",
        "policy",
        "principal",
        "admin",
        "owner",
        "revoke",
        "session",
        "token",
    ),
    "workflow": (
        "status",
        "state",
        "workflow",
        "transition",
        "stage",
        "phase",
        "order",
        "fulfill",
        "cancel",
        "terminal",
        "retry",
        "webhook",
        "idempotency",
        "step",
        "lifecycle",
    ),
    "allocation": (
        "alloc",
        "allocate",
        "allocation",
        "capacity",
        "quota",
        "limit",
        "inventory",
        "stock",
        "available",
        "reserved",
        "consumed",
        "booking",
        "slot",
        "interval",
        "overlap",
        "disjoint",
        "seat",
        "lock",
    ),
    "consensus": (
        "quorum",
        "vote",
        "votes",
        "ballot",
        "epoch",
        "term",
        "leader",
        "replica",
        "commit",
        "prepare",
        "proposal",
        "consensus",
        "view",
        "seq",
        "raft",
        "paxos",
        "validator",
    ),
    "storage": (
        "index",
        "cache",
        "dirty",
        "evict",
        "flush",
        "wal",
        "log",
        "append",
        "offset",
        "encode",
        "decode",
        "serialize",
        "deserialize",
        "codec",
        "roundtrip",
        "checksum",
        "foreign",
        "ref",
    ),
}


def tokenize_identifier(ident: str) -> list[str]:
    """Split snake_case and camelCase identifiers into normalized lowercase tokens."""
    parts: list[str] = []
    for chunk in ident.split("_"):
        if not chunk:
            continue
        for sub in _CAMEL_SPLIT_RE.split(chunk):
            low = sub.lower()
            if len(low) >= 2 and low not in _STOPWORDS:
                parts.append(low)
    return parts


def extract_code_signals(text: str) -> dict[str, list[str]]:
    """Extract Autogram identifier tokens and domain hints from code, DDL, or prose."""
    raw_idents = _IDENT_RE.findall(text)
    tokens: list[str] = []
    seen_tokens: set[str] = set()
    for ident in raw_idents:
        for tok in tokenize_identifier(ident):
            if tok not in seen_tokens:
                seen_tokens.add(tok)
                tokens.append(tok)

    token_set = set(tokens)
    domain_hints: list[str] = []
    for domain, kws in DOMAIN_SIGNAL_KEYWORDS.items():
        if token_set.intersection(kws):
            domain_hints.append(domain)

    return {
        "tokens": tokens,
        "domain_hints": domain_hints,
    }


def _tokenize_doc(text: str) -> list[str]:
    raw = _IDENT_RE.findall(text)
    out: list[str] = []
    for ident in raw:
        out.extend(tokenize_identifier(ident))
    return out


def _bm25_scores(query_tokens: list[str], docs: list[list[str]]) -> list[float]:
    if not docs or not query_tokens:
        return [0.0] * len(docs)
    n_docs = len(docs)
    avgdl = sum(len(d) for d in docs) / max(n_docs, 1)
    k1 = 1.5
    b = 0.75

    df: Counter[str] = Counter()
    for doc in docs:
        for tok in set(doc):
            df[tok] += 1

    scores: list[float] = []
    q_unique = list(dict.fromkeys(query_tokens))
    for doc in docs:
        tf = Counter(doc)
        dl = len(doc)
        score = 0.0
        for q in q_unique:
            if q not in tf:
                continue
            idf = math.log(1.0 + (n_docs - df[q] + 0.5) / (df[q] + 0.5))
            freq = tf[q]
            denom = freq + k1 * (1.0 - b + b * (dl / max(avgdl, 1.0)))
            score += idf * (freq * (k1 + 1.0)) / max(denom, 1e-9)
        scores.append(score)

    max_score = max(scores, default=0.0)
    if max_score > 0:
        return [s / max_score for s in scores]
    return scores


def materialize_vss_table(
    conn: duckdb.DuckDBPyConnection,
    source_table: str,
    dim: int,
    target_table: str | None = None,
    create_hnsw: bool = False,
) -> dict[str, Any]:
    """Materialize a fixed-dimension `FLOAT[dim]` projection table for DuckDB VSS HNSW."""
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
    dest = target_table or f"{source_table}_vss_{dim}"

    conn.execute(f"DROP TABLE IF EXISTS {dest}")
    conn.execute(
        f"""
        CREATE TABLE {dest} (
            {pk_col} VARCHAR PRIMARY KEY,
            vec FLOAT[{dim}] NOT NULL
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO {dest} ({pk_col}, vec)
        SELECT {pk_col}, {vec_col}::FLOAT[{dim}]
        FROM {source_table}
        WHERE {vec_col} IS NOT NULL
          AND length({vec_col}) = {dim}
        """
    )

    row = conn.execute(f"SELECT COUNT(*) FROM {dest}").fetchone()
    row_count = int(row[0]) if row else 0

    hnsw_created = False
    hnsw_error: str | None = None
    if create_hnsw and row_count > 0:
        try:
            conn.execute("INSTALL vss")
            conn.execute("LOAD vss")
            conn.execute(
                f"CREATE INDEX idx_{dest}_hnsw ON {dest} USING HNSW (vec) WITH (metric = 'cosine')"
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


@dataclass
class QueryHit:
    """Single ranked hit from hybrid SQL + Autogram + vector search."""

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
            "bm25_score": round(self.bm25_score, 4),
            "autogram_score": round(self.autogram_score, 4),
            "vector_score": round(self.vector_score, 4),
        }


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
    """Run hybrid Autogram + BM25 + optional cosine-similarity retrieval across both tiers."""
    signals = extract_code_signals(query_text)
    query_tokens = signals["tokens"] or _tokenize_doc(query_text)
    inferred_domains = set(signals["domain_hints"])

    # Tier 1: canonical invariants
    t1_filters: list[str] = []
    t1_params: list[Any] = []
    if domain:
        t1_filters.append("list_contains(domains, ?)")
        t1_params.append(domain)
    if structural_pattern:
        t1_filters.append("structural_pattern = ?")
        t1_params.append(structural_pattern)

    where_t1 = f"WHERE {' AND '.join(t1_filters)}" if t1_filters else ""
    vec_expr_t1 = "0.0::DOUBLE AS vec_sim"
    t1_select_params: list[Any] = []
    if query_embedding is not None:
        vec_dim = len(query_embedding)
        vec_expr_t1 = (
            f"CASE WHEN embedding IS NOT NULL AND length(embedding) = {vec_dim} "
            "THEN COALESCE(list_cosine_similarity(embedding, ?::FLOAT[]), 0.0) "
            "ELSE 0.0 END AS vec_sim"
        )
        t1_select_params.append(query_embedding)

    t1_rows = conn.execute(
        f"""
        SELECT
            invariant_id,
            name,
            structural_pattern,
            domains,
            summary,
            when_to_use,
            common_exceptions,
            inductive_helpers,
            empirical_predicate_count,
            lean_symbols,
            {vec_expr_t1}
        FROM v_agent_invariant_catalog
        {where_t1}
        """,
        t1_select_params + t1_params,
    ).fetchall()

    candidates: list[dict[str, Any]] = []
    docs: list[list[str]] = []

    for row in t1_rows:
        (
            inv_id,
            name,
            pattern,
            domains,
            summary,
            when_to_use,
            common_exceptions,
            inductive_helpers,
            emp_count,
            lean_syms,
            vec_sim,
        ) = row
        domains = domains or []
        when_to_use = when_to_use or []
        common_exceptions = common_exceptions or []
        inductive_helpers = inductive_helpers or []
        lean_syms = lean_syms or []
        card_text = " ".join(
            [
                inv_id,
                name,
                pattern or "",
                " ".join(domains),
                summary,
                " ".join(when_to_use),
                " ".join(common_exceptions),
                " ".join(inductive_helpers),
            ]
        )
        doc_tokens = _tokenize_doc(card_text)
        docs.append(doc_tokens)
        candidates.append(
            {
                "tier": "canonical",
                "id": inv_id,
                "name": name,
                "structural_pattern": pattern,
                "domains": domains,
                "summary": summary,
                "formalized": len(lean_syms) > 0,
                "empirical_predicate_count": int(emp_count or 0),
                "lean_symbols": lean_syms,
                "when_to_use": when_to_use,
                "common_exceptions": common_exceptions,
                "inductive_helpers": inductive_helpers,
                "doc_tokens": set(doc_tokens),
                "vec_sim": max(0.0, float(vec_sim or 0.0)),
            }
        )

    # Tier 2: unmapped empirical clusters
    if include_unmapped_clusters:
        t2_filters: list[str] = []
        t2_params: list[Any] = []
        if domain:
            t2_filters.append("list_contains(domain_hints, ?)")
            t2_params.append(domain)
        if structural_pattern:
            t2_filters.append("structural_hint = ?")
            t2_params.append(structural_pattern)

        where_t2 = f"WHERE {' AND '.join(t2_filters)}" if t2_filters else ""
        vec_expr_t2 = "0.0::DOUBLE AS vec_sim"
        t2_select_params: list[Any] = []
        if query_embedding is not None:
            vec_dim = len(query_embedding)
            vec_expr_t2 = (
                f"CASE WHEN centroid IS NOT NULL AND length(centroid) = {vec_dim} "
                "THEN COALESCE(list_cosine_similarity(centroid, ?::FLOAT[]), 0.0) "
                "ELSE 0.0 END AS vec_sim"
            )
            t2_select_params.append(query_embedding)

        t2_rows = conn.execute(
            f"""
            SELECT
                cluster_id,
                label,
                structural_hint,
                domain_hints,
                summary,
                member_count,
                {vec_expr_t2}
            FROM v_agent_unmapped_clusters
            {where_t2}
            """,
            t2_select_params + t2_params,
        ).fetchall()

        for row in t2_rows:
            cid, label, hint, dom_hints, summary, member_count, vec_sim = row
            dom_hints = dom_hints or []
            summary_str = summary or ""
            card_text = " ".join([cid, label, hint or "", " ".join(dom_hints), summary_str])
            doc_tokens = _tokenize_doc(card_text)
            docs.append(doc_tokens)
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
                    "doc_tokens": set(doc_tokens),
                    "vec_sim": max(0.0, float(vec_sim or 0.0)),
                }
            )

    bm25 = _bm25_scores(query_tokens, docs)
    query_token_set = set(query_tokens)

    hits: list[QueryHit] = []
    for item, bm25_val in zip(candidates, bm25, strict=True):
        overlap = len(query_token_set.intersection(item["doc_tokens"]))
        autogram_val = overlap / max(len(query_token_set), 1)
        if inferred_domains.intersection(item["domains"]):
            autogram_val = min(1.0, autogram_val + 0.25)

        vec_val = item["vec_sim"]
        tier_boost = 0.08 if item["tier"] == "canonical" else 0.0

        if query_embedding is not None:
            combined = 0.45 * bm25_val + 0.25 * autogram_val + 0.30 * vec_val + tier_boost
        else:
            combined = 0.65 * bm25_val + 0.35 * autogram_val + tier_boost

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
                autogram_score=autogram_val,
                vector_score=vec_val,
            )
        )

    hits.sort(
        key=lambda h: (
            -h.score,
            -h.empirical_predicate_count,
            0 if h.formalized else 1,
            h.item_id,
        )
    )
    return [h.to_dict() for h in hits[:limit]]
