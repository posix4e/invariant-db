"""BM25 scoring, query-length normalization, and confidence thresholds."""

from __future__ import annotations

import math
from collections import Counter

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
# The scale depends only on the query, so the lexical order of the hits never changes:
# recall at any rank is exactly what it was. (With a `query_embedding`, which only the
# Python API accepts, the smaller lexical part of a long query leaves the cosine part
# relatively more say.) What changes is the size at which evidence counts as strong. A long
# query that is on topic throughout becomes more confident with length; a few relevant
# lines inside a long unrelated file do not reach the threshold, because at that size they
# cannot be told from incidental matches.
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

# Minimum `score` for a Tier 2 cluster hit (`tier == "empirical_cluster"`) to be reported
# as confident. It is stricter than `CONFIDENCE_THRESHOLD` because of how many clusters
# there are, not because a cluster's score is worth less.
#
# `no_confident_match` is a statement about the best of all candidates, and the threshold
# above is calibrated for the best of 20 canonical cards. The default query path also
# ranks the unmapped clusters (167 when this was written), and the best of 167 incidental
# scores is higher than the best of 20. Measured on the benchmark's unrelated code (the 40
# `negative` fixtures and the 300 `negative_long` windows) with 0.5 for both tiers:
#
# * one cluster card reached 0.5 less often than one canonical card (0.05% of card-query
#   pairs against 0.12%). Per card the scores are not inflated: `tier_scale` in
#   `suggest_invariants` does its job, and without it 75-95% of the unrelated queries had
#   a confident cluster;
# * yet some cluster reached 0.5 on 10% of the short negatives and 4-8% of the windows, on
#   queries other than the 2-5% the canonical tier already got wrong. Taking the best of a
#   random 20 of the clusters gave 1.9% on the short negatives, and the rate grew in
#   proportion to the number drawn (3.1% at 40, 6.1% at 80, 10% at all 167);
# * the hits came from 17 different clusters, and the shortest third of the cluster cards
#   was the least often near the threshold, so neither a few noisy clusters nor short
#   cards explain it.
#
# The correction is therefore made to the decision and not to the score: `score`,
# `bm25_score` and the order of the hits are what they were, and a cluster needs more
# evidence before it is called confident. Scaling cluster scores down instead would make
# a cluster look weaker than a canonical card with the same evidence, which per card it is
# not, and no one factor fits: the cluster tier was confident four times as often as the
# canonical tier on queries of up to 25 lines and no more often than it at 200.
#
# The value comes from the rule used for `CONFIDENCE_THRESHOLD`, applied to the default
# path as a whole: the lowest two-decimal score at which at most 5% of the negative split
# gets a confident hit from either tier, the canonical tier keeping its own threshold. The
# benchmark recomputes it on every run (`calibration.clusters`) and shows, next to the
# measured rates, what one threshold for both tiers would give. It is not rounded up,
# because the stricter bar has a cost, which the benchmark's `cluster_positive` split
# measures on code a cluster does describe: the expected cluster was confident on 30% of
# 660 mined member snippets at 0.5 and on 16% at 0.59, and on 38% and 22% of 334 snippets
# written from the cluster labels.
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


def confidence_threshold_for(tier: str) -> float:
    """Score a hit of `tier` must reach to be `confident` (see the two constants above)."""
    return CLUSTER_CONFIDENCE_THRESHOLD if tier == "empirical_cluster" else CONFIDENCE_THRESHOLD


# A low k1 saturates term frequency quickly: cards are short, and a word repeated across
# a card's fields is one signal, not several.
_BM25_K1 = 0.6
_BM25_B = 0.75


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
    """BM25 statistics over one tier's cards. Scores are raw (never rescaled per query)."""

    def __init__(self, docs: list[list[str]]) -> None:
        self.tfs = [Counter(doc) for doc in docs]
        self.lengths = [len(doc) for doc in docs]
        self.n_docs = len(docs)
        self.avgdl = (sum(self.lengths) / self.n_docs) if self.n_docs else 0.0
        self.df: Counter[str] = Counter()
        for tf in self.tfs:
            self.df.update(tf.keys())

    def idf(self, term: str) -> float:
        df = self.df.get(term, 0)
        return math.log(1.0 + (self.n_docs - df + 0.5) / (df + 0.5))

    @property
    def unit_idf(self) -> float:
        """IDF of a term that occurs in exactly one document of this corpus."""
        return math.log(1.0 + (self.n_docs - 0.5) / 1.5)

    def score(
        self,
        weights: dict[str, float],
        triggers: dict[str, set[str]],
        idx: int,
    ) -> tuple[float, list[str]]:
        """Raw BM25 of the weighted query against document `idx`, plus the matched terms.

        Literal terms are credited first. A concept is credited only when none of the
        query tokens that produced it already matched the document literally.
        """
        tf = self.tfs[idx]
        norm = _BM25_K1 * (1.0 - _BM25_B + _BM25_B * (self.lengths[idx] / max(self.avgdl, 1.0)))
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
                if want_concept and credited.intersection(triggers.get(term, ())):
                    continue
                total += weight * self.idf(term) * (freq * (_BM25_K1 + 1.0)) / (freq + norm)
                matched.append(term)
                if not want_concept:
                    credited.add(term)
        return total, matched


def _matched_surface_terms(matched: list[str], surface: dict[str, str]) -> list[str]:
    """Human-readable evidence: literal query tokens, then `surface~concept` synonym hits."""
    out = [surface[t] for t in matched if not t.startswith(_CONCEPT_PREFIX)]
    out.extend(f"{surface[t]}{t}" for t in matched if t.startswith(_CONCEPT_PREFIX))
    return out
