# Results: which run, which method

The files here are summaries of the run of 2026-12-03 over the full archive.

| File | Produced by | Method | Current? |
| --- | --- | --- | --- |
| `coverage.json` | `collect_advisories.py` | — | Counts are current. Its `by_card` and `cwe_to_card` use the first label map, which mapped 15 CWEs; the map now keeps 6. |
| `eval_summary.json`, `eval.md` | `eval_blind.py` | 1 | **No.** One row per (commit, advisory, CWE), first label map, hunks chosen before filtering. |
| `abstention.json` | `abstention.py` | 1 | **No.** Fixed cut-offs; the score sweep is over all rows, the gate over the held-out half. |

Method 2 (the scripts as they are now) writes `"method_version": 2` into its JSON output. It
scores each fix commit once, filters to authored source before choosing hunks, uses the
narrower label map, reports baselines and a breakdown by query length, and chooses abstention
cut-offs on a training half. `../REPORT.md` section 3 explains why.

To regenerate from the local archive:

```bash
python cve_corpus/eval_blind.py --db cve/patches.sqlite --out-dir cve
python cve_corpus/abstention.py --eval cve/eval.json --out-dir cve
cp cve/eval_summary.json cve/eval.md cve/abstention.json cve/abstention.md cve_corpus/results/
```

An archive built before the rename, with `.duckdb` file names, is found automatically.
