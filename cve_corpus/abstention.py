"""Stage 4: recalibrate abstention on a genuinely blind negative set.

The catalogue's `CONFIDENCE_THRESHOLD = 0.5` was chosen on 40 hand-written negatives. On the
CVE corpus it answers confidently on 53% of code where no card applies. A threshold cannot fix
that: the score is a monotone squash of BM25, so raising it trades recall for precision along
one curve rather than separating the two classes.

This script measures, on the same 34,166 fixtures:

* the precision/recall of abstention at a sweep of thresholds (canonical tier);
* a cheap **feature** model, fitted on one half of the advisories and scored on the held-out
  half, that asks a different question: "is the top hit supported by more than one independent
  signal?" Features come from the ranker's own output, so nothing new is trained on CVE text.

Feature intuition: a real match shares identifier tokens that are *specific* (rare across the
catalogue), appears in several query tokens rather than one, and is corroborated by a second
distinct card. A spurious match usually rests on one common token (`request`, `validate`,
`user`) that is in every card.

Split by advisory, not by fixture, so the same CVE cannot appear on both sides.
"""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "miner" / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_blind import build_fixtures  # noqa: E402

from invariant_miner.query import CONFIDENCE_THRESHOLD, suggest_invariants  # noqa: E402
from invariant_miner.snapshots import rebuild_db  # noqa: E402


def _hash_split(key: str) -> int:
    """Deterministic 0/1 split; stable across runs and independent of iteration order."""
    return int.from_bytes(__import__("hashlib").sha256(key.encode()).digest()[:4], "big") % 2


def features(hits: list[dict], query_text: str) -> dict[str, float]:
    """Signal-support features from the ranker's own output."""
    if not hits:
        return {"top": 0.0, "gap": 0.0, "n_matched": 0.0, "specificity": 0.0, "second": 0.0}
    top, second = hits[0], (hits[1] if len(hits) > 1 else None)
    matched = top.get("matched_terms") or []
    # Specificity: mean IDF of the matched terms over the cards. A term in every card
    # (`user`, `check`) scores ~0; a term in one card (`slippage`) scores high. An earlier
    # version used 1/(1+df), which is ~0.5 for both present and absent terms and made this
    # feature constant -- the learner then had nothing to separate the classes with.
    n_cards = max(_N_CARDS, 1)
    spec = [math.log((1 + n_cards) / (1 + _DOC_FREQ.get(t, 0))) for t in matched]
    return {
        "top": float(top["score"]),
        "gap": float(top["score"] - (second["score"] if second else 0.0)),
        "n_matched": float(len(matched)),
        "specificity": float(sum(spec) / len(spec)) if spec else 0.0,
        "second": float(second["score"]) if second else 0.0,
    }


_DOC_FREQ: dict[str, int] = {}
_N_CARDS: int = 0


def _build_doc_freq(conn) -> None:
    """How many canonical cards each matched term could have come from."""
    global _N_CARDS
    rows = conn.execute(
        "SELECT name, summary, when_to_use, inductive_helpers FROM canonical_invariants"
    ).fetchall()
    _N_CARDS = len(rows)
    for _, summary, when_to_use, helpers in rows:
        text = " ".join([summary or "", *(when_to_use or []), *(helpers or [])]).lower()
        for tok in set(text.replace(",", " ").split()):
            _DOC_FREQ[tok] = _DOC_FREQ.get(tok, 0) + 1


def _fit_logistic(
    rows: list[tuple[list[float], int]],
    epochs: int = 3000,
    lr: float = 0.5,
    pos_weight: float = 1.0,
):
    """Tiny L2 logistic regression; no sklearn dependency."""
    w = [0.0] * (len(rows[0][0]) + 1)  # last is bias
    for _ in range(epochs):
        grad = [0.0] * len(w)
        for x, y in rows:
            z = w[-1] + sum(wi * xi for wi, xi in zip(w[:-1], x))
            p = 1.0 / (1.0 + math.exp(-z))
            err = (p - y) * (pos_weight if y else 1.0)
            for i, xi in enumerate(x):
                grad[i] += err * xi
            grad[-1] += err
        n = len(rows)
        for i in range(len(w) - 1):
            w[i] -= lr * (grad[i] / n + 1e-3 * w[i])
        w[-1] -= lr * grad[-1] / n
    return w


def _predict(w, x) -> float:
    z = w[-1] + sum(wi * xi for wi, xi in zip(w[:-1], x))
    return 1.0 / (1.0 + math.exp(-z))


def run(db_path: Path, out_dir: Path, limit: int = 0) -> dict:
    fixtures = build_fixtures(db_path, limit=limit)
    conn = rebuild_db(":memory:", data_dir=REPO_ROOT / "data")
    _build_doc_freq(conn)

    # Feature extraction dominates runtime and must not be repeated for each hyper-parameter.
    cache = out_dir / "abstention_features.json"
    if cache.is_file():
        records = json.loads(cache.read_text())
    else:
        records = []
        for f in fixtures:
            if not f["pre"]:
                continue
            text = "\n".join(t for _, t in f["pre"])
            hits = suggest_invariants(
                conn, text, include_unmapped_clusters=False, limit=5
            )["results"]
            correct = bool(f["card"]) and bool(hits) and hits[0]["id"] == f["card"]
            records.append(
                {
                    "advisory": f["ghsa_id"],
                    "covered": bool(f["card"]),
                    "expected": f["card"],
                    "top": hits[0]["id"] if hits else None,
                    "correct@1": correct,
                    "feats": features(hits, text),
                    "split": _hash_split(f["ghsa_id"]),
                }
            )
        out_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(records))

    names = ["top", "gap", "n_matched", "specificity", "second"]
    train = [
        ([r["feats"][k] for k in names], 1 if r["correct@1"] else 0)
        for r in records
        if r["split"] == 0
    ]
    pos = sum(y for _, y in train)
    print(
        f"features: {len(records):,} fixtures; train {len(train):,} with {pos} correct "
        f"({pos / max(len(train), 1):.1%})"
    )
    # One positive per ~70 negatives needs class weights: with plain logistic loss the
    # all-negative solution is optimal, which is why the first fit answered nothing.
    w = _fit_logistic(train, pos_weight=(len(train) - pos) / max(pos, 1))

    # Threshold sweep on the ranker score alone (what the product does today).
    sweep = []
    for t in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
        ans_cov = [r for r in records if r["covered"] and r["feats"]["top"] >= t]
        ans_unc = [r for r in records if not r["covered"] and r["feats"]["top"] >= t]
        sweep.append(
            {
                "threshold": t,
                "covered_answered": round(len(ans_cov) / max(sum(r["covered"] for r in records), 1), 4),
                "covered_correct@1": round(sum(r["correct@1"] for r in ans_cov) / max(len(ans_cov), 1), 4),
                "uncovered_fp_rate": round(len(ans_unc) / max(sum(not r["covered"] for r in records), 1), 4),
            }
        )

    # Learned gate, evaluated only on the held-out half.
    holdout = [r for r in records if r["split"] == 1]
    learned = []
    for t in (0.3, 0.5, 0.7):
        for r in holdout:
            r["gate"] = _predict(w, [r["feats"][k] for k in names])
        ans_cov = [r for r in holdout if r["covered"] and r["gate"] >= t]
        ans_unc = [r for r in holdout if not r["covered"] and r["gate"] >= t]
        learned.append(
            {
                "gate": t,
                "covered_answered": round(len(ans_cov) / max(sum(r["covered"] for r in holdout), 1), 4),
                "covered_correct@1": round(sum(r["correct@1"] for r in ans_cov) / max(len(ans_cov), 1), 4),
                "uncovered_fp_rate": round(len(ans_unc) / max(sum(not r["covered"] for r in holdout), 1), 4),
            }
        )

    result = {
        "fixtures": len(records),
        "current_threshold": CONFIDENCE_THRESHOLD,
        "weights": dict(zip([*names, "bias"], [round(x, 4) for x in w])),
        "score_threshold_sweep": sweep,
        "learned_gate_holdout": learned,
    }
    (out_dir / "abstention.json").write_text(json.dumps(result, indent=2))
    return result


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="cve/patches.duckdb")
    parser.add_argument("--out-dir", default="cve")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    r = run(Path(args.db), out)
    print("score threshold sweep (all fixtures):")
    for row in r["score_threshold_sweep"]:
        print(
            f"  t={row['threshold']:.1f}  answered={row['covered_answered']:.3f}  "
            f"correct@1|answered={row['covered_correct@1']:.3f}  fp_rate={row['uncovered_fp_rate']:.3f}"
        )
    print("learned gate (held-out half):")
    for row in r["learned_gate_holdout"]:
        print(
            f"  gate={row['gate']:.1f}  answered={row['covered_answered']:.3f}  "
            f"correct@1|answered={row['covered_correct@1']:.3f}  fp_rate={row['uncovered_fp_rate']:.3f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
