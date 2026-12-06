"""Hybrid local-first retrieval and DuckDB VSS helpers for invariant-db.

The ranker is lexical: identifier tokens, a small concept lexicon and two-stage BM25
(in-memory cached inverted index + exact Stage-2 rescoring) implemented in pure Python
(the DuckDB FTS extension is not used). Cosine similarity (optionally accelerated with
in-memory `hnswlib` HNSW when installed) is applied only when a caller passes
`query_embedding`; nothing in this package embeds queries.
"""

from __future__ import annotations

from invariant_miner.query.bm25 import (
    CLUSTER_CONFIDENCE_THRESHOLD,
    CLUSTER_COUNT_REFERENCE,
    CLUSTER_EVIDENCE_LOG_SLOPE,
    CONCEPT_WEIGHT,
    CONFIDENCE_THRESHOLD,
    GENERIC_WEIGHT,
    QUERY_SIZE_REFERENCE,
    SCORE_HALF_SATURATION,
    calibrated_lexical_score,
    confidence_threshold_for,
)
from invariant_miner.query.bm25 import _length_scale as _length_scale
from invariant_miner.query.bm25 import _query_weights as _query_weights
from invariant_miner.query.lexicon import _RANK_STOPWORDS as _RANK_STOPWORDS
from invariant_miner.query.lexicon import (
    CONCEPT_LEXICON,
    GENERIC_CODE_WORDS,
)
from invariant_miner.query.lexicon import _analyze as _analyze
from invariant_miner.query.ranker import (
    DEFAULT_CANDIDATE_POOL,
    QueryHit,
    card_texts,
    clear_index_cache,
    hybrid_query,
    suggest_invariants,
)
from invariant_miner.query.tokens import (
    DOMAIN_SIGNAL_KEYWORDS,
    card_tokens,
    extract_code_signals,
    tokenize_identifier,
)
from invariant_miner.query.vss import (
    HNSW_MIN_ITEMS,
    DenseCandidateIndex,
    materialize_vss_table,
)

__all__ = [
    "CLUSTER_CONFIDENCE_THRESHOLD",
    "CLUSTER_COUNT_REFERENCE",
    "CLUSTER_EVIDENCE_LOG_SLOPE",
    "CONCEPT_LEXICON",
    "CONCEPT_WEIGHT",
    "CONFIDENCE_THRESHOLD",
    "DEFAULT_CANDIDATE_POOL",
    "DOMAIN_SIGNAL_KEYWORDS",
    "GENERIC_CODE_WORDS",
    "GENERIC_WEIGHT",
    "HNSW_MIN_ITEMS",
    "QUERY_SIZE_REFERENCE",
    "SCORE_HALF_SATURATION",
    "DenseCandidateIndex",
    "QueryHit",
    "calibrated_lexical_score",
    "card_texts",
    "card_tokens",
    "clear_index_cache",
    "confidence_threshold_for",
    "extract_code_signals",
    "hybrid_query",
    "materialize_vss_table",
    "suggest_invariants",
    "tokenize_identifier",
]
