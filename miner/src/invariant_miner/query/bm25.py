"""BM25 scoring, inverted-index candidate generation, length normalization, and thresholds."""

from __future__ import annotations

import heapq
import math
from collections import Counter
from collections.abc import Sequence

from invariant_miner.query.lexicon import (
    _CONCEPT_PREFIX,
    _GENERIC_STEMS,
    _PHRASE_TRIGGER,
    _Analysis,
)

GENERIC_WEIGHT = 0.3

# Weight of a synonym (concept) match relative to a literal token match. Each query token is
# credited once per card: literally when the card contains it, otherwise through a concept.
CONCEPT_WEIGHT = 0.8

# `score = evidence / (evidence + SCORE_HALF_SATURATION)` maps the unbounded evidence to
# [0, 1) with a fixed constant. `evidence` is the BM25 sum scaled for query size (below).
SCORE_HALF_SATURATION = 4.0

# Length normalisation of the evidence.
#
# BM25 evidence is a sum over the query's distinct terms, so a longer query collects more
# of it whether or not a card applies. On code no card covers, each term has a small and
# roughly independent chance of hitting some card, which makes the best card's incidental
# evidence behave like the spread of a random sum: it grows as the square root of the
# query's size. Measured on windows of unrelated code from 6 to 400 lines, the median and
# the 95th percentile of `evidence / sqrt(size)` stay level while the raw evidence grows
# more than fourfold. The raw score therefore called 3-10% of 6-line windows confident
# and all 200-line ones.
#
# `size` is the summed weight of the query's distinct literal terms (a generic code word
# counts `GENERIC_WEIGHT`, as it does in the evidence). The evidence is multiplied by
# `sqrt(QUERY_SIZE_REFERENCE / size)` when `size` exceeds the reference, and left alone
# otherwise. This was preferred to the alternatives because:
#
# * dividing by `size` itself over-corrects: a long query that is on topic throughout gains
#   evidence in proportion to its size, and would never score above a short one;
# * a floor on `autogram_score` (coverage) is that same linear division, unweighted;
# * scoring the best window of a long query moves the problem: the maximum over k windows
#   of unrelated code still rises with k, so it needs its own correction for k.
#
# The scale depends only on the query, so the lexical order of the hits never changes
# (even across tiers under evidence-ratio ranking; see `calibrated_lexical_score` below).
# (With a `query_embedding`, which only the Python API accepts, the smaller lexical part of
# a long query leaves the cosine part relatively more say.) What changes is the size at
# which evidence counts as strong. A long query that is on topic throughout becomes more
# confident with length; a few relevant lines inside a long unrelated file do not reach the
# threshold, because at that size they cannot be told from incidental matches.
#
# The reference is the typical size of the benchmark's short fixtures, on which the
# threshold below is calibrated (their median is between 8 and 9). Queries up to that size
# score exactly as they did before normalisation, including one-word queries, whose
# evidence would otherwise be inflated by dividing by a small size.
QUERY_SIZE_REFERENCE = 8.0

# Minimum `score` for a hit to be reported as a confident match. Chosen on the benchmark's
# negative split: the lowest two-decimal value at which at most 5% of the negative fixtures
# still get a canonical hit at or above it. The benchmark recomputes that value on every
# run and reports it next to this constant (`calibration` in the output of
# `python benchmarks/eval_recall.py`, and benchmarks/RESULTS.md), together with what the
# threshold costs on positives. It is an in-sample choice on a small set.
#
# With length normalisation the rule gives a slightly lower value (0.47), because the
# larger negative fixtures now score lower. The constant is kept at 0.5 on purpose: the
# difference is one fixture out of 40, and on 6-line windows of unrelated code 0.47 let
# 6-8% through where 0.5 lets about 5%. The benchmark's `negative_long` split checks that
# this threshold holds from 25 to 200 lines; it is not used to choose it.
CONFIDENCE_THRESHOLD = 0.5

# Minimum `score` for a Tier 2 cluster hit (`tier == "empirical_cluster"`) at the reference
# catalog size (`CLUSTER_COUNT_REFERENCE = 167`) to be reported as confident. It is stricter
# than `CONFIDENCE_THRESHOLD` because of how many clusters there are, not because a single
# cluster's evidence is worth less per card.
#
# `no_confident_match` is a statement about the best of all candidates, and the canonical
# threshold is calibrated for the best of 20 canonical cards. The default query path also
# ranks the unmapped clusters (`N = 167` in git-tracked `data/`, and hundreds to 10,000+ in
# scaled out-of-git catalogs). The maximum of `N` incidental scores grows logarithmically in
# `N` (extreme-value scaling for exponential-tail BM25 evidence):
#
# * subsampling `N` in {20, 40, 80, 120, 167} from the committed Tier 2 clusters yields a
#   linear p95 evidence slope in `ln(N)` of `0.594` on the 40 short negatives and `0.582` on
#   the 300 independent `negative_long` windows (`CLUSTER_EVIDENCE_LOG_SLOPE = 0.60`);
# * for `N <= CLUSTER_COUNT_REFERENCE`, `confidence_threshold_for` returns exactly
#   `CLUSTER_CONFIDENCE_THRESHOLD` (`0.59`), never loosening below the compiled baseline;
# * for `N > CLUSTER_COUNT_REFERENCE`, the evidence threshold shifts right by
#   `e*_2(N) = e*(0.59) + CLUSTER_EVIDENCE_LOG_SLOPE * ln(N / CLUSTER_COUNT_REFERENCE)` and
#   maps back to `[0, 1)` via `t_2(N) = e*_2(N) / (e*_2(N) + SCORE_HALF_SATURATION)`:
#   `0.590` at N=167, `0.628` at N=878, `0.647` at N=2,361, `0.672` at N=10,000.
#
# Raw `score` and `bm25_score` are NEVER penalized: every hit retains its exact per-tier
# evidence score. On lexical queries, confident hits always precede unconfident leads so an
# unconfident Tier 2 cluster can never displace a confident Tier 1 canonical card; once a
# cluster clears `t_2(N)`, confident hits compare by raw `score`. Among unconfident leads,
# when the best canonical card is corroborated by at least two matched terms, Tier 2 leads
# are scaled via `calibrated_lexical_score` (`e * e*_1 / e*_tier(N)` squashed with
# `SCORE_HALF_SATURATION`); single-term stray canonical hits get no boost over multi-term
# Tier 2 clusters. Because `length_scale` multiplies `e` identically for both tiers, it
# cancels out within each group and never changes lexical hit order.
#
# The baseline value comes from the rule used for `CONFIDENCE_THRESHOLD`, applied to the
# default path as a whole at `CLUSTER_COUNT_REFERENCE`: the lowest two-decimal score at
# which at most 5% of the negative split gets a confident hit from either tier, the
# canonical tier keeping its own threshold. The benchmark recomputes it on every run
# (`calibration.clusters`) and shows, next to the measured rates, what one threshold for
# both tiers would give. It is not rounded up, because the stricter bar has a cost, which
# the benchmark's `cluster_positive` split measures on code a cluster does describe (see
# `benchmarks/RESULTS.md` for both mined member snippets and label-written snippets at 0.50
# vs 0.59).
#
# Applied this way the rule over-counts cluster errors. The negatives are only known to
# match no canonical card, and clusters describe checks generic enough to occur in them:
# fixture `neg-ind-19` rejects a version string that does not split into three parts, and
# the cluster it scored 0.58 on is "Split string has the expected number of parts". That
# one fixture is what puts the rule at 0.59. The benchmark records which clusters fairly
# describe each negative (`fair_clusters` in benchmarks/fixtures.json), and with such
# matches not counted the same rule gives 0.53. The constant is stricter than that rule
# requires. How far to lower it is a trade the benchmark quantifies and does not settle:
# its table of other Tier 2 thresholds (benchmarks/RESULTS.md) gives, for every value
# from 0.50 to 0.65, the unrelated code let through and the cluster matches kept. On the
# long negatives, where fair matches are not labelled, 2.7% of the windows were confident
# at 0.59, 3.7% at 0.56 and 5.0% at 0.53, which is the most the tests allow.
#
# The value depends on the number of clusters and on their vocabulary. Check it when
# `data/mined/` is regenerated; the benchmark tests bound the with-clusters rate.
CLUSTER_CONFIDENCE_THRESHOLD = 0.59
CLUSTER_COUNT_REFERENCE = 167
CLUSTER_EVIDENCE_LOG_SLOPE = 0.60

# Reference canonical catalog size at which `SCORE_HALF_SATURATION`, `CONFIDENCE_THRESHOLD`,
# and `CLUSTER_CONFIDENCE_THRESHOLD` were calibrated. Anchoring the cross-tier unit-IDF ceiling
# to this count keeps a single-card term's weight fixed in both tiers as the canonical catalog
# grows past 20 cards, preventing raw IDF growth (`log(1 + (N - 0.5) / 1.5)`) from inflating
# scores above the fixed thresholds. Catalogs with <= 20 canonical cards stay unscaled.
CANONICAL_COUNT_REFERENCE = 20
_UNIT_IDF_REFERENCE = math.log(1.0 + (CANONICAL_COUNT_REFERENCE - 0.5) / 1.5)


def _evidence_for_score(score: float) -> float:
    """Invert `score = e / (e + SCORE_HALF_SATURATION)` to raw length-normalized evidence `e`."""
    return SCORE_HALF_SATURATION * score / (1.0 - score)


_CANONICAL_EVIDENCE_THRESHOLD = _evidence_for_score(CONFIDENCE_THRESHOLD)
_BASE_CLUSTER_EVIDENCE_THRESHOLD = _evidence_for_score(CLUSTER_CONFIDENCE_THRESHOLD)


def confidence_threshold_for(tier: str, *, n_clusters: int | None = None) -> float:
    """Score a hit of `tier` must reach to be `confident`.

    For `canonical`, always returns `CONFIDENCE_THRESHOLD`. For `empirical_cluster`, returns
    `CLUSTER_CONFIDENCE_THRESHOLD` when `n_clusters` is omitted or at most
    `CLUSTER_COUNT_REFERENCE`, and applies extreme-value logarithmic scaling in evidence
    space above `CLUSTER_COUNT_REFERENCE` to control multiple-comparisons false positives on
    scaled catalogs.
    """
    if tier != "empirical_cluster":
        return CONFIDENCE_THRESHOLD
    if n_clusters is None or n_clusters <= CLUSTER_COUNT_REFERENCE:
        return CLUSTER_CONFIDENCE_THRESHOLD
    scaled_ev = _BASE_CLUSTER_EVIDENCE_THRESHOLD + CLUSTER_EVIDENCE_LOG_SLOPE * math.log(
        n_clusters / CLUSTER_COUNT_REFERENCE
    )
    return scaled_ev / (scaled_ev + SCORE_HALF_SATURATION)


def calibrated_lexical_score(
    evidence: float,
    tier: str,
    *,
    n_clusters: int | None = None,
) -> float:
    """Map length-normalized `evidence` onto the canonical confidence scale in `[0, 1)`.

    Scales `evidence` by `e*(canonical) / e*(tier, n_clusters)` before applying the fixed
    hyperbolic squash `e / (e + SCORE_HALF_SATURATION)`:

    * for canonical cards, returns the exact unmodified lexical `score`;
    * for Tier 2 clusters, `calibrated >= CONFIDENCE_THRESHOLD` iff `lexical >= t_2(N)`;
    * for any pair of hits `(a, b)`, `calibrated(a) > calibrated(b)` iff
      `bm25(a) / e*(tier_a, N) > bm25(b) / e*(tier_b, N)`, so query-length scaling cancels
      out across tiers as well as within a tier.
    """
    if evidence <= 0.0:
        return 0.0
    if tier != "empirical_cluster":
        scaled = evidence
    else:
        if n_clusters is None or n_clusters <= CLUSTER_COUNT_REFERENCE:
            tier_ev = _BASE_CLUSTER_EVIDENCE_THRESHOLD
        else:
            tier_ev = _BASE_CLUSTER_EVIDENCE_THRESHOLD + CLUSTER_EVIDENCE_LOG_SLOPE * math.log(
                n_clusters / CLUSTER_COUNT_REFERENCE
            )
        scaled = evidence * (_CANONICAL_EVIDENCE_THRESHOLD / tier_ev)
    return scaled / (scaled + SCORE_HALF_SATURATION)


# A low k1 saturates term frequency quickly: cards are short, and a word repeated across
# a card's fields is one signal, not several.
_BM25_K1 = 0.6
_BM25_B = 0.75
_BM25_K1_PLUS_1 = _BM25_K1 + 1.0


def _query_weights(analysis: _Analysis) -> dict[str, float]:
    """Per-term query weights: generic code words and synonym matches count for less."""
    weights: dict[str, float] = {}
    for term in dict.fromkeys(analysis.terms):
        if not term.startswith(_CONCEPT_PREFIX):
            weights[term] = GENERIC_WEIGHT if term in _GENERIC_STEMS else 1.0
    for term in dict.fromkeys(analysis.terms):
        if term.startswith(_CONCEPT_PREFIX):
            factor = max(
                1.0 if trig == _PHRASE_TRIGGER else weights.get(trig, 1.0)
                for trig in analysis.triggers[term]
            )
            weights[term] = CONCEPT_WEIGHT * factor
    return weights


def _length_scale(weights: dict[str, float]) -> float:
    """Factor in (0, 1] that puts the evidence of a query of any size on one scale.

    See `QUERY_SIZE_REFERENCE`: 1.0 up to the reference size, then `sqrt(reference / size)`.
    """
    size = sum(w for term, w in weights.items() if not term.startswith(_CONCEPT_PREFIX))
    return math.sqrt(QUERY_SIZE_REFERENCE / max(size, QUERY_SIZE_REFERENCE))


class _Bm25Corpus:
    """BM25 statistics and inverted postings index over one tier's cards.

    Scores are raw (never rescaled per query). Postings precompute the length-normalized TF
    factor `freq * (k1 + 1) / (freq + norm[idx])` so Stage-1 candidate generation performs a
    single multiply-add per posting and skips documents sharing zero query terms.
    """

    def __init__(self, docs: Sequence[Sequence[str]]) -> None:
        self.tfs = [Counter(doc) for doc in docs]
        self.lengths = [len(doc) for doc in docs]
        self.n_docs = len(docs)
        self.avgdl = (sum(self.lengths) / self.n_docs) if self.n_docs else 0.0
        denom_avgdl = max(self.avgdl, 1.0)
        self.norms = [
            _BM25_K1 * (1.0 - _BM25_B + _BM25_B * (length / denom_avgdl))
            for length in self.lengths
        ]
        self.df: Counter[str] = Counter()
        raw_postings: dict[str, list[tuple[int, float]]] = {}
        for idx, (tf, norm) in enumerate(zip(self.tfs, self.norms, strict=True)):
            self.df.update(tf.keys())
            for term, freq in tf.items():
                tf_norm = (freq * _BM25_K1_PLUS_1) / (freq + norm)
                raw_postings.setdefault(term, []).append((idx, tf_norm))
        self.postings: dict[str, tuple[tuple[int, float], ...]] = {
            term: tuple(plist) for term, plist in raw_postings.items()
        }
        n_docs = self.n_docs
        self.idfs: dict[str, float] = {
            term: math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            for term, df in self.df.items()
        }
        self._zero_df_idf = math.log(1.0 + (n_docs + 0.5) / 0.5)

    def idf(self, term: str) -> float:
        return self.idfs.get(term, self._zero_df_idf)

    @property
    def unit_idf(self) -> float:
        """IDF of a term that occurs in exactly one document of this corpus."""
        return math.log(1.0 + (self.n_docs - 0.5) / 1.5)

    def candidate_indices(
        self,
        weights: dict[str, float],
        *,
        pool_size: int | None = None,
        allowed: frozenset[int] | None = None,
    ) -> list[int]:
        """Stage-1 inverted-index candidate selection using exact BM25 upper bounds.

        Accumulates `weight * idf(term) * tf_norm` over both literal and concept postings.
        Because Stage-2 scoring drops a concept only when one of its trigger tokens already
        matched literally, the accumulated score is an exact upper bound on Stage-2 raw BM25.
        Documents with zero overlapping terms are never visited.
        """
        if not weights or self.n_docs == 0:
            return []
        if allowed is not None and not allowed:
            return []
        acc: dict[int, float] = {}
        postings = self.postings
        idfs = self.idfs
        for term, weight in weights.items():
            plist = postings.get(term)
            if not plist:
                continue
            w_idf = weight * idfs[term]
            if allowed is None:
                for doc_idx, tf_norm in plist:
                    acc[doc_idx] = acc.get(doc_idx, 0.0) + w_idf * tf_norm
            else:
                for doc_idx, tf_norm in plist:
                    if doc_idx in allowed:
                        acc[doc_idx] = acc.get(doc_idx, 0.0) + w_idf * tf_norm
        if pool_size is None or len(acc) <= pool_size:
            return list(acc.keys())
        return [
            doc_idx
            for doc_idx, _ in heapq.nsmallest(
                pool_size, acc.items(), key=lambda pair: (-pair[1], pair[0])
            )
        ]

    def score(
        self,
        weights: dict[str, float],
        triggers: dict[str, set[str]] | object,
        idx: int,
    ) -> tuple[float, list[str]]:
        """Raw BM25 of the weighted query against document `idx`, plus the matched terms.

        Literal terms are credited first. A concept is credited only when none of the
        query tokens that produced it already matched the document literally.
        """
        tf = self.tfs[idx]
        norm = self.norms[idx]
        idfs = self.idfs
        total = 0.0
        matched: list[str] = []
        credited: set[str] = set()
        for want_concept in (False, True):
            for term, weight in weights.items():
                if term.startswith(_CONCEPT_PREFIX) != want_concept:
                    continue
                freq = tf.get(term, 0)
                if not freq:
                    continue
                if want_concept and credited.intersection(triggers.get(term, ())):  # type: ignore[union-attr]
                    continue
                total += weight * idfs[term] * (freq * _BM25_K1_PLUS_1) / (freq + norm)
                matched.append(term)
                if not want_concept:
                    credited.add(term)
        return total, matched


def _matched_surface_terms(matched: list[str], surface: dict[str, str] | object) -> list[str]:
    """Human-readable evidence: literal query tokens, then `surface~concept` synonym hits."""
    out = [surface[t] for t in matched if not t.startswith(_CONCEPT_PREFIX)]  # type: ignore[index]
    out.extend(f"{surface[t]}{t}" for t in matched if t.startswith(_CONCEPT_PREFIX))  # type: ignore[index]
    return out
