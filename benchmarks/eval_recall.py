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
import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any

from invariant_miner.embeddings import LocalLSAEmbeddingProvider
from invariant_miner.normalizer import build_invariant_card
from invariant_miner.query import (
    CONFIDENCE_THRESHOLD,
    SCORE_HALF_SATURATION,
    card_texts,
    card_tokens,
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
RANK_DEPTH = 10
LSA_REQUESTED_DIM = 128

# Calibration rule for `invariant_miner.query.CONFIDENCE_THRESHOLD`: the lowest two-decimal
# score at which at most this share of the negative split still gets a canonical hit.
CALIBRATION_MAX_FPR = 0.05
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


def _long_negative_rows(conn: Any, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per (file, length, window) of the long-negative split.

    `unnormalised` is what the same top hit would have been called without the ranker's
    length normalisation: the squash applied to its raw `bm25_score`.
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
                    row["top_score"][method] = hits[0]["score"] if hits else 0.0
                    row["answered"][method] = not rep["no_confident_match"]
                    row["unnormalised"][method] = (
                        raw / (raw + SCORE_HALF_SATURATION) >= CONFIDENCE_THRESHOLD
                    )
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


def _threshold_for(scores: list[float], max_fpr: float) -> float:
    """Lowest two-decimal threshold that leaves at most `max_fpr` of `scores` at or above it."""
    if not scores:
        return 0.0
    ranked = sorted(scores, reverse=True)
    allowed = math.floor(max_fpr * len(ranked) + 1e-9)
    if allowed >= len(ranked):
        return 0.0
    return round(math.floor(ranked[allowed] * 100 + 1e-9) / 100 + 0.01, 2)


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
    query tokens found in its expected card, the confidence calibration, and the confident
    rate per query length on the long-negative split.
    """
    all_fixtures = json.loads(Path(fixtures_path).read_text(encoding="utf-8"))
    long_tasks = [t for t in all_fixtures if t.get("split") == LONG_NEGATIVE_SPLIT]
    fixtures = [t for t in all_fixtures if t.get("split") != LONG_NEGATIVE_SPLIT]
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

        rows: list[dict[str, Any]] = []
        for task in fixtures:
            code = task["code"]
            expected = list(task.get("expected_invariants") or [])
            split = task.get("split") or (NEGATIVE_SPLIT if not expected else "lexical")

            reports = {
                "bm25": suggest_invariants(
                    conn, code, include_unmapped_clusters=False, limit=RANK_DEPTH,
                    expand_concepts=False,
                ),
                "hybrid": suggest_invariants(
                    conn, code, include_unmapped_clusters=False, limit=RANK_DEPTH
                ),
                "hybrid_with_clusters": suggest_invariants(
                    conn, code, include_unmapped_clusters=True, limit=RANK_DEPTH
                ),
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
                "top": {m: (ranked[m][0] if ranked[m] else None) for m in METHODS},
                "top_score": {
                    m: (
                        reports[m]["results"][0]["score"]
                        if reports[m]["results"]
                        else 0.0
                    )
                    for m in CONFIDENCE_METHODS
                },
                "answered": {
                    m: not reports[m]["no_confident_match"] for m in CONFIDENCE_METHODS
                },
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
    finally:
        conn.close()

    report: dict[str, Any] = {
        "num_tasks": len(rows) + len(long_tasks),
        "confidence_threshold": CONFIDENCE_THRESHOLD,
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
            "by_source": {},
        }
        for source in sorted({r["source"] for r in negatives}):
            src_rows = [r for r in negatives if r["source"] == source]
            neg_entry["by_source"][source] = {
                m: _negative_summary(src_rows, m) for m in CONFIDENCE_METHODS
            }
        report["splits"][NEGATIVE_SPLIT] = neg_entry

        report["abstention"] = {}
        for split in POSITIVE_SPLITS:
            positives = [r for r in rows if r["split"] == split]
            if positives:
                report["abstention"][f"{split}_vs_negative"] = {
                    m: _abstention(positives, negatives, m) for m in CONFIDENCE_METHODS
                }
        report["calibration"] = _calibration(negatives)
        report["threshold_sweep"] = _threshold_sweep(rows)

    if long_tasks:
        report["splits"][LONG_NEGATIVE_SPLIT] = _long_negative_summary(
            long_tasks, long_rows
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
                "rank": {
                    m: (
                        round(1 / r["metrics"][m]["mrr"])
                        if r["metrics"][m]["mrr"]
                        else None
                    )
                    for m in METHODS
                },
            }
            for r in rows
        ]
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
        "- Every positive fixture and every short negative was written with the catalog cards",
        "  in view: by the maintainers, by the auditor of issue #26, and by one further author",
        "  working from the card list. The long negatives are model-written files on assigned",
        "  topics. **None of them is blind-labelled**, none is code sampled from real",
        "  repositories, and no expected answer was checked by a second labeller.",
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
            for name in (*POSITIVE_SPLITS, NEGATIVE_SPLIT, LONG_NEGATIVE_SPLIT)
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
        out += ["## Abstention: the `negative` split and the confidence threshold", ""]
        para(
            "Every hit carries a `score` in [0, 1) that is a fixed function of its BM25",
            "evidence and of the size of the query: above a reference size the evidence is",
            "divided by the square root of the query's relative size, which leaves the",
            'lexical ranking as it was (see "Query length" below). A hit is `confident` when',
            "its score",
            f"reaches **{report['confidence_threshold']}**. When no returned hit is confident the",
            "tool reports `no_confident_match: true`; the hits it still lists are leads.",
        )
        para(
            f"How the threshold was chosen: the {cal['rule']} ({cal['negatives']} fixtures).",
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
        out += [
            (
                f"False positives at {report['confidence_threshold']} (a confident hit on code with "
                "no applicable invariant):"
            ),
            "",
            (
                "| Negatives | Canonical tier: false positives (rate, 95% CI) "
                "| With Tier 2 clusters: false positives (rate, 95% CI) |"
            ),
            "| --- | ---: | ---: |",
        ]
        for src, entry in neg["by_source"].items():
            out.append(
                f"| `{src}` | {_fp_cell(entry['hybrid'])} | "
                f"{_fp_cell(entry['hybrid_with_clusters'])} |"
            )
        out.append(
            f"| all | {_fp_cell(neg['methods']['hybrid'])} | "
            f"{_fp_cell(neg['methods']['hybrid_with_clusters'])} |"
        )
        out += [
            "",
            "What the threshold costs on positives, and the precision and recall of abstention",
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
            for method, tier in (
                ("hybrid", "canonical"),
                ("hybrid_with_clusters", "canonical + Tier 2"),
            ):
                m = s["methods"][method]
                a = ab[method]
                out.append(
                    f"| `{split}` | {tier} | {m['answered']:.3f} | {m['answered_correct@1']:.3f} | "
                    f"{_fmt(a['confident_top1_precision'])} | {_fmt(a['precision'])} | "
                    f"{_fmt(a['recall'])} |"
                )
        out.append("")
        para(
            '"Positives answered" is the share of positive fixtures on which the tool did not',
            'abstain. "Precision of a confident top hit" counts, over the positives of that',
            "split plus all negatives, how often a confident rank-1 hit is an expected invariant.",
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
    languages = long_neg.get("languages") or []
    out = [f"## Query length: the `{LONG_NEGATIVE_SPLIT}` split", ""]
    out.append(
        " ".join(
            [
                "BM25 evidence is a sum over the query's terms, so a longer query collects",
                "more of it whether or not a card applies. The ranker corrects for this",
                "(`QUERY_SIZE_REFERENCE` in `invariant_miner/query.py`); this split checks the",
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
            f"Confident hits at {threshold} on unrelated code, by query length "
            "(count, rate, 95% CI):"
        ),
        "",
        (
            "| Lines per query | Queries | Distinct identifier tokens (median) "
            "| Canonical tier | With Tier 2 clusters "
            "| Canonical tier, without length normalisation |"
        ),
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    if neg:
        out.append(
            f"| `{NEGATIVE_SPLIT}` split (one statement) | {neg['num_tasks']} | n/a | "
            f"{_fp_cell(neg['methods']['hybrid'])} | "
            f"{_fp_cell(neg['methods']['hybrid_with_clusters'])} | n/a |"
        )
    for length in LONG_NEGATIVE_LENGTHS:
        entry = long_neg["by_length"][str(length)]
        out.append(
            f"| {length} | {entry['windows']} | {entry['median_tokens']:.0f} | "
            f"{_fp_cell(entry['methods']['hybrid'])} | "
            f"{_fp_cell(entry['methods']['hybrid_with_clusters'])} | "
            f"{_fp_cell(entry['unnormalised']['hybrid'])} |"
        )
    out.append("")
    out.append(
        " ".join(
            [
                "The last column applies the same threshold to the raw `bm25_score` of the",
                "same top hit, which is what the ranker did before it normalised for length:",
                "it shows the defect, and that this split detects it. The threshold was",
                f"calibrated on the `{NEGATIVE_SPLIT}` split only, so the normalised columns",
                "are a check of that threshold on longer queries, not a fit to them.",
            ]
        )
    )
    out.append("")
    return out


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
