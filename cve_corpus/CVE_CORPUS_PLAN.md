# CVE corpus: plan

Replacing the seeded corpus with every fix the ecosystem actually shipped, because a seeded
corpus of hand-picked repos cannot produce external ground truth and every weakness the
independent audit found (#22 mis-links, #23 lost relations, #24 self-tests, #26 saturated
benchmark) is a consequence of that.

## Stages

| # | Stage | Output | Answers |
| - | ----- | ------ | ------- |
| 1 | **Collect** every GitHub-reviewed advisory | `cve/advisories.jsonl`, `cve/advisories.duckdb`, `cve/coverage.json` | How big is the labelled universe, and how much of it has a fix commit? |
| 2 | **Archive** each fixing commit's diff, honouring ADR-7 licences | `cve/patches.duckdb`, `cve/blobs/` | For each CVE: the pre-fix source, the post-fix source, and the added guard. |
| 3 | **Blind evaluate** `query-by-code` on pre-fix code | `cve/eval.json`, `cve/eval.md` | Does the catalog retrieve the right card for a real, independently-labelled vulnerability? |
| 4 | **Grow the catalog** and re-cluster | `cve/candidate_invariants.jsonl` | Which new patterns/cards the corpus demands, ranked by CVE support. |

Stage 1 runs first and is the only one that touches GitHub's API. Stages 2–4 consume its tables.

## Stage 1 invariants

* Enumerate with cursor pagination (`rel="next"`). `?page=N` is ignored by the advisories
  endpoint and returns page 1 forever, which is how a "full" crawl can silently hold 101 rows.
* Classify each advisory into exactly one bucket:

  | bucket | meaning | size (last full run) |
  | --- | --- | ---: |
  | `has_commit` | description/references contain a GitHub `/commit/<sha>` URL | 21,090 of 38,229 (55.2%) |
  | `pr_only` | only a `/pull/` link: fix not locatable without a mapper | 1,989 (5.2%) |
  | `small_no_link` | the advisory itself says the fix is too small to demonstrate | 134 (0.4%) |
  | `no_link` | no code link at all: needs CVE→repo mapping | 15,016 (39.3%) |

* One row per `(repo, sha, ghsa_id)`: 26,862 unique commits land in 5,828 repositories.
* CVE count is reported alongside advisory count; the two are not interchangeable (~1.1
  advisories per CVE).

## Decision: what "all" means

We index **all** fix-linked advisories. We do **not** claim a card for each: stage 3 reports
retrieval against today's 20 cards (honest, low), and stage 4 shows what the corpus *would*
support if the taxonomy grew to meet it. Conflating the two is how the original
"100% Recall@1" figure was produced.

## Licence policy (ADR-7, unchanged)

Raw source is stored only for repositories on the permissive allow-list; the licence is
resolved at archive time via the repository API, not from the advisory. Everything else is
kept as an identifier-abstracted shape plus a permalink.
