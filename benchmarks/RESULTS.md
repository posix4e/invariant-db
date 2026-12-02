# Agent Invariant-Suggestion Recall Benchmark

Measured over **18 held-out tasks** (`benchmarks/fixtures.json`) spanning all 6 v1 domains (`ledger`, `auth`, `workflow`, `allocation`, `consensus`, `storage`) and the empirically discovered M2 categories (`replay_security`, `rate_limiting`, `pricing_slippage` / `feature_safety`), strictly disjoint from `data/mined/`.

## Results

| Method | Recall@1 | Recall@3 | Recall@5 | MRR | Exception Hit@3 | Helper Hit@3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Naive Keyword Baseline | 0.2222 | 0.3889 | 0.5000 | 0.3204 | — | — |
| `invariant-db` Offline Hybrid (Autogram + BM25) | 1.0000 | 1.0000 | 1.0000 | 1.0000 | — | — |
| `invariant-db` Full Hybrid (Autogram + BM25 + LSA-128) | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |

## Reproduce

```bash
PYTHONPATH=. python benchmarks/eval_recall.py
```
