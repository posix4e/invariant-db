"""Retrieval benchmark for invariant-db: recall on positive splits, abstention on negatives.

    python benchmarks/eval_recall.py                  # JSON report on stdout
    python benchmarks/eval_recall.py --per-fixture    # ... including one row per fixture
    python benchmarks/eval_recall.py --write-results  # regenerate benchmarks/RESULTS.md
    python benchmarks/eval_recall.py --check-results  # exit 1 if RESULTS.md is stale

`benchmarks/RESULTS.md` is generated from the measured numbers by `--write-results`;
do not edit it by hand.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any

from invariant_miner.embeddings import LocalLSAEmbeddingProvider
from invariant_miner.normalizer import build_invariant_card
from invariant_miner.query import (
    CLUSTER_CONFIDENCE_THRESHOLD,
    CLUSTER_COUNT_REFERENCE,
    CLUSTER_EVIDENCE_LOG_SLOPE,
    CONFIDENCE_THRESHOLD,
    SCORE_HALF_SATURATION,
    card_texts,
    card_tokens,
    confidence_threshold_for,
    extract_code_signals,
    suggest_invariants,
)
from invariant_miner.snapshots import rebuild_db

POSITIVE_SPLITS = ("lexical", "paraphrase")
NEGATIVE_SPLIT = "negative"
# Whole files of unrelated code. Each is queried at every length in
# `LONG_NEGATIVE_LENGTHS`: its first `max(LONG_NEGATIVE_LENGTHS)` lines are cut into
# consecutive windows of that many lines, so every length covers the same text and only
# the amount of text per query differs.
LONG_NEGATIVE_SPLIT = "negative_long"
LONG_NEGATIVE_LENGTHS = (25, 50, 100, 200)
# Queries whose expected answer is a Tier 2 cluster, scored on the default query path
# (the canonical tier cannot return a cluster). The split has two sources, reported side
# by side and never pooled:
#
# * `MINED_SOURCE`: member snippets of every unmapped cluster, drawn from the mined data
#   at run time (`MINED_PER_CLUSTER` per cluster, in an order fixed by `MINED_SAMPLE_SEED`
#   and the predicate ids). Nothing is stored, so the sample follows `data/mined/` when it
#   is regenerated. It is real code, but each cluster's label and summary were written
#   from a sample of its members, so these queries share vocabulary with the card they
#   are scored against, as the `lexical` split does.
# * `LABEL_SOURCE`: snippets in `fixtures.json`, written from the cluster's label and
#   summary alone. They name their cluster by id and label (`expected_clusters`).
CLUSTER_POSITIVE_SPLIT = "cluster_positive"
MINED_SOURCE = "mined"
LABEL_SOURCE = "from_labels"
MINED_PER_CLUSTER = 4
MINED_SAMPLE_SEED = 0
# Tier 2 thresholds for which the report says what each would give on every split that
# depends on it. The canonical threshold stays at its compiled value throughout.
CLUSTER_SWEEP_THRESHOLDS = tuple(round(0.50 + 0.01 * step, 2) for step in range(16))
# A negative fixture can list Tier 2 clusters that describe a check it really makes
# (`fair_clusters`). `clear`: the snippet rejects on that condition and the label is true
# of it. `partial`: it tests the condition without rejecting, or the label fits loosely.
# Only `clear` entries are treated as fair matches; `partial` ones are reported as a
# sensitivity figure.
FAIR_STRENGTHS = ("clear", "partial")
RANK_DEPTH = 10
LSA_REQUESTED_DIM = 128

# Calibration rule for `invariant_miner.query.CONFIDENCE_THRESHOLD`: the lowest two-decimal
# score at which at most this share of the negative split still gets a canonical hit.
CALIBRATION_MAX_FPR = 0.05
# `invariant_miner.query.CLUSTER_CONFIDENCE_THRESHOLD` follows the same rule applied to the
# default query path, which ranks the Tier 2 clusters too: the lowest two-decimal score, not
# below the canonical threshold, at which at most this share of the negative split gets a
# confident hit from either tier while canonical hits keep the canonical threshold.
# The threshold first fixed from the `DEVELOPMENT_SOURCES` negatives alone, before the
# `independent` fixtures were read. Kept so the report can show how badly it generalised.
FIRST_THRESHOLD = 0.4
DEVELOPMENT_SOURCES = frozenset({"maintainer", "auditor"})
SWEEP_THRESHOLDS = (0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6)

# Methods, in table order. `hybrid` is the ranker behind `query-by-code --no-clusters`;
# `hybrid_with_clusters` is the CLI/MCP default, where Tier 2 clusters compete for ranks.
METHODS: dict[str, str] = {
    "keyword_baseline": "Keyword overlap baseline (same card text and identifier splitting)",
    "bm25": "BM25 only (no concept lexicon)",
    "hybrid": "Hybrid: BM25 + concept lexicon, canonical tier (`--no-clusters`)",
    "hybrid_with_clusters": "Hybrid incl. Tier 2 clusters (CLI/MCP default)",
    "hybrid_lsa": "Hybrid + card-fitted LSA vectors (Python API only)",
}
# Methods that produce the `confident` flag the CLI and MCP server expose.
CONFIDENCE_METHODS = ("hybrid", "hybrid_with_clusters")
WITH_CLUSTERS = "hybrid_with_clusters"
# Report key for the with-clusters method re-scored with one threshold for both tiers
# (cluster hits held to the canonical threshold), which is what the ranker did before
# Tier 2 had a threshold of its own. Reported next to the real numbers so that the effect
# and the cost of the Tier 2 threshold stay visible.
SINGLE_THRESHOLD = "single_threshold"
# Report keys for the with-clusters false positives on negatives when a confident hit on
# a cluster that fairly describes the fixture is not counted as a false positive.
EXCLUDING_FAIR = "excluding_fair"
EXCLUDING_FAIR_OR_PARTIAL = "excluding_fair_or_partial"

SPLIT_NOTES: dict[str, str] = {
    "lexical": (
        "The original fixtures. They were written next to the cards and share their "
        "vocabulary, so this split measures keyword lookup, not generalisation."
    ),
    "paraphrase": (
        "Snippets that state the same invariants in ordinary vocabulary and avoid the "
        "cards' trigger words."
    ),
    "negative": "Code to which none of the canonical invariants applies.",
    "cluster_positive": (
        "Code whose expected answer is a Tier 2 cluster, from two sources that are "
        f"reported separately. `{MINED_SOURCE}`: {MINED_PER_CLUSTER} member snippets per "
        "cluster drawn from the mined data at run time; real code, but the cluster "
        "labels were written from samples of the members, so it shares their "
        f"vocabulary. `{LABEL_SOURCE}`: snippets written from each cluster's label and "
        "summary alone."
    ),
    "negative_long": (
        "Whole source files to which none of the canonical invariants applies, queried "
        "in windows of "
        + ", ".join(str(n) for n in LONG_NEGATIVE_LENGTHS[:-1])
        + f" and {LONG_NEGATIVE_LENGTHS[-1]} lines to check that confidence does not "
        "depend on how much text is in the query."
    ),
}
SOURCE_NOTES: dict[str, str] = {
    "maintainer": (
        "written by the maintainers, who also wrote the ranker (the original lexical "
        "fixtures, and a few negatives used while building the ranker)"
    ),
    "auditor": (
        "written by the independent auditor (issue #26) to be hard; visible while the "
        "concept lexicon was written"
    ),
    "independent": (
        "written from the card list alone by an author with no access to the ranker or "
        "the concept lexicon, and read only after both were frozen"
    ),
    "generated": (
        "original code written for the `negative_long` split by a language model that "
        "was given a topic and the subject areas to stay away from; it saw neither the "
        "cards, the concept lexicon nor the ranker, and the files were scored only after "
        "the length normalisation and the threshold were fixed"
    ),
    MINED_SOURCE: (
        "code mined from open-source repositories: the context snippet of a member "
        "predicate of the expected cluster, sampled from `data/mined/` on every run and "
        "not stored in `fixtures.json`. The clustering put it in that cluster; no "
        "labeller confirmed that the label describes it"
    ),
    LABEL_SOURCE: (
        "two snippets per Tier 2 cluster, written for the `cluster_positive` split by a "
        "language model that was given the cluster's label, summary and most common "
        "languages and asked for ordinary code that makes that check without echoing "
        "the description; it saw neither the mined members, the ranker nor the concept "
        "lexicon, and no snippet was edited or dropped after it was scored"
    ),
}


def _wilson_interval(successes: float, n: int, z: float = 1.96) -> list[float]:
    """95% Wilson score interval for a proportion."""
    if n == 0:
        return [0.0, 0.0]
    p = successes / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def _score_rankings(ranked_ids: list[str], expected_ids: list[str]) -> dict[str, float]:
    expected_set = set(expected_ids)
    r1 = 1.0 if ranked_ids[:1] and ranked_ids[0] in expected_set else 0.0
    r3 = 1.0 if any(x in expected_set for x in ranked_ids[:3]) else 0.0
    r5 = 1.0 if any(x in expected_set for x in ranked_ids[:5]) else 0.0
    rr = 0.0
    for idx, item in enumerate(ranked_ids, start=1):
        if item in expected_set:
            rr = 1.0 / idx
            break
    return {"r1": r1, "r3": r3, "r5": r5, "mrr": rr}


def _keyword_baseline(query_text: str, cards: dict[str, set[str]]) -> list[str]:
    """Rank cards by how many distinct query tokens they contain.

    Sees exactly what the hybrid ranker sees (the same card text and the same identifier
    splitting) but applies no weighting, stemming or lexicon. Cards with no shared token
    are not returned.
    """
    tokens = set(extract_code_signals(query_text)["tokens"])
    scored = [(len(tokens & card), inv_id) for inv_id, card in cards.items()]
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [inv_id for hits, inv_id in scored if hits > 0][:RANK_DEPTH]


def _token_share(
    query_text: str, expected: list[str], cards: dict[str, set[str]]
) -> float:
    """Share of the query's distinct identifier tokens that occur in an expected card."""
    tokens = set(extract_code_signals(query_text)["tokens"])
    if not tokens:
        return 0.0
    expected_tokens: set[str] = set()
    for inv_id in expected:
        expected_tokens |= cards.get(inv_id, set())
    return len(tokens & expected_tokens) / len(tokens)


def _open_with_lsa(
    data_dir: Path,
) -> tuple[Any, LocalLSAEmbeddingProvider, dict[str, Any]]:
    """Open an in-memory DB whose canonical cards carry LSA vectors fitted on those cards."""
    probe = rebuild_db(":memory:", data_dir=data_dir)
    try:
        rows = probe.execute(
            """
            SELECT invariant_id, name, structural_pattern, domains, summary,
                   when_to_use, common_exceptions, inductive_helpers
            FROM canonical_invariants
            ORDER BY invariant_id ASC
            """
        ).fetchall()
        provider = LocalLSAEmbeddingProvider(n_components=LSA_REQUESTED_DIM)
        cards = [
            build_invariant_card(
                name=r[1],
                structural_pattern=r[2],
                domains=r[3] or [],
                summary=r[4],
                when_to_use=r[5] or [],
                common_exceptions=r[6] or [],
                inductive_helpers=r[7] or [],
            )
            for r in rows
        ]
        vectors = provider.fit_embed(cards)
        with tempfile.TemporaryDirectory(prefix="invariant-db-bench-") as tmp:
            probe.execute(
                "CREATE TEMP TABLE _bench_emb (id VARCHAR, model VARCHAR, vec FLOAT[])"
            )
            if rows:
                probe.executemany(
                    "INSERT INTO _bench_emb VALUES (?, ?, ?)",
                    [
                        (r[0], provider.model_name, v)
                        for r, v in zip(rows, vectors, strict=True)
                    ],
                )
            out = str(Path(tmp) / "canonical_invariant_embeddings.parquet").replace(
                "'", "''"
            )
            probe.execute(
                "COPY (SELECT id AS invariant_id, model AS embedding_model, vec AS embedding "
                f"FROM _bench_emb ORDER BY id) TO '{out}' (FORMAT PARQUET)"
            )
            conn = rebuild_db(":memory:", data_dir=data_dir, embeddings_dir=tmp)
    finally:
        probe.close()

    vocabulary = len(getattr(provider._vectorizer, "vocabulary_", {}) or {})
    effective = min(LSA_REQUESTED_DIM, max(1, vocabulary - 1), max(1, len(rows) - 1))
    lsa_info = {
        "fit_on_cards": len(rows),
        "effective_dim": effective,
        "padded_dim": LSA_REQUESTED_DIM,
        "vocabulary": vocabulary,
    }
    return conn, provider, lsa_info


def _aggregate(rows: list[dict[str, Any]], method: str) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {}
    scores = [r["metrics"][method] for r in rows]
    r1 = sum(s["r1"] for s in scores)
    out: dict[str, Any] = {
        "recall@1": round(r1 / n, 4),
        "recall@1_ci95": _wilson_interval(r1, n),
        "recall@3": round(sum(s["r3"] for s in scores) / n, 4),
        "recall@5": round(sum(s["r5"] for s in scores) / n, 4),
        "mrr": round(sum(s["mrr"] for s in scores) / n, 4),
    }
    if method in CONFIDENCE_METHODS:
        answered = sum(1 for r in rows if r["answered"][method])
        correct = sum(
            1 for r in rows if r["answered"][method] and r["metrics"][method]["r1"]
        )
        out["answered"] = round(answered / n, 4)
        out["answered_correct@1"] = round(correct / n, 4)
    return out


def _negative_summary(rows: list[dict[str, Any]], method: str) -> dict[str, Any]:
    n = len(rows)
    false_pos = sum(1 for r in rows if r["answered"][method])
    return {
        "num_tasks": n,
        "false_positives": false_pos,
        "false_positive_rate": round(false_pos / n, 4) if n else 0.0,
        "false_positive_rate_ci95": _wilson_interval(false_pos, n),
        "max_top_score": round(
            max((r["top_score"][method] for r in rows), default=0.0), 4
        ),
    }


def _windows(code: str, length: int, span: int) -> list[str]:
    """Consecutive `length`-line windows over the first `span` lines of `code`."""
    lines = code.splitlines()[:span]
    return [
        "\n".join(lines[start : start + length])
        for start in range(0, len(lines) - length + 1, length)
    ]


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2


def _rate_summary(flags: list[bool]) -> dict[str, Any]:
    n = len(flags)
    hits = sum(1 for flag in flags if flag)
    return {
        "num_tasks": n,
        "false_positives": hits,
        "false_positive_rate": round(hits / n, 4) if n else 0.0,
        "false_positive_rate_ci95": _wilson_interval(hits, n),
    }


def _tier_best(hits: list[dict[str, Any]]) -> dict[str, float]:
    """Best score per tier among the returned hits (0.0 for a tier with none)."""
    best = {"canonical": 0.0, "empirical_cluster": 0.0}
    for hit in hits:
        best[hit["tier"]] = max(best.get(hit["tier"], 0.0), hit["score"])
    return best


def _uncalibrated_sort_key(hit: dict[str, Any]) -> tuple[Any, ...]:
    """Raw single-threshold ranking key (`0.5` for both tiers, before evidence-ratio calibration)."""
    return (
        -hit["score"],
        -hit["autogram_score"],
        0 if hit["formalized"] else 1,
        -hit["empirical_predicate_count"],
        hit["id"],
    )


def _single_threshold_view(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows as they would be ranked and answered with one threshold for both tiers."""
    out: list[dict[str, Any]] = []
    for r in rows:
        item = {**r, "answered": {**r["answered"], WITH_CLUSTERS: r[SINGLE_THRESHOLD]}}
        if "single_metrics" in r:
            item["metrics"] = {**r["metrics"], WITH_CLUSTERS: r["single_metrics"]}
        out.append(item)
    return out


class StaleClusterReferenceError(ValueError):
    """Fixtures name Tier 2 clusters that the mined data does not (or no longer) contain."""


def _resolve_cluster_refs(
    task: dict[str, Any],
    field: str,
    labels: dict[str, str],
    by_label: dict[str, list[str]],
    problems: list[str],
    relocated: list[str],
) -> list[dict[str, Any]]:
    """Follow the cluster references in `task[field]` to clusters that exist now.

    A reference is `{"id": ..., "label": ...}`. A cluster id is derived from the member
    set, so it changes when `data/mined/` is regenerated, while a reviewed label is
    carried over when most members stayed. An id that is gone is therefore followed to
    the cluster that has the recorded label, if exactly one does (noted in `relocated`);
    otherwise the reference is listed in `problems`, and `evaluate` refuses to run.
    Returns the usable references with `id` set to the id in use.
    """
    resolved: list[dict[str, Any]] = []
    for ref in task.get(field) or []:
        where = f"{task.get('id', '?')} {field}"
        if not (
            isinstance(ref, dict)
            and isinstance(ref.get("id"), str)
            and isinstance(ref.get("label"), str)
        ):
            problems.append(
                f"{where}: not an object with a string `id` and `label`: {ref!r}"
            )
            continue
        cluster_id = ref["id"]
        if cluster_id not in labels:
            same_label = by_label.get(ref["label"], [])
            if len(same_label) != 1:
                problems.append(f'{where}: {cluster_id} ("{ref["label"]}")')
                continue
            cluster_id = same_label[0]
            relocated.append(f"{where}: {ref['id']} -> {cluster_id}")
        resolved.append({**ref, "id": cluster_id})
    return resolved


def _stale_reference_error(
    problems: list[str], n_clusters: int, data_dir: Path, fixtures_path: Path
) -> StaleClusterReferenceError:
    shown = problems[:20]
    lines = [
        (
            f"{len(problems)} Tier 2 cluster reference(s) in {fixtures_path} cannot be used "
            f"with the {n_clusters} unmapped clusters in {Path(data_dir) / 'mined'}:"
        ),
        *(f"  {problem}" for problem in shown),
    ]
    if len(problems) > len(shown):
        lines.append(f"  ... and {len(problems) - len(shown)} more")
    lines.append(
        "Cluster ids are derived from each cluster's member set, so they change when "
        "data/mined/ is regenerated. A reference whose id is gone is followed to the "
        "cluster that has the recorded label when exactly one does; a reference listed "
        "above with an id and a label has no such cluster. "
        "Check each fixture against the current clusters (`invariant-db dump-clusters`), "
        "update or remove its `expected_clusters` / `fair_clusters` entries, then run the "
        "benchmark again."
    )
    return StaleClusterReferenceError("\n".join(lines))


def _mined_cluster_tasks(conn: Any) -> list[dict[str, Any]]:
    """`MINED_PER_CLUSTER` member snippets of every unmapped cluster, as benchmark tasks.

    Read from the database on every run, so the sample follows the mined data. Within a
    cluster the distinct snippets are ordered by a hash of `MINED_SAMPLE_SEED` and the
    predicate id, which fixes the choice for a given `data/mined/` on any platform. A
    cluster whose members carry no snippet (their source text is not redistributed)
    contributes nothing. A snippet that members of several clusters share expects any of
    those clusters.
    """
    rows = conn.execute(
        """
        SELECT cm.cluster_id, mp.predicate_id, mp.language, mp.context_snippet
        FROM cluster_memberships AS cm
        JOIN v_agent_unmapped_clusters AS uc ON uc.cluster_id = cm.cluster_id
        JOIN mined_predicates AS mp ON mp.predicate_id = cm.predicate_id
        WHERE mp.context_snippet IS NOT NULL
        ORDER BY cm.cluster_id ASC, mp.predicate_id ASC
        """
    ).fetchall()
    owners: dict[str, set[str]] = {}
    by_cluster: dict[str, dict[str, tuple[str, str]]] = {}
    for cluster_id, predicate_id, language, snippet in rows:
        if not snippet.strip():
            continue
        owners.setdefault(snippet, set()).add(cluster_id)
        by_cluster.setdefault(cluster_id, {}).setdefault(
            snippet, (predicate_id, language)
        )

    def order(item: tuple[str, tuple[str, str]]) -> str:
        return hashlib.sha256(f"{MINED_SAMPLE_SEED}:{item[1][0]}".encode()).hexdigest()

    tasks: dict[str, dict[str, Any]] = {}
    for cluster_id in sorted(by_cluster):
        chosen = sorted(by_cluster[cluster_id].items(), key=order)[:MINED_PER_CLUSTER]
        for snippet, (predicate_id, language) in chosen:
            tasks.setdefault(
                snippet,
                {
                    "id": f"{MINED_SOURCE}:{predicate_id}",
                    "split": CLUSTER_POSITIVE_SPLIT,
                    "source": MINED_SOURCE,
                    "language": language,
                    "code": snippet,
                    "expected_clusters": sorted(owners[snippet]),
                },
            )
    return sorted(tasks.values(), key=lambda task: task["id"])


def _hit_rows(hits: list[dict[str, Any]]) -> list[tuple[str, str, float, bool]]:
    return [(h["tier"], h["id"], h["score"], h["confident"]) for h in hits]


def _confident_at(best: dict[str, float], cluster_threshold: float) -> bool:
    """Would a query with these best scores per tier be confident at `cluster_threshold`?"""
    return (
        best["canonical"] >= CONFIDENCE_THRESHOLD
        or best["empirical_cluster"] >= cluster_threshold
    )


def _fair_ids(row: dict[str, Any], strengths: tuple[str, ...]) -> set[str]:
    return {cid for strength in strengths for cid in row["fair"].get(strength, [])}


def _unfair_tier_best(
    row: dict[str, Any], strengths: tuple[str, ...]
) -> dict[str, float]:
    """`tier_best` of a negative with its fair clusters left out of the cluster tier."""
    fair = _fair_ids(row, strengths)
    return {
        "canonical": row["tier_best"]["canonical"],
        "empirical_cluster": max(
            (
                score
                for tier, cid, score, _ in row["hits"]
                if tier == "empirical_cluster" and cid not in fair
            ),
            default=0.0,
        ),
    }


def _unfair_confident(
    row: dict[str, Any],
    strengths: tuple[str, ...],
    cluster_threshold: float | None = None,
) -> bool:
    """Does a negative have a confident hit other than a cluster that fairly describes it?

    With `strengths` empty every confident hit counts, which is the plain false positive.
    Without `cluster_threshold` the ranker's own `confident` flags decide; with one,
    cluster hits are re-decided from their scores and canonical hits keep their flag.
    """
    fair = _fair_ids(row, strengths)
    for tier, cid, score, confident in row["hits"]:
        if tier == "empirical_cluster":
            if cid in fair:
                continue
            if cluster_threshold is not None:
                confident = score >= cluster_threshold
        if confident:
            return True
    return False


def _cluster_positive_rows(
    conn: Any, tasks: list[dict[str, Any]], cluster_tokens: dict[str, set[str]]
) -> list[dict[str, Any]]:
    """One row per cluster-positive task, scored on the default (with-clusters) path."""
    rows: list[dict[str, Any]] = []
    for task in tasks:
        expected = list(task["expected_clusters"])
        rep = suggest_invariants(
            conn, task["code"], include_unmapped_clusters=True, limit=RANK_DEPTH
        )
        hits = rep["results"]
        ranked = [h["id"] for h in hits]
        own = [h for h in hits if h["id"] in expected]
        rows.append(
            {
                "id": task["id"],
                "split": CLUSTER_POSITIVE_SPLIT,
                "source": task["source"],
                "expected": expected,
                "token_share": round(
                    _token_share(task["code"], expected, cluster_tokens), 4
                ),
                "metrics": {WITH_CLUSTERS: _score_rankings(ranked, expected)},
                "top": {WITH_CLUSTERS: ranked[0] if ranked else None},
                "top_score": {
                    WITH_CLUSTERS: max((h["score"] for h in hits), default=0.0)
                },
                "answered": {WITH_CLUSTERS: not rep["no_confident_match"]},
                "tier_best": _tier_best(hits),
                SINGLE_THRESHOLD: any(h["score"] >= CONFIDENCE_THRESHOLD for h in hits),
                # The expected cluster's own score among the listed hits (0.0 when it is
                # not listed) and whether the ranker flagged it confident.
                "expected_score": max((h["score"] for h in own), default=0.0),
                "expected_confident": any(h["confident"] for h in own),
            }
        )
    return rows


def _share(count: int, n: int) -> float:
    return round(count / n, 4) if n else 0.0


def _cluster_positive_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Rank and confidence of the expected cluster over one source of the split."""
    n = len(rows)
    scores = [r["metrics"][WITH_CLUSTERS] for r in rows]
    shares = [r["token_share"] for r in rows]
    r1 = sum(s["r1"] for s in scores)
    confident = sum(1 for r in rows if r["expected_confident"])
    single = sum(1 for r in rows if r["expected_score"] >= CONFIDENCE_THRESHOLD)
    return {
        "num_tasks": n,
        "clusters_covered": len({cid for r in rows for cid in r["expected"]}),
        "token_share_mean": round(sum(shares) / n, 4) if n else 0.0,
        "recall@1": _share(int(r1), n),
        "recall@1_ci95": _wilson_interval(r1, n),
        "recall@3": _share(int(sum(s["r3"] for s in scores)), n),
        "recall@5": _share(int(sum(s["r5"] for s in scores)), n),
        "mrr": round(sum(s["mrr"] for s in scores) / n, 4) if n else 0.0,
        # Any confident hit, of either tier, whether or not it is the expected cluster.
        "answered": _share(sum(1 for r in rows if r["answered"][WITH_CLUSTERS]), n),
        "expected_confident": _share(confident, n),
        "expected_confident_ci95": _wilson_interval(confident, n),
        SINGLE_THRESHOLD: {
            "answered": _share(sum(1 for r in rows if r[SINGLE_THRESHOLD]), n),
            "expected_confident": _share(single, n),
            "expected_confident_ci95": _wilson_interval(single, n),
        },
    }


def _cluster_threshold_sweep(
    negatives: list[dict[str, Any]],
    long_rows: list[dict[str, Any]],
    cluster_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """What each Tier 2 threshold would give, from the scores of the hits already listed.

    Counts of fixtures. The canonical threshold is fixed, so a query the canonical tier
    is confident on stays confident in every row. Scores are compared as reported, to
    four decimals; the row of the compiled threshold uses the ranker's own `confident`
    flags instead, so that it equals the measured tables exactly (a score that rounds up
    to the threshold is not confident).
    """
    sources = sorted({r["source"] for r in cluster_rows})
    sweep = []
    for threshold in sorted(
        set(CLUSTER_SWEEP_THRESHOLDS) | {CLUSTER_CONFIDENCE_THRESHOLD}
    ):
        in_use = threshold == CLUSTER_CONFIDENCE_THRESHOLD
        at = None if in_use else threshold

        def answered(
            row: dict[str, Any], flags: bool = in_use, t: float = threshold
        ) -> bool:
            if flags:
                return bool(row["answered"][WITH_CLUSTERS])
            return _confident_at(row["tier_best"], t)

        def expected(
            row: dict[str, Any], flags: bool = in_use, t: float = threshold
        ) -> bool:
            return (
                bool(row["expected_confident"]) if flags else row["expected_score"] >= t
            )

        entry: dict[str, Any] = {"threshold": threshold}
        entry[NEGATIVE_SPLIT] = {
            "num_tasks": len(negatives),
            "false_positives": sum(
                1 for r in negatives if _unfair_confident(r, (), at)
            ),
            EXCLUDING_FAIR: sum(
                1 for r in negatives if _unfair_confident(r, FAIR_STRENGTHS[:1], at)
            ),
            EXCLUDING_FAIR_OR_PARTIAL: sum(
                1 for r in negatives if _unfair_confident(r, FAIR_STRENGTHS, at)
            ),
        }
        entry[LONG_NEGATIVE_SPLIT] = {
            "windows": len(long_rows),
            "false_positives": sum(1 for r in long_rows if answered(r)),
            "by_length": {
                str(length): sum(
                    1 for r in long_rows if r["length"] == length and answered(r)
                )
                for length in LONG_NEGATIVE_LENGTHS
            },
        }
        entry[CLUSTER_POSITIVE_SPLIT] = {}
        for source in sources:
            src_rows = [r for r in cluster_rows if r["source"] == source]
            entry[CLUSTER_POSITIVE_SPLIT][source] = {
                "num_tasks": len(src_rows),
                "expected_confident": sum(1 for r in src_rows if expected(r)),
                "answered": sum(1 for r in src_rows if answered(r)),
            }
        sweep.append(entry)
    return sweep


def _long_negative_rows(conn: Any, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per (file, length, window) of the long-negative split.

    `unnormalised` is what the same top hit would have been called without the ranker's
    length normalisation: the squash applied to its raw `bm25_score`. `single_threshold`
    is whether the with-clusters query would be confident if cluster hits were held to
    the canonical threshold.
    """
    span = max(LONG_NEGATIVE_LENGTHS)
    rows: list[dict[str, Any]] = []
    for task in tasks:
        for length in LONG_NEGATIVE_LENGTHS:
            for number, text in enumerate(
                _windows(task["code"], length, span), start=1
            ):
                row: dict[str, Any] = {
                    "id": task["id"],
                    "source": task.get("source", "maintainer"),
                    "length": length,
                    "window": number,
                    "tokens": len(extract_code_signals(text)["tokens"]),
                    "top": {},
                    "top_score": {},
                    "answered": {},
                    "unnormalised": {},
                }
                for method in CONFIDENCE_METHODS:
                    rep = suggest_invariants(
                        conn,
                        text,
                        include_unmapped_clusters=method == "hybrid_with_clusters",
                        limit=RANK_DEPTH,
                    )
                    hits = rep["results"]
                    raw = max((h["bm25_score"] for h in hits), default=0.0)
                    row["top"][method] = hits[0]["id"] if hits else None
                    row["top_score"][method] = max(
                        (h["score"] for h in hits), default=0.0
                    )
                    row["answered"][method] = not rep["no_confident_match"]
                    row["unnormalised"][method] = (
                        raw / (raw + SCORE_HALF_SATURATION) >= CONFIDENCE_THRESHOLD
                    )
                    if method == WITH_CLUSTERS:
                        row[SINGLE_THRESHOLD] = any(
                            h["score"] >= CONFIDENCE_THRESHOLD for h in hits
                        )
                        row["tier_best"] = _tier_best(hits)
                rows.append(row)
    return rows


def _long_negative_summary(
    tasks: list[dict[str, Any]], rows: list[dict[str, Any]]
) -> dict[str, Any]:
    by_length: dict[str, Any] = {}
    for length in LONG_NEGATIVE_LENGTHS:
        at = [r for r in rows if r["length"] == length]
        by_length[str(length)] = {
            "windows": len(at),
            "median_tokens": _median([r["tokens"] for r in at]),
            "methods": {m: _negative_summary(at, m) for m in CONFIDENCE_METHODS},
            SINGLE_THRESHOLD: _rate_summary([r[SINGLE_THRESHOLD] for r in at]),
            "unnormalised": {
                m: _rate_summary([r["unnormalised"][m] for r in at])
                for m in CONFIDENCE_METHODS
            },
        }
    sources = sorted({t.get("source", "maintainer") for t in tasks})
    return {
        "num_tasks": len(tasks),
        "languages": sorted({t["language"] for t in tasks if t.get("language")}),
        "lines_used": max(LONG_NEGATIVE_LENGTHS),
        "windows": len(rows),
        "by_length": by_length,
        "by_source": {
            src: {
                "num_tasks": sum(
                    1 for t in tasks if t.get("source", "maintainer") == src
                )
            }
            for src in sources
        },
    }


def _abstention(
    positives: list[dict[str, Any]], negatives: list[dict[str, Any]], method: str
) -> dict[str, Any]:
    """Abstention = the tool reports `no_confident_match`. Correct only on negatives."""
    true_abstain = sum(1 for r in negatives if not r["answered"][method])
    false_abstain = sum(1 for r in positives if not r["answered"][method])
    answered_pos = [r for r in positives if r["answered"][method]]
    answered_neg = len(negatives) - true_abstain
    confident_correct = sum(1 for r in answered_pos if r["metrics"][method]["r1"])
    total_abstain = true_abstain + false_abstain
    total_answered = len(answered_pos) + answered_neg
    return {
        "positives": len(positives),
        "negatives": len(negatives),
        "abstained_on_negatives": true_abstain,
        "abstained_on_positives": false_abstain,
        "precision": round(true_abstain / total_abstain, 4) if total_abstain else None,
        "recall": round(true_abstain / len(negatives), 4) if negatives else None,
        "confident_top1_precision": (
            round(confident_correct / total_answered, 4) if total_answered else None
        ),
    }


def _threshold_leaving(scores: list[float], allowed: int) -> float:
    """Lowest two-decimal threshold that leaves at most `allowed` of `scores` at or above it."""
    ranked = sorted(scores, reverse=True)
    if allowed >= len(ranked):
        return 0.0
    return round(math.floor(ranked[allowed] * 100 + 1e-9) / 100 + 0.01, 2)


def _threshold_for(scores: list[float], max_fpr: float) -> float:
    """Lowest two-decimal threshold that leaves at most `max_fpr` of `scores` at or above it."""
    if not scores:
        return 0.0
    return _threshold_leaving(scores, math.floor(max_fpr * len(scores) + 1e-9))


def _cluster_threshold_for(
    tier_best: list[dict[str, float]], max_fpr: float
) -> float | None:
    """The calibration rule for the Tier 2 threshold, on per-negative best scores per tier.

    Negatives the canonical tier already gets wrong at `CONFIDENCE_THRESHOLD` use up part
    of the allowance of `max_fpr`; the result is the lowest two-decimal cluster threshold,
    not below the canonical one, that keeps the rest within what is left. `None` when the
    canonical tier alone exceeds the allowance, so that no cluster threshold can meet it.
    """
    canonical_wrong = sum(
        1 for best in tier_best if best["canonical"] >= CONFIDENCE_THRESHOLD
    )
    allowed = math.floor(max_fpr * len(tier_best) + 1e-9) - canonical_wrong
    if allowed < 0:
        return None
    rest = [
        best["empirical_cluster"]
        for best in tier_best
        if best["canonical"] < CONFIDENCE_THRESHOLD
    ]
    return max(CONFIDENCE_THRESHOLD, _threshold_leaving(rest, allowed))


def _cluster_rule(tier_best: list[dict[str, float]]) -> dict[str, Any]:
    """The Tier 2 rule on per-negative best scores, with its in-sample and held-out counts."""

    def confident(best: dict[str, float], cluster_threshold: float | None) -> bool:
        if best["canonical"] >= CONFIDENCE_THRESHOLD:
            return True
        return (
            cluster_threshold is not None
            and best["empirical_cluster"] >= cluster_threshold
        )

    suggested = _cluster_threshold_for(tier_best, CALIBRATION_MAX_FPR)
    # Leave-one-out: choose the cluster threshold without one negative, then test that one.
    loo_false_pos = sum(
        1
        for i, best in enumerate(tier_best)
        if confident(
            best,
            _cluster_threshold_for(
                tier_best[:i] + tier_best[i + 1 :], CALIBRATION_MAX_FPR
            ),
        )
    )
    return {
        "suggested_threshold": suggested,
        "in_sample_false_positives": sum(
            1 for best in tier_best if confident(best, suggested)
        ),
        "leave_one_out_false_positives": loo_false_pos,
    }


def _cluster_calibration(
    negatives: list[dict[str, Any]], n_clusters: int
) -> dict[str, Any]:
    """Recompute the Tier 2 threshold by its rule and say how it holds out of sample.

    The top-level keys apply the rule as the compiled threshold was chosen: every
    confident hit on a negative counts. `EXCLUDING_FAIR` (and `..._OR_PARTIAL`) apply the
    same rule with the clusters that fairly describe a negative left out of its scores,
    so that a confident hit on one of them is not an error to be calibrated away.
    """
    tier_best = [r["tier_best"] for r in negatives]
    plain = _cluster_rule(tier_best)
    suggested = plain["suggested_threshold"]
    loo_false_pos = plain["leave_one_out_false_positives"]
    adjusted = {}
    for key, strengths in (
        (EXCLUDING_FAIR, FAIR_STRENGTHS[:1]),
        (EXCLUDING_FAIR_OR_PARTIAL, FAIR_STRENGTHS),
    ):
        adjusted[key] = {
            "fixtures_with_fair_cluster": sum(
                1 for r in negatives if _fair_ids(r, strengths)
            ),
            **_cluster_rule([_unfair_tier_best(r, strengths) for r in negatives]),
        }
    return {
        **adjusted,
        "rule": (
            "lowest two-decimal score, not below the canonical threshold, at which at "
            f"most {CALIBRATION_MAX_FPR:.0%} of the negative split gets a confident hit "
            "from either tier while canonical hits keep the canonical threshold"
        ),
        "max_false_positive_rate": CALIBRATION_MAX_FPR,
        "negatives": len(tier_best),
        "clusters": n_clusters,
        "canonical_false_positives": sum(
            1 for best in tier_best if best["canonical"] >= CONFIDENCE_THRESHOLD
        ),
        "suggested_threshold": suggested,
        "threshold_in_use": round(
            confidence_threshold_for("empirical_cluster", n_clusters=n_clusters), 4
        ),
        "in_sample_false_positives": plain["in_sample_false_positives"],
        "leave_one_out_false_positives": loo_false_pos,
    }


def _calibration(
    negatives: list[dict[str, Any]], method: str = "hybrid"
) -> dict[str, Any]:
    scores = [r["top_score"][method] for r in negatives]
    suggested = _threshold_for(scores, CALIBRATION_MAX_FPR)
    # Leave-one-out: choose the threshold without one negative, then test it on that one.
    loo_false_pos = sum(
        1
        for i, score in enumerate(scores)
        if score >= _threshold_for(scores[:i] + scores[i + 1 :], CALIBRATION_MAX_FPR)
    )
    dev = [r for r in negatives if r["source"] in DEVELOPMENT_SOURCES]
    ind = [r for r in negatives if r["source"] not in DEVELOPMENT_SOURCES]
    return {
        "rule": (
            f"lowest two-decimal score at which at most {CALIBRATION_MAX_FPR:.0%} of the "
            "negative split still gets a canonical hit at or above it"
        ),
        "max_false_positive_rate": CALIBRATION_MAX_FPR,
        "negatives": len(scores),
        "suggested_threshold": suggested,
        "threshold_in_use": CONFIDENCE_THRESHOLD,
        "in_sample_false_positives": sum(1 for s in scores if s >= suggested),
        "leave_one_out_false_positives": loo_false_pos,
        "first_threshold": {
            "value": FIRST_THRESHOLD,
            "development_negatives": len(dev),
            "development_false_positives": sum(
                1 for r in dev if r["top_score"][method] >= FIRST_THRESHOLD
            ),
            "independent_negatives": len(ind),
            "independent_false_positives": sum(
                1 for r in ind if r["top_score"][method] >= FIRST_THRESHOLD
            ),
        },
    }


def _threshold_sweep(
    rows: list[dict[str, Any]], method: str = "hybrid"
) -> list[dict[str, Any]]:
    """What other thresholds would do, from each fixture's top score (canonical tier)."""
    negatives = [r for r in rows if r["split"] == NEGATIVE_SPLIT]
    sweep = []
    for threshold in sorted(set(SWEEP_THRESHOLDS) | {CONFIDENCE_THRESHOLD}):
        entry: dict[str, Any] = {
            "threshold": threshold,
            "negatives": len(negatives),
            "false_positives": sum(
                1 for r in negatives if r["top_score"][method] >= threshold
            ),
        }
        for split in POSITIVE_SPLITS:
            positives = [r for r in rows if r["split"] == split]
            answered = [r for r in positives if r["top_score"][method] >= threshold]
            entry[split] = {
                "num_tasks": len(positives),
                "answered": len(answered),
                "answered_correct@1": sum(
                    1 for r in answered if r["metrics"][method]["r1"]
                ),
            }
        sweep.append(entry)
    return sweep


def evaluate(
    *,
    data_dir: Path,
    fixtures_path: Path,
    per_fixture: bool = False,
) -> dict[str, Any]:
    """Run every method over every fixture and return per-split metrics.

    The report has `splits.<name>.methods.<method>` recall metrics for the positive splits,
    false-positive and abstention metrics for the negative split, each fixture's share of
    query tokens found in its expected card, the confidence calibration of both tiers, and
    the confident rate per query length on the long-negative split. Wherever the
    with-clusters method is reported, a `single_threshold` entry next to it says what one
    threshold for both tiers would have given.

    `splits.cluster_positive.by_source.<source>` says how often the expected Tier 2
    cluster is ranked first, in the top 3 and flagged confident, and
    `cluster_threshold_sweep` what other Tier 2 thresholds would give on that split and
    on both negative splits. Fixtures that name a cluster the mined data does not contain
    raise `StaleClusterReferenceError`.
    """
    all_fixtures = json.loads(Path(fixtures_path).read_text(encoding="utf-8"))
    long_tasks = [t for t in all_fixtures if t.get("split") == LONG_NEGATIVE_SPLIT]
    label_tasks = [t for t in all_fixtures if t.get("split") == CLUSTER_POSITIVE_SPLIT]
    fixtures = [
        t
        for t in all_fixtures
        if t.get("split") not in (LONG_NEGATIVE_SPLIT, CLUSTER_POSITIVE_SPLIT)
    ]
    conn, provider, lsa_info = _open_with_lsa(Path(data_dir))
    try:
        canon_tokens = {
            inv_id: set(card_tokens(text)) for inv_id, text in card_texts(conn).items()
        }
        n_clusters = int(
            conn.execute("SELECT COUNT(*) FROM v_agent_unmapped_clusters").fetchone()[0]
        )
        meta = {
            row[0]: (" ".join(row[1] or []).lower(), " ".join(row[2] or []).lower())
            for row in conn.execute(
                "SELECT invariant_id, common_exceptions, inductive_helpers FROM canonical_invariants"
            ).fetchall()
        }

        # Every cluster a fixture names must exist before anything is scored.
        cluster_labels = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT cluster_id, label FROM v_agent_unmapped_clusters"
            ).fetchall()
        }
        by_label: dict[str, list[str]] = {}
        for cluster_id, label in sorted(cluster_labels.items()):
            by_label.setdefault(label, []).append(cluster_id)
        problems: list[str] = []
        relocated: list[str] = []
        cluster_tasks = _mined_cluster_tasks(conn)
        for task in label_tasks:
            refs = _resolve_cluster_refs(
                task, "expected_clusters", cluster_labels, by_label, problems, relocated
            )
            if not task.get("expected_clusters"):
                problems.append(f"{task.get('id', '?')}: no `expected_clusters`")
            cluster_tasks.append(
                {
                    "id": task["id"],
                    "source": task.get("source", LABEL_SOURCE),
                    "code": task["code"],
                    "expected_clusters": [ref["id"] for ref in refs],
                }
            )
        fair_by_fixture: dict[str, dict[str, list[str]]] = {}
        for task in fixtures:
            refs = _resolve_cluster_refs(
                task, "fair_clusters", cluster_labels, by_label, problems, relocated
            )
            fair: dict[str, list[str]] = {strength: [] for strength in FAIR_STRENGTHS}
            for ref in refs:
                strength = ref.get("strength", FAIR_STRENGTHS[0])
                if strength not in fair:
                    problems.append(
                        f"{task['id']} fair_clusters: {ref['id']} has strength "
                        f"{strength!r}, not one of {list(FAIR_STRENGTHS)}"
                    )
                    continue
                fair[strength].append(ref["id"])
            fair_by_fixture[task["id"]] = fair
        if problems:
            raise _stale_reference_error(
                problems, len(cluster_labels), Path(data_dir), Path(fixtures_path)
            )
        cluster_tokens = {
            item_id: set(card_tokens(text))
            for item_id, text in card_texts(
                conn, include_unmapped_clusters=True
            ).items()
            if item_id in cluster_labels
        }

        rows: list[dict[str, Any]] = []
        for task in fixtures:
            code = task["code"]
            expected = list(task.get("expected_invariants") or [])
            split = task.get("split") or (NEGATIVE_SPLIT if not expected else "lexical")

            with_clusters_wide = suggest_invariants(
                conn, code, include_unmapped_clusters=True, limit=RANK_DEPTH * 5
            )
            with_clusters_top = with_clusters_wide["results"][:RANK_DEPTH]
            single_top = sorted(
                with_clusters_wide["results"], key=_uncalibrated_sort_key
            )[:RANK_DEPTH]
            reports = {
                "bm25": suggest_invariants(
                    conn, code, include_unmapped_clusters=False, limit=RANK_DEPTH,
                    expand_concepts=False,
                ),
                "hybrid": suggest_invariants(
                    conn, code, include_unmapped_clusters=False, limit=RANK_DEPTH
                ),
                "hybrid_with_clusters": {
                    **with_clusters_wide,
                    "results": with_clusters_top,
                    "no_confident_match": not any(
                        h["confident"] for h in with_clusters_top
                    ),
                },
                "hybrid_lsa": suggest_invariants(
                    conn,
                    code,
                    query_embedding=provider.embed_query(
                        " ".join(extract_code_signals(code)["tokens"]) or code
                    ),
                    include_unmapped_clusters=False,
                    limit=RANK_DEPTH,
                ),
            }  # fmt: skip
            ranked = {
                name: [h["id"] for h in rep["results"]] for name, rep in reports.items()
            }
            ranked["keyword_baseline"] = _keyword_baseline(code, canon_tokens)

            row: dict[str, Any] = {
                "id": task["id"],
                "split": split,
                "source": task.get("source", "maintainer"),
                "expected": expected,
                "token_share": round(_token_share(code, expected, canon_tokens), 4),
                "metrics": {m: _score_rankings(ranked[m], expected) for m in METHODS},
                "single_metrics": _score_rankings(
                    [h["id"] for h in single_top], expected
                ),
                "top": {m: (ranked[m][0] if ranked[m] else None) for m in METHODS},
                "top_score": {
                    m: max((h["score"] for h in reports[m]["results"]), default=0.0)
                    for m in CONFIDENCE_METHODS
                },
                "answered": {
                    m: not reports[m]["no_confident_match"] for m in CONFIDENCE_METHODS
                },
                # Of the with-clusters report: the best score per tier, and whether the
                # query would be confident with one threshold for both tiers.
                "tier_best": _tier_best(with_clusters_top),
                SINGLE_THRESHOLD: any(
                    h["score"] >= CONFIDENCE_THRESHOLD for h in single_top
                ),
                # The listed with-clusters hits, and the Tier 2 clusters recorded as a
                # fair description of this fixture (only negatives carry any).
                "hits": _hit_rows(reports[WITH_CLUSTERS]["results"]),
                "fair": fair_by_fixture[task["id"]],
            }
            top3 = ranked["hybrid"][:3]
            row["exception_hit"] = any(
                kw.lower() in " ".join(meta.get(i, ("", ""))[0] for i in top3)
                for kw in task.get("expected_exception_keywords", [])
            )
            row["helper_hit"] = any(
                kw.lower() in " ".join(meta.get(i, ("", ""))[1] for i in top3)
                for kw in task.get("expected_helper_keywords", [])
            )
            rows.append(row)
        long_rows = _long_negative_rows(conn, long_tasks)
        cluster_rows = _cluster_positive_rows(conn, cluster_tasks, cluster_tokens)
    finally:
        conn.close()

    effective_cluster_threshold = round(
        confidence_threshold_for("empirical_cluster", n_clusters=n_clusters), 4
    )
    report: dict[str, Any] = {
        # `num_tasks` counts everything that is scored, the cluster positives sampled from
        # the mined data at run time included; `num_fixtures` only what `fixtures.json` holds.
        "num_tasks": len(rows) + len(long_tasks) + len(cluster_rows),
        "num_fixtures": len(all_fixtures),
        "confidence_threshold": CONFIDENCE_THRESHOLD,
        "cluster_confidence_threshold": effective_cluster_threshold,
        "corpus": {
            "canonical_cards": len(canon_tokens),
            "unmapped_clusters": n_clusters,
        },
        "methods": dict(METHODS),
        "lsa": lsa_info,
        "splits": {},
    }

    for split in POSITIVE_SPLITS:
        split_rows = [r for r in rows if r["split"] == split]
        if not split_rows:
            continue
        shares = [r["token_share"] for r in split_rows]
        primary = {r["expected"][0] for r in split_rows if r["expected"]}
        per_invariant: dict[str, int] = {}
        for r in split_rows:
            for inv in r["expected"]:
                per_invariant[inv] = per_invariant.get(inv, 0) + 1
        entry: dict[str, Any] = {
            "num_tasks": len(split_rows),
            "invariants_covered": len(per_invariant),
            "invariants_covered_as_primary": len(primary),
            "min_fixtures_per_invariant": min(per_invariant.values())
            if per_invariant
            else 0,
            "token_share": {
                "mean": round(sum(shares) / len(shares), 4),
                "min": round(min(shares), 4),
                "max": round(max(shares), 4),
            },
            "methods": {m: _aggregate(split_rows, m) for m in METHODS},
            SINGLE_THRESHOLD: _aggregate(
                _single_threshold_view(split_rows), WITH_CLUSTERS
            ),
            "by_source": {},
        }
        for source in sorted({r["source"] for r in split_rows}):
            src_rows = [r for r in split_rows if r["source"] == source]
            src_shares = [r["token_share"] for r in src_rows]
            entry["by_source"][source] = {
                "num_tasks": len(src_rows),
                "token_share_mean": round(sum(src_shares) / len(src_shares), 4),
                "methods": {m: _aggregate(src_rows, m) for m in METHODS},
            }
        if split == "lexical":
            entry["hybrid_exception_hit@3"] = round(
                sum(1 for r in split_rows if r["exception_hit"]) / len(split_rows), 4
            )
            entry["hybrid_helper_hit@3"] = round(
                sum(1 for r in split_rows if r["helper_hit"]) / len(split_rows), 4
            )
        report["splits"][split] = entry

    negatives = [r for r in rows if r["split"] == NEGATIVE_SPLIT]
    if negatives:
        neg_entry: dict[str, Any] = {
            "num_tasks": len(negatives),
            "methods": {m: _negative_summary(negatives, m) for m in CONFIDENCE_METHODS},
            SINGLE_THRESHOLD: _rate_summary([r[SINGLE_THRESHOLD] for r in negatives]),
            "by_source": {},
        }
        for source in sorted({r["source"] for r in negatives}):
            src_rows = [r for r in negatives if r["source"] == source]
            neg_entry["by_source"][source] = {
                m: _negative_summary(src_rows, m) for m in CONFIDENCE_METHODS
            }
            neg_entry["by_source"][source][SINGLE_THRESHOLD] = _rate_summary(
                [r[SINGLE_THRESHOLD] for r in src_rows]
            )
        # The same with-clusters queries when a confident hit on a cluster that fairly
        # describes the fixture is not counted as a false positive. The entries above
        # keep their meaning: there every confident hit counts.
        fair_entry: dict[str, Any] = {SINGLE_THRESHOLD: {}}
        for key, strengths in (
            (EXCLUDING_FAIR, FAIR_STRENGTHS[:1]),
            (EXCLUDING_FAIR_OR_PARTIAL, FAIR_STRENGTHS),
        ):
            fair_entry[key] = {
                "fixtures_with_fair_cluster": sum(
                    1 for r in negatives if _fair_ids(r, strengths)
                ),
                # Negatives on which a fair cluster is itself flagged confident.
                "fair_cluster_confident": sum(
                    1
                    for r in negatives
                    if any(
                        confident and cid in _fair_ids(r, strengths)
                        for _, cid, _, confident in r["hits"]
                    )
                ),
                **_rate_summary([_unfair_confident(r, strengths) for r in negatives]),
            }
            fair_entry[SINGLE_THRESHOLD][key] = {
                "fair_cluster_confident": sum(
                    1
                    for r in negatives
                    if any(
                        score >= CONFIDENCE_THRESHOLD and cid in _fair_ids(r, strengths)
                        for _, cid, score, _ in r["hits"]
                    )
                ),
                **_rate_summary(
                    [
                        _unfair_confident(r, strengths, CONFIDENCE_THRESHOLD)
                        for r in negatives
                    ]
                ),
            }
        neg_entry["fair_clusters"] = fair_entry
        report["splits"][NEGATIVE_SPLIT] = neg_entry

        report["abstention"] = {}
        for split in POSITIVE_SPLITS:
            positives = [r for r in rows if r["split"] == split]
            if positives:
                entry = {
                    m: _abstention(positives, negatives, m) for m in CONFIDENCE_METHODS
                }
                entry[SINGLE_THRESHOLD] = _abstention(
                    _single_threshold_view(positives),
                    _single_threshold_view(negatives),
                    WITH_CLUSTERS,
                )
                report["abstention"][f"{split}_vs_negative"] = entry
        report["calibration"] = _calibration(negatives)
        report["calibration"]["clusters"] = _cluster_calibration(negatives, n_clusters)
        report["threshold_sweep"] = _threshold_sweep(rows)

    if long_tasks:
        report["splits"][LONG_NEGATIVE_SPLIT] = _long_negative_summary(
            long_tasks, long_rows
        )

    if cluster_rows:
        report["splits"][CLUSTER_POSITIVE_SPLIT] = {
            "num_tasks": len(cluster_rows),
            "clusters_covered": len(
                {cid for r in cluster_rows for cid in r["expected"]}
            ),
            "mined_per_cluster": MINED_PER_CLUSTER,
            "references_followed_by_label": len(relocated),
            "by_source": {
                source: _cluster_positive_summary(
                    [r for r in cluster_rows if r["source"] == source]
                )
                for source in sorted({r["source"] for r in cluster_rows})
            },
        }
    if negatives:
        report["cluster_threshold_sweep"] = _cluster_threshold_sweep(
            negatives, long_rows, cluster_rows
        )

    if per_fixture:
        report["fixtures"] = [
            {
                "id": r["id"],
                "split": r["split"],
                "source": r["source"],
                "expected": r["expected"],
                "token_share": r["token_share"],
                "top": r["top"],
                "top_score": r["top_score"],
                "answered": r["answered"],
                "tier_best": r["tier_best"],
                SINGLE_THRESHOLD: r[SINGLE_THRESHOLD],
                "rank": {
                    m: (
                        round(1 / r["metrics"][m]["mrr"])
                        if r["metrics"][m]["mrr"]
                        else None
                    )
                    for m in METHODS
                },
                **(
                    {"fair_clusters": r["fair"]} if r["split"] == NEGATIVE_SPLIT else {}
                ),
            }
            for r in rows
        ]
        for r in cluster_rows:
            mrr = r["metrics"][WITH_CLUSTERS]["mrr"]
            report["fixtures"].append(
                {
                    "id": r["id"],
                    "split": r["split"],
                    "source": r["source"],
                    "expected": r["expected"],
                    "token_share": r["token_share"],
                    "top": r["top"],
                    "top_score": r["top_score"],
                    "answered": r["answered"],
                    "tier_best": r["tier_best"],
                    SINGLE_THRESHOLD: r[SINGLE_THRESHOLD],
                    "rank": {WITH_CLUSTERS: round(1 / mrr) if mrr else None},
                    "expected_score": r["expected_score"],
                    "expected_confident": r["expected_confident"],
                }
            )
        for task in long_tasks:
            report["fixtures"].append(
                {
                    "id": task["id"],
                    "split": LONG_NEGATIVE_SPLIT,
                    "source": task.get("source", "maintainer"),
                    "expected": [],
                    "token_share": 0.0,
                    "windows": [
                        {
                            "length": r["length"],
                            "window": r["window"],
                            "tokens": r["tokens"],
                            "top": r["top"],
                            "top_score": r["top_score"],
                            "answered": r["answered"],
                            SINGLE_THRESHOLD: r[SINGLE_THRESHOLD],
                            "unnormalised": r["unnormalised"],
                        }
                        for r in long_rows
                        if r["id"] == task["id"]
                    ],
                }
            )
    return report


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _method_table(methods: dict[str, Any]) -> list[str]:
    lines = [
        "| Method | Recall@1 (95% CI) | Recall@3 | Recall@5 | MRR |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for key, label in METHODS.items():
        m = methods.get(key)
        if not m:
            continue
        lo, hi = m["recall@1_ci95"]
        lines.append(
            f"| {label} | {m['recall@1']:.3f} ({lo:.2f}–{hi:.2f}) | {m['recall@3']:.3f} "
            f"| {m['recall@5']:.3f} | {m['mrr']:.3f} |"
        )
    return lines


def _fp_cell(summary: dict[str, Any]) -> str:
    lo, hi = summary["false_positive_rate_ci95"]
    return (
        f"{summary['false_positives']} of {summary['num_tasks']} "
        f"({summary['false_positive_rate']:.3f}, {lo:.2f}–{hi:.2f})"
    )


def render_results_markdown(report: dict[str, Any]) -> str:
    """Render benchmarks/RESULTS.md from an `evaluate()` report (deterministic)."""
    splits = report["splits"]
    lsa = report["lsa"]
    corpus = report["corpus"]
    neg = splits.get(NEGATIVE_SPLIT)
    long_neg = splits.get(LONG_NEGATIVE_SPLIT)
    out: list[str] = []

    def para(*parts: str) -> None:
        out.append(" ".join(parts))
        out.append("")

    out += [
        "# Invariant-suggestion retrieval benchmark",
        "",
        "<!-- Generated by `python benchmarks/eval_recall.py --write-results`. Do not edit by",
        "hand: change the fixtures or the ranker and regenerate. -->",
        "",
        "## Read this first",
        "",
        "- Every fixture for a canonical invariant and every short negative was written with",
        "  the catalog cards in view: by the maintainers, by the auditor of issue #26, and by",
        "  one further author working from the card list. The long negatives are model-written",
        "  files on assigned topics. **None of them is blind-labelled**, none is code sampled",
        "  from real repositories, and no expected answer was checked by a second labeller.",
        f"- The `{CLUSTER_POSITIVE_SPLIT}` split, whose expected answers are Tier 2 clusters,",
        f"  is the one place with code from real repositories (its `{MINED_SOURCE}` source).",
        "  Its expected answers are the clustering's own assignments, and both of its sources",
        "  share vocabulary with the cluster cards they are scored against.",
        "- The sets are **small**. Intervals below are 95% Wilson intervals, and they are wide.",
        "- The `lexical` split shares vocabulary with the cards it is scored against. A high",
        "  number there shows that keyword lookup works and nothing more.",
        "- The ranker is lexical: BM25 over identifier tokens plus a hand-written concept",
        "  lexicon. There is no learned embedding model in the CLI or the MCP server.",
        "",
        "## Splits",
        "",
        (
            "| Split | Fixtures | Invariants covered | Query tokens found in the expected card:"
            " mean (min–max) | What it is |"
        ),
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for split in POSITIVE_SPLITS:
        s = splits.get(split)
        if not s:
            continue
        ts = s["token_share"]
        out.append(
            f"| `{split}` | {s['num_tasks']} | {s['invariants_covered']} of "
            f"{corpus['canonical_cards']} (at least {s['min_fixtures_per_invariant']} each) | "
            f"{ts['mean']:.0%} ({ts['min']:.0%}–{ts['max']:.0%}) | {SPLIT_NOTES[split]} |"
        )
    if neg:
        out.append(
            f"| `{NEGATIVE_SPLIT}` | {neg['num_tasks']} | n/a | n/a | "
            f"{SPLIT_NOTES[NEGATIVE_SPLIT]} |"
        )
    if long_neg:
        out.append(
            f"| `{LONG_NEGATIVE_SPLIT}` | {long_neg['num_tasks']} files, "
            f"{long_neg['windows']} queries | n/a | n/a | {SPLIT_NOTES[LONG_NEGATIVE_SPLIT]} |"
        )
    cluster_pos = splits.get(CLUSTER_POSITIVE_SPLIT)
    if cluster_pos:
        by_source = cluster_pos["by_source"]
        out.append(
            f"| `{CLUSTER_POSITIVE_SPLIT}` | "
            + " + ".join(f"{e['num_tasks']} `{src}`" for src, e in by_source.items())
            + f" | n/a ({cluster_pos['clusters_covered']} of {corpus['unmapped_clusters']} "
            "Tier 2 clusters) | "
            + ", ".join(
                f"`{src}` {e['token_share_mean']:.0%}" for src, e in by_source.items()
            )
            + f" (means, expected cluster card) | {SPLIT_NOTES[CLUSTER_POSITIVE_SPLIT]} |"
        )
    out.append("")
    para(
        '"Query tokens found in the expected card" is, per fixture, the share of the query\'s',
        "distinct identifier tokens (shared tokenizer, no stemming) that also occur in the text",
        "of an expected card. `--per-fixture` prints the value for every fixture.",
    )
    out += ["Where the fixtures come from (`source` in `fixtures.json`):", ""]
    sources = sorted({src for s in splits.values() for src in s.get("by_source", {})})
    for src in sources:
        counts = ", ".join(
            f"{_source_count(splits[name], src)} {name}"
            for name in (
                *POSITIVE_SPLITS,
                NEGATIVE_SPLIT,
                LONG_NEGATIVE_SPLIT,
                CLUSTER_POSITIVE_SPLIT,
            )
            if name in splits and _source_count(splits[name], src)
        )
        out.append(
            f"- `{src}` ({counts}): {SOURCE_NOTES.get(src, 'see fixtures.json')}."
        )
    out += ["", "## Methods", ""]
    para(
        f"All methods rank the same {corpus['canonical_cards']} canonical cards. The",
        f"with-clusters method also ranks the {corpus['unmapped_clusters']} unmapped Tier 2",
        "clusters, so its numbers move whenever `data/mined/` is regenerated.",
    )
    for key, label in METHODS.items():
        out.append(f"- `{key}`: {label}.")
    out.append("")
    para(
        "The LSA method is TF-IDF + truncated SVD **fitted on the",
        f"{lsa['fit_on_cards']} canonical cards being ranked** ({lsa['vocabulary']} vocabulary",
        f"terms). Its effective dimension is {lsa['effective_dim']}, zero-padded to",
        f"{lsa['padded_dim']}. It is not a pretrained embedding model, and it is reachable only",
        "through the Python API (`hybrid_query(..., query_embedding=...)`): the CLI and the MCP",
        "server do not embed queries.",
    )

    for split in POSITIVE_SPLITS:
        s = splits.get(split)
        if not s:
            continue
        out += [f"## Results: `{split}` split ({s['num_tasks']} fixtures)", ""]
        out += _method_table(s["methods"])
        out.append("")
        if split == "lexical":
            para(
                "The top 3 hybrid results contain an expected exception keyword on",
                f"{s['hybrid_exception_hit@3']:.3f} of these fixtures and an expected helper",
                f"keyword on {s['hybrid_helper_hit@3']:.3f}.",
            )
        if len(s["by_source"]) > 1:
            out += [
                "By fixture source. Only the `independent` row was unseen while the lexicon was",
                "written; the gap between the rows is the lexicon's fit to queries its author saw.",
                "",
                (
                    "| Source | Fixtures | Tokens in expected card (mean) | Hybrid Recall@1 (95% CI) "
                    "| Hybrid Recall@3 | Hybrid Recall@5 | BM25-only Recall@1 | Baseline Recall@1 |"
                ),
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
            for src, entry in s["by_source"].items():
                m = entry["methods"]["hybrid"]
                lo, hi = m["recall@1_ci95"]
                out.append(
                    f"| `{src}` | {entry['num_tasks']} | {entry['token_share_mean']:.0%} | "
                    f"{m['recall@1']:.3f} ({lo:.2f}–{hi:.2f}) | {m['recall@3']:.3f} | "
                    f"{m['recall@5']:.3f} | {entry['methods']['bm25']['recall@1']:.3f} | "
                    f"{entry['methods']['keyword_baseline']['recall@1']:.3f} |"
                )
            out.append("")

    if neg:
        cal = report["calibration"]
        first = cal["first_threshold"]
        out += ["## Abstention: the `negative` split and the confidence thresholds", ""]
        para(
            "Every hit carries a `score` in [0, 1) that is a fixed function of its BM25",
            "evidence and of the size of the query: above a reference size the evidence is",
            "divided by the square root of the query's relative size, which leaves the",
            'lexical ranking as it was (see "Query length" below). A canonical hit is',
            f"`confident` when its score reaches **{report['confidence_threshold']}**, a Tier 2",
            f"cluster hit when it reaches **{report['cluster_confidence_threshold']}**. When no",
            "returned hit is confident the tool reports `no_confident_match: true`; the hits",
            "it still lists are leads.",
        )
        para(
            f"How the canonical threshold was chosen: the {cal['rule']}",
            f"({cal['negatives']} fixtures).",
            f"On this run that rule gives {cal['suggested_threshold']}; the value compiled into",
            f"`invariant_miner.query.CONFIDENCE_THRESHOLD` is {cal['threshold_in_use']}.",
            "This is an in-sample choice. Choosing the threshold without one negative and",
            "testing it on that one, for each negative in turn, gives",
            f"{cal['leave_one_out_false_positives']} false positives out of {cal['negatives']}.",
            "The compiled value is never looser than the rule and may be stricter; the",
            f"`{LONG_NEGATIVE_SPLIT}` split is not used to choose it.",
        )
        para(
            f"An earlier threshold of {first['value']} was fixed from the",
            f"{first['development_negatives']} `maintainer` and `auditor` negatives alone. With",
            f"the current scoring it gives {first['development_false_positives']} false",
            f"positives on those and {first['independent_false_positives']} on the",
            f"{first['independent_negatives']} `independent` negatives, which were read only",
            "afterwards. A threshold calibrated on a handful of negatives does not transfer;",
            "expect the current one to be optimistic too.",
        )
        out += _cluster_threshold_paragraphs(report, cal["clusters"])
        out += [
            (
                "False positives (a confident hit on code with no applicable invariant) at "
                f"{report['confidence_threshold']} for canonical hits and "
                f"{report['cluster_confidence_threshold']} for Tier 2 hits:"
            ),
            "",
            (
                "| Negatives | Canonical tier: false positives (rate, 95% CI) "
                "| With Tier 2 clusters: false positives (rate, 95% CI) "
                f"| With Tier 2 clusters, {report['confidence_threshold']} for both tiers |"
            ),
            "| --- | ---: | ---: | ---: |",
        ]
        for src, entry in neg["by_source"].items():
            out.append(
                f"| `{src}` | {_fp_cell(entry['hybrid'])} | "
                f"{_fp_cell(entry[WITH_CLUSTERS])} | {_fp_cell(entry[SINGLE_THRESHOLD])} |"
            )
        out.append(
            f"| all | {_fp_cell(neg['methods']['hybrid'])} | "
            f"{_fp_cell(neg['methods'][WITH_CLUSTERS])} | "
            f"{_fp_cell(neg[SINGLE_THRESHOLD])} |"
        )
        out += [
            "",
            "What the thresholds cost on positives, and the precision and recall of abstention",
            "(abstaining is correct only on negatives):",
            "",
            (
                "| Positives | Tier | Positives answered | Answered and correct at rank 1 "
                "| Precision of a confident top hit | Abstention precision | Abstention recall |"
            ),
            "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for split in POSITIVE_SPLITS:
            s = splits.get(split)
            ab = report.get("abstention", {}).get(f"{split}_vs_negative")
            if not s or not ab:
                continue
            for m, a, tier in (
                (s["methods"]["hybrid"], ab["hybrid"], "canonical"),
                (s["methods"][WITH_CLUSTERS], ab[WITH_CLUSTERS], "canonical + Tier 2"),
                (
                    s[SINGLE_THRESHOLD],
                    ab[SINGLE_THRESHOLD],
                    f"canonical + Tier 2, {report['confidence_threshold']} for both tiers",
                ),
            ):
                out.append(
                    f"| `{split}` | {tier} | {m['answered']:.3f} | {m['answered_correct@1']:.3f} | "
                    f"{_fmt(a['confident_top1_precision'])} | {_fmt(a['precision'])} | "
                    f"{_fmt(a['recall'])} |"
                )
        out.append("")
        para(
            '"Positives answered" is the share of positive fixtures on which the tool did not',
            'abstain. "Precision of a confident top hit" counts, over the positives of that',
            "split plus all negatives, how often a query with a confident hit has an expected",
            "invariant at rank 1.",
        )
        para(
            f'The "{report["confidence_threshold"]} for both tiers" rows hold cluster hits',
            "to the canonical threshold and rank both tiers by raw uncalibrated score.",
            "Against them, the calibrated Tier 2 threshold both removes negative answers",
            "that rested on a cluster alone and orders cross-tier hits on a common",
            "confidence scale (`e / e*_tier`), preventing unconfident Tier 2 clusters from",
            "displacing stronger canonical hits while keeping raw `score` unchanged.",
            "What the threshold costs on code that a cluster does describe is measured",
            f"separately, on the `{CLUSTER_POSITIVE_SPLIT}` split below.",
        )
        out += [
            "Other thresholds, canonical tier (counts of fixtures):",
            "",
            (
                "| Threshold | Negatives with a confident hit | `paraphrase` answered "
                "| ... of which correct at rank 1 | `lexical` answered | ... of which correct at rank 1 |"
            ),
            "| ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for row in report["threshold_sweep"]:
            p = row.get(
                "paraphrase", {"answered": 0, "num_tasks": 0, "answered_correct@1": 0}
            )
            lx = row.get(
                "lexical", {"answered": 0, "num_tasks": 0, "answered_correct@1": 0}
            )
            mark = (
                " (in use)"
                if row["threshold"] == report["confidence_threshold"]
                else ""
            )
            out.append(
                f"| {row['threshold']:.2f}{mark} | {row['false_positives']} of {row['negatives']} | "
                f"{p['answered']} of {p['num_tasks']} | {p['answered_correct@1']} | "
                f"{lx['answered']} of {lx['num_tasks']} | {lx['answered_correct@1']} |"
            )
        out.append("")

    if long_neg:
        out += _long_negative_section(report, long_neg, neg)

    if cluster_pos:
        out += _cluster_positive_section(report, cluster_pos, neg)

    out += [
        "## Limits of this benchmark",
        "",
        "- Positive fixtures are one statement or one small function each. There is no long",
        "  positive split, so this file does not measure how often a relevant passage is",
        "  still answered when it arrives inside a long query. Length normalisation makes",
        "  that less likely, on purpose: a few matching lines in a long unrelated file score",
        "  like incidental matches.",
        f"- The `{LONG_NEGATIVE_SPLIT}` files are model-written, not sampled from real",
        "  repositories, and each length has few queries. Read the intervals, not the rates.",
        "- The concept lexicon, the list of generic code words and the `auditor` and",
        "  `maintainer` fixtures were all in view while the ranker was built. The `independent`",
        "  fixtures were not, but their author had read the cards, and the confidence",
        "  threshold was later re-chosen with the `independent` negatives included.",
        "- Rows that include Tier 2 clusters depend on the mined data and its cluster labels.",
        f"- The `{CLUSTER_POSITIVE_SPLIT}` split has no source that is independent of the cluster",
        f"  cards' vocabulary. The `{MINED_SOURCE}` queries are members of the clusters whose",
        "  labels were written from samples of those members. The",
        f"  `{LABEL_SOURCE}` queries were written from the labels, and although their author",
        "  was told not to echo them, they share more tokens with the expected card than the",
        "  mined ones do: a label names the check by the words code uses for it. Read both as",
        "  the `lexical` split is read, not as the `paraphrase` split; on code that words the",
        "  same check differently the expected cluster will be found and called confident less",
        "  often than either source shows.",
        f"- An expected answer in the `{MINED_SOURCE}` source is a cluster membership produced",
        "  by the clustering. Nobody checked that the cluster's label is true of that member,",
        "  and a label only has to be true of most of the sample it was written from.",
        "- Many Tier 2 clusters overlap (several are about non-empty collections, others about",
        "  length limits). Only the cluster a query was drawn from or written for counts as",
        "  expected, so a hit on an equally fitting neighbour is scored as a miss.",
        "- The clusters that fairly describe a short negative (`fair_clusters`) were judged in",
        "  one labelling pass and one review, both by language models. That judgement decides",
        '  the "fair matches not counted" figures, on a set small enough for one fixture to',
        "  move the rule. The long negatives are not checked against the clusters, so every",
        "  confident cluster hit on them still counts as a false positive.",
        "- No pretrained embedding model has been evaluated.",
        "",
        "## Reproduce",
        "",
        "```bash",
        "pip install -e ./miner",
        "python benchmarks/eval_recall.py                  # JSON report",
        "python benchmarks/eval_recall.py --per-fixture    # adds one row per fixture",
        "python benchmarks/eval_recall.py --write-results  # regenerate this file",
        "python benchmarks/eval_recall.py --check-results  # fail if this file is stale",
        "```",
    ]
    return "\n".join(out) + "\n"


def _long_negative_section(
    report: dict[str, Any], long_neg: dict[str, Any], neg: dict[str, Any] | None
) -> list[str]:
    """The per-length table: does unrelated code become confident as the query grows?"""
    threshold = report["confidence_threshold"]
    cluster_threshold = report["cluster_confidence_threshold"]
    languages = long_neg.get("languages") or []
    out = [f"## Query length: the `{LONG_NEGATIVE_SPLIT}` split", ""]
    out.append(
        " ".join(
            [
                "BM25 evidence is a sum over the query's terms, so a longer query collects",
                "more of it whether or not a card applies. The ranker corrects for this",
                "(`QUERY_SIZE_REFERENCE` in `invariant_miner/query/bm25.py`); this split checks the",
                f"result. It holds {long_neg['num_tasks']} source files"
                + (f" ({', '.join(languages)})" if languages else "")
                + " on subjects no card covers.",
                f"The first {long_neg['lines_used']} lines of each file are cut into",
                "consecutive windows of each length below, so every row covers the same text",
                "and only the amount of text per query differs.",
            ]
        )
    )
    out += [
        "",
        (
            f"Confident hits on unrelated code at {threshold} for canonical hits and "
            f"{cluster_threshold} for Tier 2 hits, by query length (count, rate, 95% CI):"
        ),
        "",
        (
            "| Lines per query | Queries | Distinct identifier tokens (median) "
            "| Canonical tier | With Tier 2 clusters "
            f"| With Tier 2 clusters, {threshold} for both tiers "
            "| Canonical tier, without length normalisation |"
        ),
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    if neg:
        out.append(
            f"| `{NEGATIVE_SPLIT}` split (one statement) | {neg['num_tasks']} | n/a | "
            f"{_fp_cell(neg['methods']['hybrid'])} | "
            f"{_fp_cell(neg['methods'][WITH_CLUSTERS])} | "
            f"{_fp_cell(neg[SINGLE_THRESHOLD])} | n/a |"
        )
    for length in LONG_NEGATIVE_LENGTHS:
        entry = long_neg["by_length"][str(length)]
        out.append(
            f"| {length} | {entry['windows']} | {entry['median_tokens']:.0f} | "
            f"{_fp_cell(entry['methods']['hybrid'])} | "
            f"{_fp_cell(entry['methods'][WITH_CLUSTERS])} | "
            f"{_fp_cell(entry[SINGLE_THRESHOLD])} | "
            f"{_fp_cell(entry['unnormalised']['hybrid'])} |"
        )
    out.append("")
    out.append(
        " ".join(
            [
                "The last two columns are what the ranker did before two corrections, kept",
                "to show each defect and that this split detects it. The last applies the",
                "canonical threshold to the raw `bm25_score` of the same top hit, without",
                "length normalisation. The one before it holds cluster hits to the canonical",
                "threshold instead of their own. Both thresholds were calibrated on the",
                f"`{NEGATIVE_SPLIT}` split only, so the two columns of current results are a",
                "check of those thresholds on longer queries, not a fit to them.",
            ]
        )
    )
    out.append("")
    return out


def _count_cell(count: int, n: int) -> str:
    return f"{count} ({count / n:.3f})" if n else f"{count}"


def _cluster_positive_section(
    report: dict[str, Any], cluster_pos: dict[str, Any], neg: dict[str, Any] | None
) -> list[str]:
    """Cluster-labelled positives, fair matches among the negatives, and the Tier 2 sweep."""
    corpus = report["corpus"]
    threshold = report["confidence_threshold"]
    cluster_threshold = report["cluster_confidence_threshold"]
    by_source = cluster_pos["by_source"]
    sweep = report.get("cluster_threshold_sweep", [])
    at = {row["threshold"]: row for row in sweep}
    out = [
        f"## Tier 2 clusters as expected answers: the `{CLUSTER_POSITIVE_SPLIT}` split",
        "",
    ]

    def para(*parts: str) -> None:
        out.append(" ".join(parts))
        out.append("")

    para(
        "Every other positive fixture expects a canonical invariant, so the tables above",
        "cannot show what the Tier 2 threshold costs on code that a cluster does describe.",
        "The queries of this split expect a cluster. They are scored on the default query",
        "path only, since the canonical tier cannot return a cluster, and come from two",
        "sources that are not pooled:",
    )
    out += [
        (
            f"- `{MINED_SOURCE}`: {SOURCE_NOTES[MINED_SOURCE]}. "
            f"{cluster_pos['mined_per_cluster']} snippets per cluster, chosen by a fixed "
            "hash of the predicate ids; clusters whose members carry no source text "
            "contribute none. The expected answer is the cluster the snippet's predicate "
            "belongs to."
        ),
        (
            f"- `{LABEL_SOURCE}`: {SOURCE_NOTES[LABEL_SOURCE]}. The expected answer is the "
            "cluster the snippet was written for."
        ),
        "",
    ]
    out += [
        (
            "| Source | Queries | Clusters covered | Query tokens found in the expected card "
            "(mean) | Expected cluster at rank 1 (95% CI) | In the top 3 | In the top 5 "
            f"| Expected cluster confident (95% CI) | ... with {threshold} for both tiers "
            f"| Any confident hit | ... with {threshold} for both tiers |"
        ),
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for src, entry in by_source.items():
        single = entry[SINGLE_THRESHOLD]
        lo, hi = entry["recall@1_ci95"]
        clo, chi = entry["expected_confident_ci95"]
        slo, shi = single["expected_confident_ci95"]
        out.append(
            f"| `{src}` | {entry['num_tasks']} | {entry['clusters_covered']} of "
            f"{corpus['unmapped_clusters']} | {entry['token_share_mean']:.0%} | "
            f"{entry['recall@1']:.3f} ({lo:.2f}–{hi:.2f}) | {entry['recall@3']:.3f} | "
            f"{entry['recall@5']:.3f} | "
            f"{entry['expected_confident']:.3f} ({clo:.2f}–{chi:.2f}) | "
            f"{single['expected_confident']:.3f} ({slo:.2f}–{shi:.2f}) | "
            f"{entry['answered']:.3f} | {single['answered']:.3f} |"
        )
    out.append("")
    para(
        '"Expected cluster confident" is the share of queries on which the expected cluster',
        "is listed and flagged `confident`: the tool gives the right Tier 2 answer and says",
        'so. "Any confident hit" is the share on which the tool does not abstain; the',
        "difference between the two columns is queries whose only confident hits are other",
        "items, an overlapping cluster among them.",
    )
    kept = []
    for src in by_source:
        loose = at.get(threshold, {}).get(CLUSTER_POSITIVE_SPLIT, {}).get(src)
        strict = at.get(cluster_threshold, {}).get(CLUSTER_POSITIVE_SPLIT, {}).get(src)
        if loose and strict and loose["expected_confident"]:
            kept.append(
                f"{strict['expected_confident']} of {loose['expected_confident']} "
                f"({strict['expected_confident'] / loose['expected_confident']:.0%}) on "
                f"`{src}`"
            )
    if kept:
        para(
            "This is the cost of the Tier 2 threshold. Of the queries whose expected cluster",
            f"is confident with {threshold} for both tiers, {cluster_threshold} keeps",
            " and ".join(kept) + ";",
            "the rest are still listed, as leads.",
        )

    if neg and "fair_clusters" in neg:
        out += _fair_negative_paragraphs(report, neg)
    if sweep:
        out += _cluster_sweep_table(report, sweep, list(by_source))
    return out


def _fair_negative_paragraphs(report: dict[str, Any], neg: dict[str, Any]) -> list[str]:
    """The with-clusters false positives on negatives, with and without fair cluster matches."""
    threshold = report["confidence_threshold"]
    cluster_threshold = report["cluster_confidence_threshold"]
    fair = neg["fair_clusters"]
    clear, loose = fair[EXCLUDING_FAIR], fair[EXCLUDING_FAIR_OR_PARTIAL]
    single_clear = fair[SINGLE_THRESHOLD][EXCLUDING_FAIR]
    cal = report["calibration"]["clusters"]
    out = [f"### The `{NEGATIVE_SPLIT}` split checked against the clusters", ""]
    out.append(
        " ".join(
            [
                f"The `{NEGATIVE_SPLIT}` fixtures are code no canonical invariant applies to.",
                "Nothing says no Tier 2 cluster applies, and clusters describe checks",
                "generic enough to occur in them. Each fixture was therefore compared",
                "with every cluster label and summary, by a language model that was not",
                "shown any score, and its proposals were reviewed afterwards; the review",
                "could remove a proposal or lower its strength, and not add one. The result",
                "is recorded per fixture",
                "(`fair_clusters` in `fixtures.json`) at two strengths. `clear`: the fixture",
                "rejects on a condition (raises, throws, returns an error, a `require`, a",
                "SQL `CHECK`) and the cluster's label is true of that condition. `partial`:",
                "it tests the condition without rejecting on it, or the label fits only",
                f"loosely. {clear['fixtures_with_fair_cluster']} of the {neg['num_tasks']}",
                "fixtures have at least one clear cluster,",
                f"{loose['fixtures_with_fair_cluster']} a clear or partial one.",
            ]
        )
    )
    out += [
        "",
        (
            "Negatives with a confident hit on the default path, counted three ways "
            "(count, rate, 95% CI). The first row is the with-clusters column of the "
            "tables above; in the other two a confident hit on a cluster recorded as fair "
            "for that fixture is not counted, while any other confident hit still is:"
        ),
        "",
        (
            f"| Counted as a false positive | {threshold} canonical, {cluster_threshold} "
            f"Tier 2 (in use) | {threshold} for both tiers |"
        ),
        "| --- | ---: | ---: |",
        (
            f"| every confident hit | {_fp_cell(neg['methods'][WITH_CLUSTERS])} | "
            f"{_fp_cell(neg[SINGLE_THRESHOLD])} |"
        ),
        (
            f"| a confident hit other than a `clear` fair cluster | {_fp_cell(clear)} | "
            f"{_fp_cell(fair[SINGLE_THRESHOLD][EXCLUDING_FAIR])} |"
        ),
        (
            "| a confident hit other than a `clear` or `partial` fair cluster | "
            f"{_fp_cell(loose)} | "
            f"{_fp_cell(fair[SINGLE_THRESHOLD][EXCLUDING_FAIR_OR_PARTIAL])} |"
        ),
        "",
    ]

    def gives(entry: dict[str, Any]) -> str:
        if entry["suggested_threshold"] is None:
            return "no value (the canonical tier alone exceeds the share)"
        return (
            f"{entry['suggested_threshold']} ({entry['in_sample_false_positives']} of "
            f"{cal['negatives']} in sample, {entry['leave_one_out_false_positives']} "
            "leaving one out)"
        )

    out.append(
        " ".join(
            [
                "The rule that produced the Tier 2 threshold counts every confident hit,",
                f"and gives {gives(cal)} on this run. The same rule with `clear` fair",
                f"matches not counted gives {gives(cal[EXCLUDING_FAIR])}, and with",
                "`clear` and `partial` ones not counted",
                f"{gives(cal[EXCLUDING_FAIR_OR_PARTIAL])}. The value compiled into",
                "`invariant_miner.query.CLUSTER_CONFIDENCE_THRESHOLD` is",
                f"{cal['threshold_in_use']}. A `clear` fair cluster is itself confident",
                f"on {clear['fair_cluster_confident']} of the {neg['num_tasks']} negatives",
                f"at that value, and on {single_clear['fair_cluster_confident']} with",
                f"{threshold} for both tiers.",
            ]
        )
    )
    out.append("")
    return out


def _cluster_sweep_table(
    report: dict[str, Any], sweep: list[dict[str, Any]], sources: list[str]
) -> list[str]:
    """One row per Tier 2 threshold: what it lets through and what it keeps."""
    threshold = report["confidence_threshold"]
    cal = report["calibration"]["clusters"]
    has_long = any(row[LONG_NEGATIVE_SPLIT]["windows"] for row in sweep)
    header = (
        f"| Tier 2 threshold | `{NEGATIVE_SPLIT}`: confident, every hit counted "
        f"| `{NEGATIVE_SPLIT}`: confident, `clear` fair matches not counted "
    )
    align = "| ---: | ---: | ---: "
    if has_long:
        header += f"| `{LONG_NEGATIVE_SPLIT}`: confident windows | ... highest rate at one length "
        align += "| ---: | ---: "
    for src in sources:
        header += f"| `{src}`: expected cluster confident "
        align += "| ---: "
    out = [
        (
            f"Other Tier 2 thresholds, with the canonical threshold at {threshold} "
            "throughout (counts, with rates in brackets). The two negative splits are what "
            f"a threshold lets through, the `{CLUSTER_POSITIVE_SPLIT}` columns what it keeps:"
        ),
        "",
        header + "|",
        align + "|",
    ]
    labels: dict[float, list[str]] = {}
    for value, text in (
        (report["cluster_confidence_threshold"], "in use"),
        (cal["suggested_threshold"], "rule"),
        (cal[EXCLUDING_FAIR]["suggested_threshold"], "rule, fair matches not counted"),
    ):
        if value is not None:
            labels.setdefault(value, []).append(text)
    for row in sweep:
        neg_row, long_row = row[NEGATIVE_SPLIT], row[LONG_NEGATIVE_SPLIT]
        mark = (
            f" ({'; '.join(labels[row['threshold']])})"
            if row["threshold"] in labels
            else ""
        )
        line = (
            f"| {row['threshold']:.2f}{mark} | "
            f"{_count_cell(neg_row['false_positives'], neg_row['num_tasks'])} | "
            f"{_count_cell(neg_row[EXCLUDING_FAIR], neg_row['num_tasks'])} "
        )
        if has_long:
            windows = report["splits"][LONG_NEGATIVE_SPLIT]["by_length"]
            worst = max(
                long_row["by_length"][length] / windows[length]["windows"]
                for length in long_row["by_length"]
            )
            line += (
                f"| {_count_cell(long_row['false_positives'], long_row['windows'])} "
                f"| {worst:.3f} "
            )
        for src in sources:
            cell = row[CLUSTER_POSITIVE_SPLIT][src]
            line += f"| {_count_cell(cell['expected_confident'], cell['num_tasks'])} "
        out.append(line + "|")
    out.append("")
    out.append(
        " ".join(
            [
                f'"Rule" marks the value the 5% rule gives on the `{NEGATIVE_SPLIT}` split',
                "with every confident hit counted, and with `clear` fair matches not",
                f"counted. The `{LONG_NEGATIVE_SPLIT}` columns are not used by the rule; they",
                "show whether a value chosen on the short negatives holds on longer",
                "queries, where fair matches are not labelled and every confident hit",
                "counts. The tests require at most 5% of all windows and at most 10% at",
                "any one length.",
            ]
        )
    )
    out.append("")
    return out


def _cluster_threshold_paragraphs(
    report: dict[str, Any], cal: dict[str, Any]
) -> list[str]:
    """Why Tier 2 hits have a threshold of their own and how it was chosen."""
    corpus = report["corpus"]
    suggested = cal["suggested_threshold"]
    if suggested is None:
        gives = (
            "On this run the canonical tier alone exceeds that share, so no Tier 2 "
            "threshold satisfies the rule;"
        )
    else:
        gives = f"On this run that rule gives {suggested};"
    return [
        " ".join(
            [
                "Tier 2 has a stricter threshold because of how many clusters there are.",
                f"The default query path (CLI and MCP) ranks the {corpus['unmapped_clusters']}",
                f"unmapped clusters together with the {corpus['canonical_cards']} canonical",
                "cards, and `no_confident_match` depends on the best score among all of them.",
                "The best of that many incidental scores is higher than the best of the",
                "canonical cards alone, so with one threshold for both tiers the default path",
                "was confident on unrelated code more often than the canonical tier; the",
                f'"{report["confidence_threshold"]} for both tiers" columns below show by how',
                "much.",
            ]
        ),
        "",
        " ".join(
            [
                f"How the Tier 2 threshold was chosen: the {cal['rule']}",
                f"({cal['negatives']} fixtures, {cal['canonical_false_positives']} of which",
                "the canonical tier already gets wrong).",
                gives,
                "the value compiled into",
                "`invariant_miner.query.CLUSTER_CONFIDENCE_THRESHOLD` is",
                f"{cal['threshold_in_use']}. Choosing it without one negative and testing it",
                "on that one, for each negative in turn, gives",
                f"{cal['leave_one_out_false_positives']} false positives out of",
                f"{cal['negatives']}. Raw `score` and `bm25_score` are left unchanged. On",
                "lexical queries, confident hits precede unconfident leads (an unconfident",
                "Tier 2 cluster never outranks a confident canonical card), confident hits",
                "compare by raw `score`, and unconfident leads compare by calibrated",
                "evidence ratio `e / e*_tier(N)` (`calibrated_lexical_score`) whenever the",
                "top canonical lead matches at least two terms (single-term canonical leads",
                "compare by raw `score` so stray overlaps do not displace Tier 2 matches).",
                f"Above {CLUSTER_COUNT_REFERENCE} clusters, the Tier 2 evidence threshold",
                "scales logarithmically with",
                f"`+{CLUSTER_EVIDENCE_LOG_SLOPE:.2f} * ln(N / {CLUSTER_COUNT_REFERENCE})`",
                "to control multiple-comparisons false positives on larger catalogs.",
                "Like the canonical threshold, the reference value is an in-sample choice",
                "and should be rechecked when the mined data is regenerated.",
            ]
        ),
        "",
    ]


def _source_count(split_entry: dict[str, Any], source: str) -> int:
    entry = split_entry.get("by_source", {}).get(source)
    if not entry:
        return 0
    if "num_tasks" in entry:
        return int(entry["num_tasks"])
    return int(entry["hybrid"]["num_tasks"])


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the retrieval benchmark."""
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Evaluate invariant-db retrieval.")
    parser.add_argument("--data-dir", default=str(repo_root / "data"))
    parser.add_argument(
        "--fixtures", default=str(repo_root / "benchmarks" / "fixtures.json")
    )
    parser.add_argument(
        "--results",
        default=str(repo_root / "benchmarks" / "RESULTS.md"),
        help="Path of the generated results file.",
    )
    parser.add_argument(
        "--per-fixture", action="store_true", help="Include per-fixture rows."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--write-results",
        action="store_true",
        help="Regenerate RESULTS.md from this run.",
    )
    group.add_argument(
        "--check-results",
        action="store_true",
        help="Exit 1 if RESULTS.md differs from this run.",
    )
    args = parser.parse_args(argv)

    report = evaluate(
        data_dir=Path(args.data_dir),
        fixtures_path=Path(args.fixtures),
        per_fixture=args.per_fixture,
    )
    results_path = Path(args.results)
    if args.write_results:
        results_path.write_text(render_results_markdown(report), encoding="utf-8")
        print(json.dumps({"status": "written", "results": str(results_path)}, indent=2))
        return 0
    if args.check_results:
        current = (
            results_path.read_text(encoding="utf-8") if results_path.is_file() else ""
        )
        fresh = current == render_results_markdown(report)
        print(
            json.dumps(
                {"status": "ok" if fresh else "stale", "results": str(results_path)}
            )
        )
        return 0 if fresh else 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
