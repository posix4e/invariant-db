# CVE corpus: plan

A seeded corpus of hand-picked repos cannot produce external ground truth, and the weaknesses
the independent audit found (#22 mis-links, #23 lost relations, #24 self-tests, #26 saturated
benchmark) follow from that. This corpus is built from fixes other people shipped: every
GitHub-reviewed security advisory that links a fix commit.

It is not every fix ever shipped. GitHub reviews advisories for package ecosystems (npm, pip,
Composer, Maven, Go, Rust, RubyGems, NuGet and a few smaller ones); C and C++ projects and
unreviewed CVEs are out of scope until another source is added.

## Stages

| # | Stage | Output (under the git-ignored `cve/`) | Answers |
| - | ----- | ------ | ------- |
| 1 | **Collect** every GitHub-reviewed advisory | `advisories.jsonl`, `advisories.sqlite`, `coverage.json` | How big is the labelled universe, and how much of it has a fix commit? |
| 2 | **Archive** each fix commit's diff and its repository's licence | `patches.sqlite` | For each fix: what changed, how much, and under which licence. |
| 3 | **Blind evaluate** `query-by-code` on pre-fix code | `eval.json`, `eval_summary.json`, `eval.md` | How often does the catalog retrieve a relevant card for real vulnerable code, and how often does it answer confidently on code no card covers? |
| 4 | **Abstention** at matched false-positive rates | `abstention.json`, `abstention.md` | At a false-positive rate a developer would accept, how much does the catalog answer and how often is it right? |
| 5 | **Mine guards and grow the catalog** (`mine_fix_guards.py`) | `fix_guards.sqlite` (opt. `mined_predicates.parquet`) | Which new patterns and cards the corpus demands, ranked by CVE support. |

Stages 1 and 2 call GitHub's API: about 380 pages, then one call per commit and one per
repository, about 33,000 in all (some six to seven hours at the authenticated rate limit).
Stage 3 reads the archive; stage 4 reads stage 3's `eval.json`. Stage 5 (`mine_fix_guards.py`)
fetches whole pre- and post-fix files in memory (via parent SHA resolved from GitHub's commit
API), runs `invariant_miner.diff_miner.new_guards_between` + `enrich_predicate`, and enforces
ADR-7 stripping before writing `fix_guards.sqlite` or optional `--export-parquet`.

The tables are SQLite files. Summaries of the last full run are committed under
`benchmarks/cve_corpus/results/`; see the note there on which method produced them.

## Stage 1 invariants

* Enumerate with cursor pagination (`rel="next"`). `?page=N` is ignored by the advisories
  endpoint and returns page 1 forever, which is how a "full" crawl can silently hold 101 rows.
* Classify each advisory into exactly one bucket:

  | bucket | meaning | size (run of 2026-12-03) |
  | --- | --- | ---: |
  | `has_commit` | description/references contain a GitHub `/commit/<sha>` URL | 21,091 of 38,230 (55.2%) |
  | `no_link` | no code link at all: needs CVE→repo mapping | 15,094 (39.5%) |
  | `pr_only` | only a `/pull/` link: fix not locatable without a mapper | 1,988 (5.2%) |
  | `small_no_link` | the advisory itself says the fix is too small to demonstrate | 57 (0.1%) |

* One row per `(repo, sha, ghsa_id)`: 26,864 unique commits in 5,979 repositories.
* CVE count is reported alongside advisory count; the two are not interchangeable (33,440
  distinct CVEs for 38,230 advisories).

## Decision: what "all" means

We index **all** fix-linked advisories. We do **not** claim a card for each: stage 3 reports
retrieval against today's 20 cards (honest, low), and fixes whose CWE maps to no card are
reported as *uncovered*, not scored as misses. Conflating the two is how the original
"100% Recall@1" figure was produced.

A CWE is mapped to a card only when the weakness is a violation of that card's invariant
(`CWE_TO_CARD` in `collect_advisories.py`, with the rejected mappings listed beside it). The
label is coarse either way: it names the class of the bug, not the invariant the code needed.

## Licence policy (ADR-7, unchanged)

The licence is resolved at archive time via the repository API, not from the advisory.

The local archive stores the diff of every fix commit whatever the licence, and a diff is
verbatim source. It therefore stays local: `cve/` is git-ignored and must not be published.
Only what ADR-7 allows may leave it for the catalog: raw source from repositories on the
permissive allow-list, and an identifier-abstracted shape plus a permalink for everything else.
