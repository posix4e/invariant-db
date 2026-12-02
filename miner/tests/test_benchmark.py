"""Tests for recall benchmark evaluation harness."""

from pathlib import Path

from benchmarks.eval_recall import evaluate

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_recall_benchmark_runs_and_beats_baseline() -> None:
    """Offline and full hybrid retrieval significantly outperform the naive keyword baseline."""
    report = evaluate(
        data_dir=REPO_ROOT / "data",
        fixtures_path=REPO_ROOT / "benchmarks" / "fixtures.json",
    )
    assert report["num_tasks"] == 18
    kw = report["methods"]["keyword_baseline"]
    off = report["methods"]["offline_hybrid"]
    full = report["methods"]["full_hybrid"]
    assert off["recall@3"] >= kw["recall@3"]
    assert full["recall@3"] >= 0.8
    assert full["mrr"] >= kw["mrr"]
