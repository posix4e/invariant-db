"""Stage 4: when should the catalog answer at all?

The shipped rule is "answer when the top score reaches `CONFIDENCE_THRESHOLD`", a value chosen
on 40 hand-written negatives. This script measures that rule on the blind fixtures and
compares it, at matched false-positive rates, with a small learned gate.

It is a pure function of `eval.json` (written by `eval_blind.py`): no ranker calls and no
cache of its own, so it cannot go stale against the fixtures.

Protocol, the same for both arms:

* Fixtures are split in two by advisory group, so one vulnerability is never on both sides.
* A cut-off is chosen on the *training* half as the lowest value that keeps the
  false-positive rate (confident answers on uncovered fixtures) at or under a target.
* Everything reported is measured on the *held-out* half with that cut-off, including the
  false-positive rate actually achieved there.

Arms:

* `score` — the ranker's top score, as the product uses it today.
* `gate`  — a class-weighted logistic regression over the ranker's own output: the score, the
  gap to the runner-up, how many terms matched and how much evidence each carried, the share
  of the query the match covers, and the query length (checking whether coverage and length
  still add signal beyond the length-normalised score).

Two precisions are reported, because they answer different questions: among covered
fixtures that were answered, how often the top card was right; and among *all* answers,
covered or not, how often it was right. The second is what a user of the tool experiences.

Run: `python benchmarks/cve_corpus/abstention.py --eval cve/eval.json --out-dir cve`
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "miner" / "src"))
sys.path.insert(0, str(HERE))

from eval_blind import METHOD_VERSION, is_hit

from invariant_miner.query import CONFIDENCE_THRESHOLD

FEATURES = ("score", "gap", "second", "n_matched", "evidence_per_term", "coverage", "log_lines")
TARGET_FP_RATES = (0.01, 0.05, 0.10)


def features(row: dict) -> list[float]:
    """Signals from the ranker's own output for one scored fixture."""
    n = row["n_matched"]
    return [
        row["top_score"],
        row["top_score"] - row["second_score"],
        row["second_score"],
        float(n),
        row["bm25"] / n if n else 0.0,
        row["coverage"],
        math.log1p(row["query_lines"]),
    ]


def split_of(group: str) -> int:
    """Deterministic 0 (train) / 1 (held out); stable across runs and iteration order."""
    return hashlib.sha256(group.encode()).digest()[0] % 2


def _sigmoid(logits: np.ndarray) -> np.ndarray:
    """Numerically stable sigmoid over clipped logits."""
    return 1.0 / (1.0 + np.exp(-np.clip(logits, -500.0, 500.0)))


def fit_gate(x: np.ndarray, y: np.ndarray, epochs: int = 2000, lr: float = 0.5, l2: float = 1e-3):
    """Class-weighted L2 logistic regression on standardised features.

    Correct answers are rare (a few per hundred), so with unweighted loss "never answer" is
    the optimum. Returns (mean, std, weights, bias), or None when one class is absent.
    """
    pos = float(y.sum())
    if pos == 0 or pos == len(y):
        return None
    mean, std = x.mean(axis=0), x.std(axis=0)
    std[std == 0] = 1.0
    z = (x - mean) / std
    sample_weight = np.where(y == 1, (len(y) - pos) / pos, 1.0)
    w, b = np.zeros(x.shape[1]), 0.0
    for _ in range(epochs):
        p = _sigmoid(z @ w + b)
        err = (p - y) * sample_weight
        w -= lr * (z.T @ err / len(y) + l2 * w)
        b -= lr * float(err.mean())
    return mean, std, w, b


def gate_scores(model, x: np.ndarray) -> np.ndarray:
    mean, std, w, b = model
    return _sigmoid(((x - mean) / std) @ w + b)


def cutoff_for_fp(negative_scores, target: float) -> float:
    """Lowest cut-off at which at most `target` of the negatives score at or above it."""
    ordered = sorted((float(s) for s in negative_scores), reverse=True)
    allowed = math.floor(target * len(ordered))
    if not ordered or allowed >= len(ordered):
        return -math.inf
    return math.nextafter(ordered[allowed], math.inf)


def operating_point(rows: list[dict], scores, cutoff: float) -> dict:
    """What answering at `cutoff` does on `rows`."""
    answered = [r for r, s in zip(rows, scores, strict=True) if s >= cutoff]
    covered = sum(1 for r in rows if r["cards"])
    uncovered = len(rows) - covered
    answered_covered = [r for r in answered if r["cards"]]
    correct = sum(is_hit(r, 1) for r in answered_covered)

    def share(a: int, b: int) -> float:
        return round(a / b, 4) if b else 0.0

    return {
        "cutoff": round(cutoff, 4) if math.isfinite(cutoff) else None,
        "answers": len(answered),
        "fp_rate": share(len(answered) - len(answered_covered), uncovered),
        "covered_answered": share(len(answered_covered), covered),
        "correct_given_answered_covered": share(correct, len(answered_covered)),
        "precision_of_an_answer": share(correct, len(answered)),
    }


def run(rows: list[dict]) -> dict:
    train = [r for r in rows if split_of(r["group"]) == 0]
    held = [r for r in rows if split_of(r["group"]) == 1]

    def matrix(part: list[dict]) -> np.ndarray:
        return np.array([features(r) for r in part], dtype=float).reshape(len(part), len(FEATURES))

    def score_of(part: list[dict]) -> np.ndarray:
        return np.array([r["top_score"] for r in part], dtype=float)

    def negatives(part: list[dict], scores) -> list[float]:
        return [s for r, s in zip(part, scores, strict=True) if not r["cards"]]

    y_train = np.array([float(is_hit(r, 1)) for r in train])
    model = fit_gate(matrix(train), y_train) if train else None
    arms = {"score": (score_of(train), score_of(held))}
    if model is not None:
        arms["gate"] = (gate_scores(model, matrix(train)), gate_scores(model, matrix(held)))

    points = []
    for target in TARGET_FP_RATES:
        point = {"target_fp_rate": target}
        for arm, (train_scores, held_scores) in arms.items():
            cutoff = cutoff_for_fp(negatives(train, train_scores), target)
            point[arm] = operating_point(held, held_scores, cutoff)
        points.append(point)

    def describe(part: list[dict]) -> dict:
        return {
            "fixtures": len(part),
            "covered": sum(1 for r in part if r["cards"]),
            "correct@1": sum(is_hit(r, 1) for r in part),
        }

    return {
        "method_version": METHOD_VERSION,
        "fixtures": len(rows),
        "train": describe(train),
        "held_out": describe(held),
        "shipped_threshold": {
            "threshold": CONFIDENCE_THRESHOLD,
            **operating_point(held, score_of(held), CONFIDENCE_THRESHOLD),
        },
        "gate_weights_standardised": (
            None
            if model is None
            else {
                **{name: round(float(w), 4) for name, w in zip(FEATURES, model[2], strict=True)},
                "bias": round(float(model[3]), 4),
            }
        ),
        "operating_points": points,
    }


def write_markdown(result: dict, path: Path) -> None:
    held = result["held_out"]
    shipped = result["shipped_threshold"]
    lines = [
        "# Abstention on the blind fixtures",
        "",
        "<!-- Generated by benchmarks/cve_corpus/abstention.py. Do not edit by hand. -->",
        "",
        (
            f"Cut-offs chosen on the training half; every number below is from the held-out half "
            f"({held['fixtures']:,} fixtures, {held['covered']:,} covered, "
            f"{held['correct@1']:,} with the right card on top)."
        ),
        "",
        (
            "| Rule | false-positive rate | covered answered | right, of covered answered "
            "| right, of all answers |"
        ),
        "| --- | ---: | ---: | ---: | ---: |",
        (
            f"| shipped: score ≥ {shipped['threshold']} | {shipped['fp_rate']:.3f} | "
            f"{shipped['covered_answered']:.3f} | {shipped['correct_given_answered_covered']:.3f} | "
            f"{shipped['precision_of_an_answer']:.3f} |"
        ),
    ]
    for point in result["operating_points"]:
        for arm in ("score", "gate"):
            if arm not in point:
                continue
            e = point[arm]
            lines.append(
                f"| {arm}, target fp ≤ {point['target_fp_rate']:.0%} | {e['fp_rate']:.3f} | "
                f"{e['covered_answered']:.3f} | {e['correct_given_answered_covered']:.3f} | "
                f"{e['precision_of_an_answer']:.3f} |"
            )
    if result["gate_weights_standardised"] is None:
        lines += [
            "",
            "No gate was fitted: the training half does not contain both right and wrong answers.",
        ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--eval", default="cve/eval.json", help="rows written by eval_blind.py")
    parser.add_argument("--out-dir", default="cve")
    args = parser.parse_args(argv)
    source = Path(args.eval)
    if not source.is_file():
        raise SystemExit(f"{source} not found: run eval_blind.py first")
    result = run(json.loads(source.read_text(encoding="utf-8"))["rows"])
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "abstention.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    write_markdown(result, out / "abstention.md")
    print((out / "abstention.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
