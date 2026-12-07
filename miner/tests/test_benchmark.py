"""Tests for the retrieval benchmark harness, its fixtures and the generated RESULTS.md."""

import itertools
import json
import re
from pathlib import Path

import pytest
from benchmarks.eval_recall import (
    CALIBRATION_MAX_FPR,
    CLUSTER_POSITIVE_SPLIT,
    CLUSTER_SWEEP_THRESHOLDS,
    EXCLUDING_FAIR,
    EXCLUDING_FAIR_OR_PARTIAL,
    FAIR_STRENGTHS,
    LABEL_SOURCE,
    LONG_NEGATIVE_LENGTHS,
    LONG_NEGATIVE_SPLIT,
    METHODS,
    MINED_PER_CLUSTER,
    MINED_SOURCE,
    SINGLE_THRESHOLD,
    WITH_CLUSTERS,
    StaleClusterReferenceError,
    _mined_cluster_tasks,
    _resolve_cluster_refs,
    evaluate,
    render_results_markdown,
)

from invariant_miner.query import CLUSTER_CONFIDENCE_THRESHOLD, CONFIDENCE_THRESHOLD
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "benchmarks" / "fixtures.json"
RESULTS = REPO_ROOT / "benchmarks" / "RESULTS.md"


@pytest.fixture(scope="module")
def report() -> dict:
    return evaluate(data_dir=REPO_ROOT / "data", fixtures_path=FIXTURES, per_fixture=True)


@pytest.fixture(scope="module")
def fixtures() -> list[dict]:
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def _canonical_ids() -> set[str]:
    path = REPO_ROOT / "data" / "canonical" / "canonical_invariants.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    return {json.loads(line)["invariant_id"] for line in lines if line.strip()}


def test_fixture_file_has_the_splits_with_enough_coverage(fixtures) -> None:
    ids = [fx["id"] for fx in fixtures]
    assert len(ids) == len(set(ids))
    by_split: dict[str, list[dict]] = {}
    splits = {"lexical", "paraphrase", "negative", LONG_NEGATIVE_SPLIT, CLUSTER_POSITIVE_SPLIT}
    sources = {"maintainer", "auditor", "independent", "generated", LABEL_SOURCE}
    for fx in fixtures:
        assert fx["split"] in splits, fx["id"]
        assert fx["source"] in sources, fx["id"]
        assert fx["code"].strip()
        by_split.setdefault(fx["split"], []).append(fx)

    canonical = _canonical_ids()
    for fx in by_split["lexical"] + by_split["paraphrase"]:
        assert fx["expected_invariants"], fx["id"]
        assert set(fx["expected_invariants"]) <= canonical, fx["id"]
    assert all(fx["expected_invariants"] == [] for fx in by_split["negative"])

    # The 18 original fixtures are kept unchanged, plus 5 added for the security Tier 1 cards.
    assert len(by_split["lexical"]) == 23
    assert all(fx["id"].startswith("bench-") for fx in by_split["lexical"])
    assert len(by_split["paraphrase"]) >= 60
    assert len(by_split["negative"]) >= 20

    per_invariant = dict.fromkeys(canonical, 0)
    for fx in by_split["paraphrase"]:
        for inv in fx["expected_invariants"]:
            per_invariant[inv] += 1
    assert min(per_invariant.values()) >= 3, per_invariant
    assert any(len(fx["expected_invariants"]) > 1 for fx in by_split["paraphrase"])
    # Some positives and negatives were never seen while the ranker was built.
    assert sum(fx["source"] == "independent" for fx in by_split["paraphrase"]) >= 40
    assert sum(fx["source"] == "independent" for fx in by_split["negative"]) >= 20

    # The long negatives are whole files: every one must reach the longest query length,
    # and no two may be the same text.
    long_negatives = by_split[LONG_NEGATIVE_SPLIT]
    assert len(long_negatives) >= 16
    assert len({fx["code"] for fx in long_negatives}) == len(long_negatives)
    assert len({fx["language"] for fx in long_negatives}) >= 5
    for fx in long_negatives:
        assert fx["expected_invariants"] == [], fx["id"]
        assert fx["source"] == "generated", fx["id"]
        assert len(fx["code"].splitlines()) >= max(LONG_NEGATIVE_LENGTHS), fx["id"]

    # The stored cluster positives name their cluster by id and by label; the mined ones
    # are sampled at run time and must not be copied into the file.
    cluster_positives = by_split[CLUSTER_POSITIVE_SPLIT]
    assert len(cluster_positives) >= 300
    assert len({fx["code"] for fx in cluster_positives}) == len(cluster_positives)
    for fx in cluster_positives:
        assert fx["source"] == LABEL_SOURCE, fx["id"]
        assert fx["expected_invariants"] == [], fx["id"]
        assert fx["expected_clusters"], fx["id"]
        for ref in fx["expected_clusters"]:
            assert ref["id"].startswith("cluster:") and ref["label"].strip(), fx["id"]
    assert not any(fx["source"] == MINED_SOURCE for fx in fixtures)

    # Clusters that fairly describe a fixture are recorded on negatives only, each with
    # how strong the match is and the reason.
    for fx in fixtures:
        if fx["split"] != "negative":
            assert "fair_clusters" not in fx, fx["id"]
        for ref in fx.get("fair_clusters", []):
            assert ref["id"].startswith("cluster:") and ref["label"].strip(), fx["id"]
            assert ref["strength"] in FAIR_STRENGTHS, fx["id"]
            assert ref["why"].strip(), fx["id"]
    assert any(fx.get("fair_clusters") for fx in by_split["negative"])


def test_report_structure(report) -> None:
    assert set(report["splits"]) == {
        "lexical",
        "paraphrase",
        "negative",
        LONG_NEGATIVE_SPLIT,
        CLUSTER_POSITIVE_SPLIT,
    }
    assert report["num_tasks"] == sum(s["num_tasks"] for s in report["splits"].values())
    # Stored fixtures are counted apart from what is scored: the mined cluster positives
    # are sampled at run time, and each long negative is one file queried many times.
    assert report["num_fixtures"] == len(json.loads(FIXTURES.read_text(encoding="utf-8")))
    assert report["confidence_threshold"] == CONFIDENCE_THRESHOLD
    assert report["cluster_confidence_threshold"] == CLUSTER_CONFIDENCE_THRESHOLD
    for split in ("lexical", "paraphrase"):
        entry = report["splits"][split]
        assert set(entry["methods"]) == set(METHODS)
        for metrics in entry["methods"].values():
            assert 0.0 <= metrics["recall@1"] <= metrics["recall@3"] <= metrics["recall@5"] <= 1.0
            lo, hi = metrics["recall@1_ci95"]
            assert lo <= metrics["recall@1"] <= hi
    # Every fixture reports its share of query tokens found in the expected card.
    assert len(report["fixtures"]) == report["num_tasks"]
    assert all(0.0 <= fx["token_share"] <= 1.0 for fx in report["fixtures"])


def test_paraphrase_split_really_avoids_the_card_vocabulary(report) -> None:
    lexical = report["splits"]["lexical"]["token_share"]["mean"]
    paraphrase = report["splits"]["paraphrase"]["token_share"]["mean"]
    assert paraphrase <= 0.15
    assert paraphrase < lexical / 2


def test_baseline_is_fair_and_lexical_split_is_saturated_for_it_too(report) -> None:
    """The baseline sees the same card text and tokens, so on leaky fixtures it also does well."""
    lexical = report["splits"]["lexical"]["methods"]
    paraphrase = report["splits"]["paraphrase"]["methods"]
    assert lexical["keyword_baseline"]["recall@3"] >= 0.8
    assert paraphrase["keyword_baseline"]["recall@1"] < lexical["keyword_baseline"]["recall@1"]


def test_recall_regression_floors(report) -> None:
    """Regression floors, not targets.

    Each floor sits a little below the value measured when it was written (in brackets), to
    leave room for edits to the canonical cards. A drop below a floor means retrieval got
    worse; do not lower a floor to make this pass without understanding why.
    """
    lexical = report["splits"]["lexical"]["methods"]["hybrid"]
    assert lexical["recall@1"] >= 0.83  # [0.944]
    assert lexical["recall@3"] >= 0.94  # [1.000]

    paraphrase = report["splits"]["paraphrase"]["methods"]
    assert paraphrase["hybrid"]["recall@1"] >= 0.60  # [0.681]
    assert paraphrase["hybrid"]["recall@3"] >= 0.80  # [0.875]
    assert paraphrase["hybrid"]["recall@5"] >= 0.85  # [0.917]
    assert paraphrase["hybrid"]["mrr"] >= 0.70  # [0.780]

    # The fixtures nobody saw while the lexicon was written are the honest part of that.
    independent = report["splits"]["paraphrase"]["by_source"]["independent"]["methods"]["hybrid"]
    assert independent["recall@1"] >= 0.52  # [0.604]
    assert independent["recall@3"] >= 0.77  # [0.854]

    # The lexicon is what buys paraphrase recall; if this stops holding, it is dead weight.
    assert paraphrase["hybrid"]["recall@3"] >= paraphrase["bm25"]["recall@3"] + 0.2
    assert paraphrase["bm25"]["recall@3"] >= paraphrase["keyword_baseline"]["recall@3"]


def test_negative_split_false_positive_rate_stays_bounded(report) -> None:
    """At most 10% of negatives may get a confident canonical hit (measured: 0.05).

    The calibration rule targets `CALIBRATION_MAX_FPR`; the bound here is twice that.
    """
    negative = report["splits"]["negative"]
    canonical = negative["methods"]["hybrid"]
    assert canonical["num_tasks"] >= 20
    assert canonical["false_positive_rate"] <= 2 * CALIBRATION_MAX_FPR

    abstention = report["abstention"]["paraphrase_vs_negative"]["hybrid"]
    assert abstention["recall"] >= 1 - 2 * CALIBRATION_MAX_FPR
    assert 0.0 <= abstention["precision"] <= 1.0
    # The threshold must not buy its low false-positive rate by abstaining on everything.
    assert report["splits"]["paraphrase"]["methods"]["hybrid"]["answered"] >= 0.45  # [0.569]
    assert report["splits"]["lexical"]["methods"]["hybrid"]["answered"] >= 0.9  # [1.000]

    calibration = report["calibration"]
    assert calibration["threshold_in_use"] == CONFIDENCE_THRESHOLD
    assert calibration["negatives"] == canonical["num_tasks"]
    # The compiled threshold may be stricter than the rule suggests, never much looser.
    assert CONFIDENCE_THRESHOLD >= calibration["suggested_threshold"] - 0.05


def test_confidence_on_unrelated_code_does_not_rise_with_query_length(report) -> None:
    """The same unrelated text, queried 25 to 200 lines at a time, stays unconfident.

    Bound: twice the calibration target at every length, as for the short negatives, and
    the longest queries no more often confident than the shortest. The threshold is not
    fitted to this split, so this is a check that it transfers across lengths.
    """
    long_neg = report["splits"][LONG_NEGATIVE_SPLIT]
    assert set(long_neg["by_length"]) == {str(n) for n in LONG_NEGATIVE_LENGTHS}
    span = max(LONG_NEGATIVE_LENGTHS)
    assert long_neg["lines_used"] == span

    rates = {}
    for length in LONG_NEGATIVE_LENGTHS:
        entry = long_neg["by_length"][str(length)]
        # Every length covers the same lines of every file.
        assert entry["windows"] == long_neg["num_tasks"] * (span // length)
        canonical = entry["methods"]["hybrid"]
        assert canonical["num_tasks"] == entry["windows"]
        assert canonical["false_positive_rate"] <= 2 * CALIBRATION_MAX_FPR, (length, canonical)
        rates[length] = canonical["false_positive_rate"]
    shortest, longest = min(LONG_NEGATIVE_LENGTHS), max(LONG_NEGATIVE_LENGTHS)
    assert rates[longest] <= rates[shortest] + CALIBRATION_MAX_FPR, rates

    # Query size really grows across the rows, and without the ranker's normalisation the
    # same hits would be called confident more and more often: the split detects the defect.
    tokens = [long_neg["by_length"][str(n)]["median_tokens"] for n in LONG_NEGATIVE_LENGTHS]
    assert tokens == sorted(tokens) and tokens[-1] > 3 * tokens[0]
    raw = [
        long_neg["by_length"][str(n)]["unnormalised"]["hybrid"]["false_positive_rate"]
        for n in LONG_NEGATIVE_LENGTHS
    ]
    assert raw[-1] >= 0.5 and raw[-1] > raw[0] + 0.3, raw


def test_with_clusters_false_positive_rate_stays_bounded(report) -> None:
    """The CLI/MCP default also ranks Tier 2 clusters and must be as rarely wrong on negatives.

    Bounds, with the values measured when this was written in brackets:

    * short negatives: at most twice the calibration target, as for the canonical tier
      [0.050; 0.125 with one threshold for both tiers];
    * every query length of the long negatives: at most twice the target
      [0.025, 0.025, 0.025, 0.050; 0.100, 0.062, 0.075, 0.100 with one threshold];
    * all long-negative windows together: at most the target itself, which a few hundred
      queries can resolve where 20 cannot [0.027; 0.087 with one threshold].

    The Tier 2 threshold is calibrated on the short negatives only, so the long split is a
    check that it transfers. Adding the clusters can only add confident queries.
    """
    negative = report["splits"]["negative"]
    canonical = negative["methods"]["hybrid"]
    with_clusters = negative["methods"][WITH_CLUSTERS]
    assert with_clusters["num_tasks"] == canonical["num_tasks"] >= 20
    assert canonical["false_positives"] <= with_clusters["false_positives"]
    assert with_clusters["false_positive_rate"] <= 2 * CALIBRATION_MAX_FPR, with_clusters

    long_neg = report["splits"][LONG_NEGATIVE_SPLIT]
    windows = false_positives = single = 0
    for length in LONG_NEGATIVE_LENGTHS:
        entry = long_neg["by_length"][str(length)]
        at_length = entry["methods"][WITH_CLUSTERS]
        assert at_length["num_tasks"] == entry["windows"]
        assert entry["methods"]["hybrid"]["false_positives"] <= at_length["false_positives"]
        assert at_length["false_positive_rate"] <= 2 * CALIBRATION_MAX_FPR, (length, at_length)
        windows += entry["windows"]
        false_positives += at_length["false_positives"]
        single += entry[SINGLE_THRESHOLD]["false_positives"]
    assert windows == long_neg["windows"] >= 200
    assert false_positives <= CALIBRATION_MAX_FPR * windows, (false_positives, windows)

    # The stricter Tier 2 threshold is what buys this. With one threshold for both tiers
    # the same rankings break both bounds: the splits detect the defect.
    assert negative[SINGLE_THRESHOLD]["false_positive_rate"] > 2 * CALIBRATION_MAX_FPR
    assert single > CALIBRATION_MAX_FPR * windows, (single, windows)
    assert negative[SINGLE_THRESHOLD]["false_positives"] > with_clusters["false_positives"]

    calibration = report["calibration"]["clusters"]
    assert calibration["threshold_in_use"] == CLUSTER_CONFIDENCE_THRESHOLD
    assert calibration["negatives"] == canonical["num_tasks"]
    assert calibration["clusters"] == report["corpus"]["unmapped_clusters"]
    assert calibration["canonical_false_positives"] == canonical["false_positives"]
    # A cluster never has a lower bar than a canonical card, and the compiled threshold
    # may be stricter than the rule suggests, never much looser.
    assert CLUSTER_CONFIDENCE_THRESHOLD >= CONFIDENCE_THRESHOLD
    assert calibration["suggested_threshold"] is not None
    assert CLUSTER_CONFIDENCE_THRESHOLD >= calibration["suggested_threshold"] - 0.05


def test_tier2_threshold_reduces_displacement_and_its_cost_is_reported(report) -> None:
    """Calibrated tier ranking reduces Tier 2 displacement and trims cluster-only answers."""
    for split in ("lexical", "paraphrase"):
        entry = report["splits"][split]
        now, single = entry["methods"][WITH_CLUSTERS], entry[SINGLE_THRESHOLD]
        for metric in ("recall@1", "recall@3", "recall@5", "mrr"):
            assert now[metric] >= single[metric], (split, metric)
        # A stricter bar removes cluster-only answers without dropping below canonical-only,
        # and evidence-ratio ranking keeps confident canonical rank-1 answers intact.
        assert entry["methods"]["hybrid"]["answered"] <= now["answered"] <= single["answered"]
        assert now["answered_correct@1"] >= single["answered_correct@1"]
        assert now["answered_correct@1"] == entry["methods"]["hybrid"]["answered_correct@1"]
        abstention = report["abstention"][f"{split}_vs_negative"]
        assert abstention[WITH_CLUSTERS]["recall"] >= abstention[SINGLE_THRESHOLD]["recall"]
        assert abstention[WITH_CLUSTERS]["recall"] >= 1 - 2 * CALIBRATION_MAX_FPR
    # The paraphrase split recovers most of the Tier 2 displacement and keeps answered share.
    paraphrase = report["splits"]["paraphrase"]["methods"][WITH_CLUSTERS]
    single_para = report["splits"]["paraphrase"][SINGLE_THRESHOLD]
    assert paraphrase["recall@1"] > single_para["recall@1"]
    assert paraphrase["recall@1"] >= 0.56  # [0.583 vs 0.500 uncalibrated]
    assert paraphrase["answered"] >= 0.45  # [0.556]


def test_cluster_positive_split_structure(report, fixtures) -> None:
    """Both sources are reported, separately, with ranks and confidence of the expected cluster."""
    split = report["splits"][CLUSTER_POSITIVE_SPLIT]
    clusters = report["corpus"]["unmapped_clusters"]
    assert set(split["by_source"]) == {MINED_SOURCE, LABEL_SOURCE}
    assert split["num_tasks"] == sum(s["num_tasks"] for s in split["by_source"].values())
    assert split["mined_per_cluster"] == MINED_PER_CLUSTER
    # Every stored reference still points at a cluster of the committed mined data.
    assert split["references_followed_by_label"] == 0

    mined, written = split["by_source"][MINED_SOURCE], split["by_source"][LABEL_SOURCE]
    stored = [fx for fx in fixtures if fx["split"] == CLUSTER_POSITIVE_SPLIT]
    assert written["num_tasks"] == len(stored)
    assert written["clusters_covered"] >= 0.9 * clusters
    # At most `MINED_PER_CLUSTER` per cluster; a few clusters have no source text to draw.
    assert 0.9 * clusters <= mined["clusters_covered"] <= clusters
    assert 3 * mined["clusters_covered"] <= mined["num_tasks"] <= MINED_PER_CLUSTER * clusters

    for entry in (mined, written):
        assert 0.0 <= entry["recall@1"] <= entry["recall@3"] <= entry["recall@5"] <= 1.0
        lo, hi = entry["recall@1_ci95"]
        assert lo <= entry["recall@1"] <= hi
        lo, hi = entry["expected_confident_ci95"]
        assert lo <= entry["expected_confident"] <= hi
        single = entry[SINGLE_THRESHOLD]
        # The expected cluster can be confident only where something is, and a stricter
        # Tier 2 threshold can only remove confident answers.
        assert entry["expected_confident"] <= entry["answered"] <= single["answered"]
        assert entry["expected_confident"] <= single["expected_confident"] <= single["answered"]

    rows = [fx for fx in report["fixtures"] if fx["split"] == CLUSTER_POSITIVE_SPLIT]
    assert len(rows) == split["num_tasks"]
    assert len({fx["id"] for fx in rows}) == len(rows)
    for fx in rows:
        assert "code" not in fx
        assert fx["expected"] and all(cid.startswith("cluster:") for cid in fx["expected"])
        assert fx["id"].startswith(f"{MINED_SOURCE}:") == (fx["source"] == MINED_SOURCE)
        # Scores are reported to four decimals, so one that rounds up to the threshold
        # is not confident; the flag is the ranker's decision.
        if fx["expected_confident"]:
            assert fx["expected_score"] >= CLUSTER_CONFIDENCE_THRESHOLD
        elif fx["expected_score"] > CLUSTER_CONFIDENCE_THRESHOLD:
            pytest.fail(f"{fx['id']}: expected cluster above the threshold but not confident")
        assert fx["expected_score"] <= fx["tier_best"]["empirical_cluster"]
        if fx["expected_confident"]:
            assert fx["answered"][WITH_CLUSTERS]


def test_cluster_positive_regression_floors(report) -> None:
    """Regression floors for the expected cluster, not targets (measured values in brackets).

    The floors on `expected_confident` are what keeps the Tier 2 threshold honest: it must
    not buy its false-positive rate by turning correct cluster answers into leads. Neither
    source is independent of the cards' vocabulary, which the last assertions pin down so
    that RESULTS.md cannot go on saying so unnoticed.
    """
    by_source = report["splits"][CLUSTER_POSITIVE_SPLIT]["by_source"]
    mined, written = by_source[MINED_SOURCE], by_source[LABEL_SOURCE]
    assert mined["recall@1"] >= 0.28  # [0.333]
    assert mined["recall@3"] >= 0.40  # [0.462]
    assert mined["expected_confident"] >= 0.12  # [0.158]
    assert written["recall@1"] >= 0.44  # [0.509]
    assert written["recall@3"] >= 0.59  # [0.665]
    assert written["expected_confident"] >= 0.17  # [0.216]

    # The threshold has a real cost on both sources, and the report shows it.
    for entry in (mined, written):
        assert entry[SINGLE_THRESHOLD]["expected_confident"] > entry["expected_confident"]

    paraphrase = report["splits"]["paraphrase"]["token_share"]["mean"]
    assert mined["token_share_mean"] > paraphrase
    assert written["token_share_mean"] > mined["token_share_mean"]


def test_cluster_threshold_sweep_matches_the_measured_rows(report) -> None:
    sweep = report["cluster_threshold_sweep"]
    by_threshold = {row["threshold"]: row for row in sweep}
    assert set(CLUSTER_SWEEP_THRESHOLDS) <= set(by_threshold)
    assert min(by_threshold) == 0.5 and max(by_threshold) == 0.65
    assert CLUSTER_CONFIDENCE_THRESHOLD in by_threshold

    negative = report["splits"]["negative"]
    long_neg = report["splits"][LONG_NEGATIVE_SPLIT]
    by_source = report["splits"][CLUSTER_POSITIVE_SPLIT]["by_source"]
    canonical = negative["methods"]["hybrid"]["false_positives"]

    def counts(row: dict) -> list[int]:
        return [
            row["negative"]["false_positives"],
            row["negative"][EXCLUDING_FAIR],
            row["negative"][EXCLUDING_FAIR_OR_PARTIAL],
            row[LONG_NEGATIVE_SPLIT]["false_positives"],
            *row[LONG_NEGATIVE_SPLIT]["by_length"].values(),
            *(
                cell[key]
                for cell in row[CLUSTER_POSITIVE_SPLIT].values()
                for key in ("expected_confident", "answered")
            ),
        ]

    # A higher threshold never calls more queries confident, on any split.
    ordered = [counts(by_threshold[t]) for t in sorted(by_threshold)]
    for lower, higher in itertools.pairwise(ordered):
        assert all(a >= b for a, b in zip(lower, higher, strict=True)), (lower, higher)

    for row in sweep:
        neg = row["negative"]
        # Leaving fair matches out can only remove false positives, never canonical ones.
        assert canonical <= neg[EXCLUDING_FAIR_OR_PARTIAL] <= neg[EXCLUDING_FAIR]
        assert neg[EXCLUDING_FAIR] <= neg["false_positives"] <= neg["num_tasks"]
        long_row = row[LONG_NEGATIVE_SPLIT]
        assert sum(long_row["by_length"].values()) == long_row["false_positives"]
        assert set(row[CLUSTER_POSITIVE_SPLIT]) == set(by_source)

    def long_total(key: str) -> int:
        return sum(
            (entry[key] if key == SINGLE_THRESHOLD else entry["methods"][key])["false_positives"]
            for entry in long_neg["by_length"].values()
        )

    # The row at the canonical threshold is the "one threshold for both tiers" view ...
    single = by_threshold[CONFIDENCE_THRESHOLD]
    assert single["negative"]["false_positives"] == negative[SINGLE_THRESHOLD]["false_positives"]
    assert single[LONG_NEGATIVE_SPLIT]["false_positives"] == long_total(SINGLE_THRESHOLD)
    # ... and the row at the compiled Tier 2 threshold is what the ranker's flags say.
    in_use = by_threshold[CLUSTER_CONFIDENCE_THRESHOLD]
    with_clusters = negative["methods"][WITH_CLUSTERS]["false_positives"]
    assert in_use["negative"]["false_positives"] == with_clusters
    fair = negative["fair_clusters"]
    assert in_use["negative"][EXCLUDING_FAIR] == fair[EXCLUDING_FAIR]["false_positives"]
    assert (
        in_use["negative"][EXCLUDING_FAIR_OR_PARTIAL]
        == fair[EXCLUDING_FAIR_OR_PARTIAL]["false_positives"]
    )
    assert in_use[LONG_NEGATIVE_SPLIT]["false_positives"] == long_total(WITH_CLUSTERS)
    for source, entry in by_source.items():
        n = entry["num_tasks"]
        for row, view in ((in_use, entry), (single, entry[SINGLE_THRESHOLD])):
            cell = row[CLUSTER_POSITIVE_SPLIT][source]
            assert cell["num_tasks"] == n
            assert round(cell["expected_confident"] / n, 4) == view["expected_confident"]
            assert round(cell["answered"] / n, 4) == view["answered"]


def test_negatives_are_checked_against_the_clusters_without_changing_other_columns(
    report, fixtures
) -> None:
    """Fair cluster matches are an extra view; the existing false-positive columns keep counting all."""
    negative = report["splits"]["negative"]
    fair = negative["fair_clusters"]
    stored = [fx for fx in fixtures if fx["split"] == "negative"]
    with_clear = sum(
        1 for fx in stored if any(r["strength"] == "clear" for r in fx.get("fair_clusters", []))
    )
    assert fair[EXCLUDING_FAIR]["fixtures_with_fair_cluster"] == with_clear >= 1
    assert fair[EXCLUDING_FAIR_OR_PARTIAL]["fixtures_with_fair_cluster"] == sum(
        1 for fx in stored if fx.get("fair_clusters")
    )

    canonical = negative["methods"]["hybrid"]["false_positives"]
    for view, every_hit in (
        (fair, negative["methods"][WITH_CLUSTERS]["false_positives"]),
        (fair[SINGLE_THRESHOLD], negative[SINGLE_THRESHOLD]["false_positives"]),
    ):
        clear, loose = view[EXCLUDING_FAIR], view[EXCLUDING_FAIR_OR_PARTIAL]
        assert clear["num_tasks"] == loose["num_tasks"] == negative["num_tasks"]
        assert canonical <= loose["false_positives"] <= clear["false_positives"] <= every_hit
    assert fair[EXCLUDING_FAIR]["fair_cluster_confident"] <= with_clear

    # Per fixture, the report says which clusters were taken as fair.
    rows = {fx["id"]: fx for fx in report["fixtures"] if fx["split"] == "negative"}
    for fx in stored:
        listed = rows[fx["id"]]["fair_clusters"]
        assert set(listed) == set(FAIR_STRENGTHS)
        assert sorted(cid for ids in listed.values() for cid in ids) == sorted(
            r["id"] for r in fx.get("fair_clusters", [])
        )

    # The rule with fair matches left out can only ask for a lower Tier 2 threshold, never
    # one below the canonical threshold.
    calibration = report["calibration"]["clusters"]
    for key in (EXCLUDING_FAIR, EXCLUDING_FAIR_OR_PARTIAL):
        adjusted = calibration[key]["suggested_threshold"]
        assert adjusted is not None
        assert CONFIDENCE_THRESHOLD <= adjusted <= calibration["suggested_threshold"]
        allowed = CALIBRATION_MAX_FPR * calibration["negatives"]
        assert calibration[key]["in_sample_false_positives"] <= allowed


def test_mined_cluster_sample_is_deterministic_and_bounded() -> None:
    conn = rebuild_db(":memory:", data_dir=REPO_ROOT / "data")
    try:
        first, second = _mined_cluster_tasks(conn), _mined_cluster_tasks(conn)
        unmapped = {
            row[0]
            for row in conn.execute("SELECT cluster_id FROM v_agent_unmapped_clusters").fetchall()
        }
    finally:
        conn.close()
    assert first == second
    assert len({task["id"] for task in first}) == len(first)
    assert len({task["code"] for task in first}) == len(first)
    per_cluster: dict[str, int] = {}
    for task in first:
        assert task["source"] == MINED_SOURCE and task["code"].strip()
        assert task["expected_clusters"] and set(task["expected_clusters"]) <= unmapped
        for cid in task["expected_clusters"]:
            per_cluster[cid] = per_cluster.get(cid, 0) + 1
    # A snippet shared by members of two clusters counts for both, hence the slack of one.
    assert max(per_cluster.values()) <= MINED_PER_CLUSTER + 1


def test_cluster_references_follow_a_label_or_fail_with_a_clear_message(tmp_path: Path) -> None:
    labels = {"cluster:aaa": "Collection must be non-empty", "cluster:bbb": "Value is positive"}
    by_label = {label: [cid] for cid, label in labels.items()}

    def resolve(ref: dict) -> tuple[list[dict], list[str], list[str]]:
        problems: list[str] = []
        relocated: list[str] = []
        task = {"id": "fx-1", "expected_clusters": [ref]}
        refs = _resolve_cluster_refs(
            task, "expected_clusters", labels, by_label, problems, relocated
        )
        return refs, problems, relocated

    # An id that exists is used as it is, whatever label was recorded with it.
    refs, problems, relocated = resolve({"id": "cluster:aaa", "label": "an older label"})
    assert [r["id"] for r in refs] == ["cluster:aaa"] and not problems and not relocated
    # After re-mining the id is gone: the reference follows the label when it is unambiguous.
    refs, problems, relocated = resolve({"id": "cluster:old", "label": "Value is positive"})
    assert [r["id"] for r in refs] == ["cluster:bbb"] and not problems
    assert relocated == ["fx-1 expected_clusters: cluster:old -> cluster:bbb"]
    # Neither id nor label is known: reported, never silently dropped.
    refs, problems, relocated = resolve({"id": "cluster:old", "label": "No such check"})
    assert not refs and not relocated
    assert problems == ['fx-1 expected_clusters: cluster:old ("No such check")']
    refs, problems, _ = resolve({"id": "cluster:aaa"})
    assert not refs and "string `id` and `label`" in problems[0]

    # End to end: the benchmark refuses to run and says what to do.
    stale = [
        {
            "id": "clu-stale-1",
            "split": CLUSTER_POSITIVE_SPLIT,
            "source": LABEL_SOURCE,
            "code": "if len(rows) == 0 { return nil, ErrNoResults }",
            "expected_invariants": [],
            "expected_clusters": [{"id": "cluster:000000000000", "label": "A label nobody wrote"}],
        },
        {
            "id": "neg-stale-1",
            "split": "negative",
            "source": "maintainer",
            "code": "def celsius_to_fahrenheit(c): return c * 9 / 5 + 32",
            "expected_invariants": [],
            "fair_clusters": [
                {
                    "id": "cluster:111111111111",
                    "label": "Another one",
                    "strength": "clear",
                    "why": "x",
                }
            ],
        },
    ]
    path = tmp_path / "fixtures.json"
    path.write_text(json.dumps(stale), encoding="utf-8")
    with pytest.raises(StaleClusterReferenceError) as excinfo:
        evaluate(data_dir=REPO_ROOT / "data", fixtures_path=path)
    message = str(excinfo.value)
    assert message.startswith("2 Tier 2 cluster reference(s)")
    assert 'clu-stale-1 expected_clusters: cluster:000000000000 ("A label nobody wrote")' in message
    assert "neg-stale-1 fair_clusters: cluster:111111111111" in message
    assert "data/mined/ is regenerated" in message and "dump-clusters" in message


def test_long_negative_windows_are_reported_per_fixture(report) -> None:
    rows = [fx for fx in report["fixtures"] if fx["split"] == LONG_NEGATIVE_SPLIT]
    assert len(rows) == report["splits"][LONG_NEGATIVE_SPLIT]["num_tasks"]
    span = max(LONG_NEGATIVE_LENGTHS)
    for row in rows:
        assert len(row["windows"]) == sum(span // n for n in LONG_NEGATIVE_LENGTHS)
        for window in row["windows"]:
            assert set(window["answered"]) == {"hybrid", "hybrid_with_clusters"}
            assert window["answered"]["hybrid"] == (
                window["top_score"]["hybrid"] >= CONFIDENCE_THRESHOLD
            )
            # One threshold for both tiers can only call more windows confident.
            assert window[SINGLE_THRESHOLD] >= window["answered"][WITH_CLUSTERS]
            assert window[SINGLE_THRESHOLD] == (
                window["top_score"][WITH_CLUSTERS] >= CONFIDENCE_THRESHOLD
            )


def test_lsa_mode_is_described_as_what_it_is(report) -> None:
    lsa = report["lsa"]
    assert lsa["fit_on_cards"] == report["corpus"]["canonical_cards"]
    assert lsa["effective_dim"] <= lsa["fit_on_cards"] - 1
    assert lsa["effective_dim"] < lsa["padded_dim"]
    assert "128" not in METHODS["hybrid_lsa"]
    assert "full_hybrid" not in METHODS


def test_results_md_is_generated_and_states_its_limits(report) -> None:
    text = RESULTS.read_text(encoding="utf-8")
    assert "Generated by `python benchmarks/eval_recall.py --write-results`" in text
    flat = " ".join(text.split())
    assert "None of them is blind-labelled" in flat
    assert "The sets are **small**" in flat
    assert "shares vocabulary with the cards" in flat
    assert "LSA-128" not in text and "held-out tasks" not in text
    for heading in (
        "`lexical` split",
        "`paraphrase` split",
        "`negative` split",
        f"`{LONG_NEGATIVE_SPLIT}` split",
    ):
        assert heading in text
    assert "without length normalisation" in flat
    assert "There is no long positive split" in flat
    assert "CLUSTER_CONFIDENCE_THRESHOLD" in text
    assert f"{CONFIDENCE_THRESHOLD} for both tiers" in flat
    # The cluster-labelled split, what it cannot show, and the negatives' fair matches.
    assert f"`{CLUSTER_POSITIVE_SPLIT}` split" in text
    assert "no source that is independent of the cluster cards' vocabulary" in flat
    assert "fair matches not counted" in flat
    assert "The long negatives are not checked against the clusters" in flat

    # The committed file must be the renderer's output. Numbers move with the data, so the
    # comparison masks them; `eval_recall.py --check-results` does the exact comparison.
    def skeleton(markdown: str) -> str:
        return re.sub(r"\d+(?:\.\d+)?", "N", markdown)

    assert skeleton(text) == skeleton(render_results_markdown(report))


def test_check_results_flag_detects_a_stale_file(tmp_path: Path) -> None:
    from benchmarks.eval_recall import main

    stale = tmp_path / "RESULTS.md"
    stale.write_text("# hand edited\n", encoding="utf-8")
    assert main(["--results", str(stale), "--check-results"]) == 1
    assert main(["--results", str(stale), "--write-results"]) == 0
    assert main(["--results", str(stale), "--check-results"]) == 0
    assert stale.read_text(encoding="utf-8").startswith(
        "# Invariant-suggestion retrieval benchmark"
    )
