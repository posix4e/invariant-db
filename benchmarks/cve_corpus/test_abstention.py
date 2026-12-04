"""Tests for the abstention analysis: cut-off selection, operating points, the learned gate."""

from __future__ import annotations

import math

import numpy as np
from abstention import cutoff_for_fp, fit_gate, gate_scores, operating_point, run

CARD = "auth.no_privilege_escalation"


def _row(i: int, *, covered: bool, correct: bool, score: float, coverage: float = 0.1) -> dict:
    return {
        "group": f"GHSA-{i}",
        "cards": [CARD] if covered else [],
        "ranks": {CARD: 1 if correct else None} if covered else {},
        "top_score": score,
        "second_score": score / 2,
        "bm25": 4.0 * score,
        "n_matched": 3,
        "coverage": coverage,
        "query_lines": 20,
    }


def test_cutoff_keeps_the_false_positive_rate_at_or_under_the_target() -> None:
    negatives = [0.9, 0.8, 0.8, 0.1]
    for target in (0.0, 0.25, 0.5, 0.75):
        cutoff = cutoff_for_fp(negatives, target)
        assert sum(s >= cutoff for s in negatives) / len(negatives) <= target
    # Ties are not split: allowing two answers must not let in three.
    assert sum(s >= cutoff_for_fp(negatives, 0.5) for s in negatives) == 1
    assert cutoff_for_fp(negatives, 1.0) == -math.inf
    assert cutoff_for_fp([], 0.05) == -math.inf


def test_operating_point_separates_the_two_precisions() -> None:
    rows = [
        _row(0, covered=True, correct=True, score=0.9),
        _row(1, covered=True, correct=False, score=0.8),
        _row(2, covered=True, correct=False, score=0.2),
        _row(3, covered=False, correct=False, score=0.7),
        _row(4, covered=False, correct=False, score=0.6),
        _row(5, covered=False, correct=False, score=0.1),
    ]
    point = operating_point(rows, [r["top_score"] for r in rows], 0.5)
    assert point == {
        "cutoff": 0.5,
        "answers": 4,
        "fp_rate": 0.6667,
        "covered_answered": 0.6667,
        "correct_given_answered_covered": 0.5,
        "precision_of_an_answer": 0.25,
    }


def test_gate_is_not_fitted_without_both_classes() -> None:
    x = np.zeros((4, 2))
    assert fit_gate(x, np.zeros(4)) is None
    assert fit_gate(x, np.ones(4)) is None


def test_run_reports_held_out_points_for_both_arms() -> None:
    """A signal the score ignores (coverage) lets the gate answer where the score cannot."""
    rows = []
    for i in range(600):
        covered = i % 4 == 0
        correct = covered and i % 8 == 0
        score = 0.3 + 0.4 * ((i * 37) % 100) / 100  # unrelated to correctness
        rows.append(
            _row(i, covered=covered, correct=correct, score=score, coverage=0.8 if correct else 0.1)
        )
    result = run(rows)
    assert result["train"]["fixtures"] + result["held_out"]["fixtures"] == 600
    assert 200 < result["held_out"]["fixtures"] < 400
    assert result["gate_weights_standardised"]["coverage"] > 0

    point = next(p for p in result["operating_points"] if p["target_fp_rate"] == 0.05)
    assert point["score"]["fp_rate"] <= 0.10  # chosen on train, so only close to the target
    assert point["gate"]["fp_rate"] <= 0.10

    def right_answers(arm: str) -> int:
        return round(point[arm]["answers"] * point[arm]["precision_of_an_answer"])

    # The cut-off is the lowest one inside the false-positive budget, so each arm also lets
    # in its allowed share of wrong answers. The gate finds every right one; the score few.
    assert right_answers("gate") == result["held_out"]["correct@1"]
    assert right_answers("score") < result["held_out"]["correct@1"] / 2
    assert result["shipped_threshold"]["threshold"] == 0.5


def test_gate_clips_extreme_logits_without_overflow() -> None:
    """Extreme feature values must not trigger np.exp overflow warnings or NaN scores."""
    x_train = np.array([[0.0, 0.0], [1e6, -1e6], [0.0, 1.0], [1e6, 1.0]])
    y_train = np.array([0.0, 1.0, 0.0, 1.0])
    with np.errstate(over="raise", invalid="raise"):
        model = fit_gate(x_train, y_train, epochs=200, lr=5.0)
        assert model is not None
        scores = gate_scores(model, np.array([[1e12, 0.0], [-1e12, 0.0]]))
    assert np.all(np.isfinite(scores))
    assert np.all((scores >= 0.0) & (scores <= 1.0))
