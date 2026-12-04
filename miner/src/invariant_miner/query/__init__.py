"""Hybrid local-first retrieval and DuckDB VSS helpers for invariant-db.

The ranker is lexical: identifier tokens, a small concept lexicon and BM25 implemented in
pure Python (the DuckDB FTS extension is not used). Cosine similarity is applied only when
a caller passes `query_embedding`; nothing in this package embeds queries.
"""

from __future__ import annotations

from invariant_miner.query.bm25 import (
    CLUSTER_CONFIDENCE_THRESHOLD,
    CONCEPT_WEIGHT,
    CONFIDENCE_THRESHOLD,
    GENERIC_WEIGHT,
    QUERY_SIZE_REFERENCE,
    SCORE_HALF_SATURATION,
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
    QueryHit,
    card_texts,
    hybrid_query,
    suggest_invariants,
)
from invariant_miner.query.tokens import (
    DOMAIN_SIGNAL_KEYWORDS,
    card_tokens,
    extract_code_signals,
    tokenize_identifier,
)
from invariant_miner.query.vss import materialize_vss_table

__all__ = [
    "CLUSTER_CONFIDENCE_THRESHOLD",
    "CONCEPT_LEXICON",
    "CONCEPT_WEIGHT",
    "CONFIDENCE_THRESHOLD",
    "DOMAIN_SIGNAL_KEYWORDS",
    "GENERIC_CODE_WORDS",
    "GENERIC_WEIGHT",
    "QUERY_SIZE_REFERENCE",
    "SCORE_HALF_SATURATION",
    "QueryHit",
    "card_texts",
    "card_tokens",
    "confidence_threshold_for",
    "extract_code_signals",
    "hybrid_query",
    "materialize_vss_table",
    "suggest_invariants",
    "tokenize_identifier",
]
