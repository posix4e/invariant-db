# Results: which run, which method

The files here are summaries from the run of 2026-12-03 over the full archive.

| File | Produced by | Method | Current? |
| --- | --- | --- | --- |
| `coverage.json` | `collect_advisories.py` | — | Counts are current. Its `by_card` and `cwe_to_card` use the first label map, which mapped 15 CWEs; the map now keeps 6. |

Stale Method 1 evaluation files (`eval_summary.json`, `eval.md`, `abstention.json`) were
removed when relocating this suite into `benchmarks/cve_corpus/`.

Method 2 (the scripts as they are now) writes `"method_version": 2` into its JSON output. It
scores each fix commit once, filters to authored source before choosing hunks, uses the
narrower 6-CWE label map, reports baselines and a breakdown by query length, and chooses
abstention cut-offs on a training half. `../REPORT.md` section 3 explains why.

Ranker query-length normalisation has since landed in `miner/src/invariant_miner/query/`
(PR #37: `query/bm25.py` scales BM25 evidence by `sqrt(QUERY_SIZE_REFERENCE / size)` above
`QUERY_SIZE_REFERENCE = 8.0`, applied in `query/ranker.py`). Regenerating Method 2 outputs from the local archive will
reflect the length-normalised ranker:

```bash
python benchmarks/cve_corpus/eval_blind.py --db cve/patches.sqlite --out-dir cve
python benchmarks/cve_corpus/abstention.py --eval cve/eval.json --out-dir cve
cp cve/eval_summary.json cve/eval.md cve/abstention.json cve/abstention.md benchmarks/cve_corpus/results/
```

An archive built before the rename, with `.duckdb` file names, is found automatically.
