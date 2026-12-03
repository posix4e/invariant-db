"""Tests for the retrieval benchmark harness, its fixtures and the generated RESULTS.md."""

import json
import re
from pathlib import Path

import pytest
from benchmarks.eval_recall import (
    CALIBRATION_MAX_FPR,
    LONG_NEGATIVE_LENGTHS,
    LONG_NEGATIVE_SPLIT,
    METHODS,
    SINGLE_THRESHOLD,
    WITH_CLUSTERS,
    evaluate,
    render_results_markdown,
)

from invariant_miner.query import CLUSTER_CONFIDENCE_THRESHOLD, CONFIDENCE_THRESHOLD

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
    for fx in fixtures:
        assert fx["split"] in {"lexical", "paraphrase", "negative", LONG_NEGATIVE_SPLIT}, fx["id"]
        assert fx["source"] in {"maintainer", "auditor", "independent", "generated"}, fx["id"]
        assert fx["code"].strip()
        by_split.setdefault(fx["split"], []).append(fx)

    canonical = _canonical_ids()
    for fx in by_split["lexical"] + by_split["paraphrase"]:
        assert fx["expected_invariants"], fx["id"]
        assert set(fx["expected_invariants"]) <= canonical, fx["id"]
    assert all(fx["expected_invariants"] == [] for fx in by_split["negative"])

    # The original fixtures are kept, unchanged in number, as the lexical split.
    assert len(by_split["lexical"]) == 18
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


def test_report_structure(report) -> None:
    assert set(report["splits"]) == {"lexical", "paraphrase", "negative", LONG_NEGATIVE_SPLIT}
    assert report["num_tasks"] == sum(s["num_tasks"] for s in report["splits"].values())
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


def test_tier2_threshold_changes_confidence_only_and_its_cost_is_reported(report) -> None:
    """Ranks are untouched; the price is paid in positives answered through a cluster alone."""
    for split in ("lexical", "paraphrase"):
        entry = report["splits"][split]
        now, single = entry["methods"][WITH_CLUSTERS], entry[SINGLE_THRESHOLD]
        for metric in ("recall@1", "recall@3", "recall@5", "mrr"):
            assert now[metric] == single[metric], (split, metric)
        # A stricter bar can only remove answers, and never below what the canonical tier
        # answers on its own; it cannot remove a correct rank-1 answer, which is canonical.
        assert entry["methods"]["hybrid"]["answered"] <= now["answered"] <= single["answered"]
        assert now["answered_correct@1"] == single["answered_correct@1"]
        abstention = report["abstention"][f"{split}_vs_negative"]
        assert abstention[WITH_CLUSTERS]["recall"] >= abstention[SINGLE_THRESHOLD]["recall"]
        assert abstention[WITH_CLUSTERS]["recall"] >= 1 - 2 * CALIBRATION_MAX_FPR
    # The paraphrase split keeps a usable share of confident answers with clusters included.
    paraphrase = report["splits"]["paraphrase"]["methods"][WITH_CLUSTERS]
    assert paraphrase["answered"] >= 0.45  # [0.556]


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
    assert "No fixture is labelled with a Tier 2 cluster" in flat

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
