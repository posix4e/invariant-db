# invariant-db: the CVE corpus and a blind evaluation

Date: 2026-12-03. Scope: collect every GitHub-reviewed security advisory that links a fix
commit, archive those commits' diffs, and use the pre-fix code as retrieval queries that
nobody wrote against the catalog. This replaces the self-authored benchmark as the external
check the audit (issue #21) asked for.

**Status of the numbers.** Stages 1 and 2 are as first run on 2026-12-03
(`results/coverage.json` holds the stage 1 counts). The stage 3 and 4 figures from the first
version of the method were removed from `results/` because a review found that method counted
the same code more than once, used labels that did not match the cards, and drew a conclusion
the data does not support (section 3). Method 2 is fixed in this directory, ranker query-length
normalisation has since landed in `miner/src/invariant_miner/query/` (PR #37;
`QUERY_SIZE_REFERENCE` and `_length_scale` now live in `query/bm25.py` and are applied in
`query/ranker.py`), and Stage 5 fix-diff guard mining is implemented in
`benchmarks/cve_corpus/mine_fix_guards.py`. Full-corpus stage 3, 4, and 5 results have **not**
been regenerated yet because no local full archive (`cve/advisories.sqlite` /
`cve/patches.sqlite` or `.duckdb` twin) is present on disk and rebuilding all 26,864 commits
takes ~7 hourly GitHub REST rate-limit windows (section 5).

## 1. Where the catalog stood

* A DuckDB catalog of 20 hand-written invariant cards, each with a Lean 4 theorem over a small
  worked example, and 15,586 predicates mined from 53 hand-picked repositories.
* After the audit remediation (PR #35) the numbers are honest but small: 3 of 20 cards have
  any linked cluster, and 6 of 232 clusters are linked to a card (167 are open, 59 noise).

## 2. The corpus

| Stage | Script | Output (local, git-ignored `cve/`) | State |
| --- | --- | --- | --- |
| 1. Collect every GitHub-reviewed advisory | `collect_advisories.py` | `advisories.jsonl`, `advisories.sqlite`, `coverage.json` | done |
| 2. Archive the diff of every fix commit | `archive_patches.py` | `patches.sqlite` | done |
| 3. Blind retrieval evaluation on pre-fix code | `eval_blind.py` | `eval.json`, `eval_summary.json`, `eval.md` | method 2 ready; regenerate |
| 4. Abstention at matched false-positive rates | `abstention.py` | `abstention.json`, `abstention.md` | method 2 ready; regenerate |
| 5. Mine guards from the fixes and grow the catalog | `mine_fix_guards.py` | `fix_guards.sqlite` (opt. `mined_predicates.parquet`) | miner ready; run against archive |

What the corpus is not: GitHub reviews advisories for package ecosystems (npm, pip, Composer,
Maven, Go, Rust, RubyGems, NuGet and a few smaller ones). C and C++ projects and CVEs GitHub
has not reviewed are absent, so this is a large sample of fixes, not all of them.

### Stage 1 result

| Bucket | Advisories | Share |
| --- | ---: | ---: |
| Fix-linked (`/commit/<sha>`) | 21,091 | 55.2% |
| No code link (needs CVE→repo mapper) | 15,094 | 39.5% |
| PR link only (needs PR→merge mapper) | 1,988 | 5.2% |
| Advisory says the fix is too small | 57 | 0.1% |
| **Total** | **38,230** | 33,440 distinct CVEs |

26,864 unique commits in 5,979 repositories. The classes with the most fix-linked advisories
have no card: XSS (2,740), path traversal (1,313), resource exhaustion (983), information
exposure (929), input validation (927).

Under the label map now in `collect_advisories.py`, 2,436 of 25,878 advisory–CWE pairs (9.4%)
name a card: incorrect or missing authorisation (1,390), unbounded allocation (617),
authorisation bypass through a user-controlled key (308), session expiry (121).

### Stage 2 result

As reported by the first run: 26,719 of 26,864 commits archived with a diff (99.5%), 358 MB;
8.4% have nothing to query (1,126 touch no source file, 1,116 change two lines or fewer).
About 34% of the commits sit under a non-permissive or unrecognised licence.

The archive stores the diff for every commit whatever the licence, and a diff is verbatim
source. It is a local working copy: `cve/` is git-ignored and must not be published, and
nothing from a non-permissive repository may enter the catalog except as an
identifier-abstracted shape (ADR-7). The archive does not hold whole files.

## 3. The evaluation

### First run (method 1, historical — files dropped from `results/`)

34,166 rows, one per (commit, advisory, CWE): 6,660 labelled with a card, 27,506 not.

| Metric | Value |
| --- | ---: |
| Recall@1 on labelled rows | 0.129 |
| Recall@3 | 0.291 |
| Labelled rows answered at the shipped threshold 0.5 | 0.637 |
| Confident answers on unlabelled rows | 0.534 |

For comparison, the self-authored benchmark reported 0.68 on 72 paraphrase fixtures.

### What was wrong with it

1. **The same code was counted more than once.** A commit with two advisories, or an advisory
   with two CWEs, produced several rows with an identical query, sometimes one labelled and
   one not. There are 26,719 commits behind the 34,166 rows.
2. **Half the labels did not match their card.** Unsafe deserialisation was mapped to the
   codec round-trip card, open redirect to tenant isolation, integer overflow to non-negative
   balances, missing authentication to capability revocation, resource exhaustion to capacity
   bookings. A "hit" on those is shared vocabulary. On the four classes that keep a label the
   first run's own rows give 446 of 3,199 at rank 1 (0.139) and 1,062 in the top 3 (0.332).
3. **No baseline.** Always answering the single most common labelled card scores 0.265 on the
   first run's labels, twice the ranker's 0.129. A random card scores 0.05.
4. **Queries were built from the wrong hunks.** The first four hunks were taken before
   filtering, so a commit whose diff starts with a changelog lost its code; tests, vendored
   and minified files were queried as if they were the project's source.
5. **The abstention table could not be reproduced.** The script evaluated fixed cut-offs and
   compared a sweep over all rows with a gate on the held-out half; the "false positives ≤ 1%
   / ≤ 5%" rows were not in its output.
6. **The conclusion did not follow.** The report said the 53% false-positive rate was a limit
   of retrieval quality, not calibration. It is mostly query length (next section).

### The false-positive rate tracked query length (fixed in PR #37)

Before PR #37, the ranker's score was the BM25 evidence summed over every query term that
matched a card, squashed to 0–1 (`score = e / (e + 4)`), with no normalisation for the size
of the query. More text meant more matches and a higher score, while the 0.5 threshold had
been chosen on short hand-written snippets.

A check on 246 fix commits of 56 widely used packages (taken from OSV, not from this
archive), run through method 2 against the unnormalised ranker, gave 227 fixtures and a
0.485 false-positive rate, close to the first run's 0.534. Split by query length, with
random windows of unrelated code from the Python standard library (text and maths utilities)
alongside:

| Lines in query | Uncovered fix code answered confidently | Stdlib windows answered confidently |
| --- | ---: | ---: |
| under 10 (stdlib: 6) | 0.18 | 0.03 |
| 10–19 (12) | 0.30 | 0.15 |
| 20–39 (25) | 0.61 | 0.35 |
| 40–79 (50) | 0.81 | 0.53 |
| 80 or more (100) | 1.00 | 0.80 |

So the unnormalised ranker answered almost any query of 50 lines or more, whatever it
contained. PR #37 fixed that calibration defect in `miner/src/invariant_miner/query/`
(`query/bm25.py` and `query/ranker.py`) by
scaling BM25 evidence by `sqrt(QUERY_SIZE_REFERENCE / size)` for queries larger than
`QUERY_SIZE_REFERENCE = 8.0` and adding the `negative_long` split to `benchmarks/fixtures.json`
(where false positives stay at 1.9%–5.0% across 25–200 line windows; see
`benchmarks/RESULTS.md`). Regenerating `eval_blind.py` on the full CVE archive will now
measure retrieval quality without the length confound.

### Method 2 (what the scripts do now)

* One fixture per fix commit; labels are the union over its advisories and CWEs; commits with
  identical pre-fix text (back-ports) are merged. A fixture is *covered* when any CWE maps to
  a card, and any mapped card counts as a hit.
* Queries come from authored, non-test source files, filtered before the four-hunk cap, using
  the miner's own vendored, generated and test-path rules (`paths.py`).
* The label map keeps only CWEs whose weakness is a violation of the card's invariant.
* Recall is printed next to a random baseline and a most-common-card baseline, and every
  headline number is broken down by query length.
* Abstention: cut-offs for a target false-positive rate are chosen on a training half (split
  by advisory group) and both arms are measured on the held-out half. The gate also sees
  query length and coverage. Two precisions are reported: among covered fixtures answered,
  and among all answers, which is what a user of the tool experiences.

What the labels still cannot say: a CWE names the class of a bug, not the invariant the code
needed, and "uncovered" means "no mapped CWE", not "no card could apply". Recall is a floor on
usefulness and the false-positive rate a ceiling on harm.

## 4. Bugs found while building this

Each produced a successful-looking run with wrong numbers.

1. `gh api` drops query parameters, so `?page=N` returned page 1 three hundred times (the
   collector now uses `urllib` and cursor pagination).
2. The `Link` header is capitalised; a plain dict returned "no next page" and the crawl
   reported success after 100 rows. *Pinned by a test.*
3. `references` is a list of URL strings, not objects. Reading `.get("url")` classified 91% of
   advisories as linkless; a run below 10% fix-linked is now refused. *Pinned by tests.*
4. `json.dump(sort_keys=True)` re-sorted the CWE table alphabetically. *The numeric order is
   pinned by a test.*
5. GitHub's `files[].patch` has no `---`/`+++` headers, so a parser keyed on them returned
   empty filenames. The parser also treated a removed line starting with `--` as a header.
   *Pinned by tests.*
6. The gate's term-rarity feature was first a constant (`1/(1+df)`), then an IDF looked up in
   a table of whitespace tokens, which are not the stemmed terms and concept matches the
   ranker reports. It is replaced by the evidence per matched term, which the ranker reports
   itself.
7. With one right answer per seventy wrong ones, unweighted logistic loss makes "never
   answer" optimal at a fixed cut-off. The gate is class-weighted, and cut-offs are now
   chosen for a target false-positive rate instead of being fixed.
8. A secondary rate limit (HTTP 403 with quota remaining) was stored as a permanent `error`
   and never fetched again. Rate limits are now waited out, real refusals are stored as
   `forbidden`, and `error` rows are retried on the next run. *Pinned by tests.*

## 5. Stage 5 implementation, archive status, and next steps

### Local archive status and GitHub API rate-limit math (checked 2026-12-06 UTC)

No full local archive (`advisories.sqlite`, `patches.sqlite`, `advisories.jsonl`, or legacy
`.duckdb` twins) is present on disk, so full-corpus Method-2 stage 3/4 metrics have **not**
been regenerated in `results/` (`results/coverage.json` remains unchanged from 2026-12-03).

Authenticated GitHub REST `core` quota at check time: **4,109 / 5,000** remaining before the
bounded smoke test below (**3,661 / 5,000** remaining across the shared token afterward; window
reset at Unix timestamp `1796524475`). Rebuilding and mining the full 2026-12-03 corpus at
5,000 requests/hour requires:

* **Stage 1 (`collect_advisories.py`)**: ~383 cursor-paginated pages (`ceil(38,230 / 100)`,
  plus any newer reviewed advisories) → **~383+** REST calls (~5 min).
* **Stage 2 (`archive_patches.py`)**: 1 commit call per unique commit (`26,864`) + 1 repo
  licence call per unique repository (`5,979`) = **32,843** REST calls (plus rare raw-diff
  fallbacks). Stages 1 + 2 combined need **~33,226** REST calls (**~6.65 hours** minimum across
  ~7 hourly windows).
* **Stages 3 & 4 (`eval_blind.py`, `abstention.py`)**: **0** API calls (read `cve/` locally).
* **Stage 5 (`mine_fix_guards.py`)**: 1 commit metadata call (`GET /repos/{repo}/commits/{sha}`)
  to resolve the parent SHA and modified files (commits whose archived `patches.sqlite` entry
  proves zero mineable source files are skipped locally with 0 calls), plus 2 whole-file
  fetches (`GET /repos/{repo}/contents/{path}?ref=...` at parent SHA and commit SHA) per
  modified authored, non-test, extractor-supported file. For `N` non-skipped commits touching
  an average of `f` mineable modified files, budget roughly `N × (1 + 2f)` core calls (for
  example, `20` commits in the bounded pilot examined `56` files). Both `archive_patches.py`
  and `mine_fix_guards.py` are resumable and wait out primary and secondary `403`/`429` rate
  limits via `archive_patches.rate_limit_wait`.

### Bounded live smoke test (20 commits, git-ignored `cve/pilot/`)

To verify the full pipeline end-to-end without overwriting `results/coverage.json` or waiting
hours on quota, we ran Stage 1 (`--limit-pages 1`: 100 recent reviewed advisories — 98
fix-linked, 1 `pr_only`, 1 `no_link`, 26 distinct repos), Stage 2 (`--max-commits 20`: all 20
`ok`), Stage 3 (`eval_blind.py`), and Stage 5 (`mine_fix_guards.py --limit 20 --export-parquet`)
into git-ignored `cve/pilot/`:

* **Stage 3 (Method 2 on 19 deduplicated pilot fixtures: 3 covered, 16 uncovered)** — smoke
  test only, not comparable to a full-corpus run: `recall@1 = 0.000`, `recall@3 = 0.000`,
  `answered_rate = 0.333`, `fp_rate_on_uncovered = 0.000` (0/16).
* **Stage 5 (`mine_fix_guards.py` on 20 commits)**: statuses `ok: 7`, `no_guards: 10`,
  `no_mineable_files: 2`, `too_many_files: 1`; `56` files examined, `35` skipped; `8` guard
  extractions deduplicated by `predicate_id` (across release-branch back-ports) to **`5` unique
  guards** (`3` permissive MIT in JavaScript/TypeScript, `2` non-permissive GPL-3.0 in Python
  strictly stripped to ADR-7 identifier-abstracted shapes with `raw_expression = NULL`,
  `context_snippet = NULL`, and sorted `variable_names`). Re-running with `--resume` processed
  `0` commits (`20` skipped). Exported `mined_predicates.parquet` matched the exact 13-column
  DuckDB schema of `data/mined/mined_predicates.parquet`.

### Stage 5 script (`mine_fix_guards.py`)

* Reads fix commits from `cve/patches.sqlite` (falling back to `cve/advisories.sqlite` when
  `patches.sqlite` is absent) and merges `ghsa_id` and CWE labels across back-port commits that
  produce the same `predicate_id`.
* Filters modified/renamed pre-existing files with `paths.py` (`is_query_source` /
  `is_vendored`) intersected with `invariant_miner.extractors.EXT_LANGUAGE` (plus extractor
  extensions outside `paths.SOURCE_EXT` such as `.zig` and `.sql`), excluding unit tests,
  vendored/generated files, created/deleted files, binary files, and files above
  `--max-file-bytes` (default 400,000).
* Extracts newly introduced guards via `invariant_miner.diff_miner.new_guards_between` +
  `enrich_predicate`, using exact added `+` line ranges parsed from `files[].patch` (with
  `difflib` fallback when a modified file's patch is omitted).
* Holds whole pre- and post-fix files only in memory and **strictly enforces ADR-7** in both
  `fix_guards.sqlite` (reinforced by a SQLite `CHECK` constraint) and `--export-parquet`
  (verified with `is_abstracted_shape` before writing).
* Supports `--limit`, `--resume` / `--no-resume`, `--permissive-only`, `--skip-merges`,
  `--export-parquet`, `--summary-out`, `--json`, and injectable `CommitFetcher` / `opener` for
  offline unit testing (`test_mine_fix_guards.py`). Handles primary/secondary `403`/`429` rate
  limits, transient `5xx`/network timeouts, and commits completed progress before re-raising on
  persistent throttling.

### Reproduction commands

```bash
# 1. Full archive rebuild (resumable; ~33.2k REST calls, ~7 h at 5,000 req/h)
python benchmarks/cve_corpus/collect_advisories.py --out-dir cve
python benchmarks/cve_corpus/archive_patches.py --db cve/patches.sqlite

# 2. Method-2 blind evaluation & abstention (offline once cve/ is built)
python benchmarks/cve_corpus/eval_blind.py --db cve/patches.sqlite --out-dir cve
python benchmarks/cve_corpus/abstention.py --eval cve/eval.json --out-dir cve
cp cve/eval_summary.json cve/eval.md cve/abstention.json cve/abstention.md \
   benchmarks/cve_corpus/results/

# 3. Stage 5 whole-file guard mining (resumable; ADR-7 enforced on every row)
python benchmarks/cve_corpus/mine_fix_guards.py \
  --patches-db cve/patches.sqlite \
  --out-db cve/fix_guards.sqlite \
  --resume \
  --export-parquet cve/mined_predicates.parquet
# Pass --permissive-only to skip non-permissive repos, or --limit N for bounded batches.
```

### Remaining work

1. Run the Stage 1 + 2 full archive rebuild across rate-limit windows, regenerate Method-2
   `results/` (`eval_blind.py` + `abstention.py`), and replace section 3's first-run table.
2. **Done (PR #37):** query-length normalisation (`QUERY_SIZE_REFERENCE = 8.0`) landed in
   `miner/src/invariant_miner/query/` (`query/bm25.py`, applied in `query/ranker.py`,
   re-exported from `invariant_miner.query`) and long negatives (`negative_long`) were added to
   `benchmarks/`.
3. **Miner implemented (`mine_fix_guards.py`):** run Stage 5 in resumable batches against the
   rebuilt archive (keep `cve/` out of Git), cluster mined `bugfix_diff` guards by CWE support,
   and review candidate new Tier 1 invariant cards.
