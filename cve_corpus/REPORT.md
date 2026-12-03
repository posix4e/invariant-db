# invariant-db: re-evaluation and the CVE corpus

Date: 2026-12-03. Scope: an independent read of `posix4e/invariant-db` (HEAD after audit
remediation), then a from-scratch collection of every security fix the ecosystem shipped, to
replace the self-authored benchmark with an external one.

## 1. What the site and repo actually are

* A DuckDB catalog of 20 hand-written invariant cards, each with a Lean 4 theorem over a small
  worked example, and 15,586 predicates mined from 53 hand-picked repositories.
* The earlier audit (issue #21) found the previous "1.0000 Recall@1" was a measurement artifact
  and most Tier-1 "empirical support" links were wrong. Both were revised in PR #35.
* After remediation the numbers are honest but small: **4 of 20 cards** have any linked
  evidence, 6 of 167 open clusters are linked to a card.

Fable/Neon appear nowhere in the repository; there is no artifact from either to check.

## 2. The CVE corpus (this work)

The weakness the audit named is "no external ground truth". A seeded corpus cannot supply it;
every fix the ecosystem shipped can.

| Stage | Output | State |
| --- | --- | --- |
| 1. Collect every GitHub-reviewed advisory | `advisories.jsonl`, `advisories.duckdb`, `coverage.json` | done |
| 2. Archive the diff of every fix commit | `patches.duckdb`, `touched_sources` | running |
| 3. Blind retrieval evaluation on pre-fix code | `eval.json`, `eval.md` | ready |
| 4. Grow the catalog and re-cluster | `candidate_invariants.jsonl` | pending |

### Stage 1 result

| Bucket | Advisories | Share |
| --- | ---: | ---: |
| Fix-linked (`/commit/<sha>`) | 21,091 | 55.2% |
| No code link (needs CVE→repo mapper) | 15,094 | 39.5% |
| PR link only (needs PR→merge mapper) | 1,988 | 5.2% |
| Advisory says the fix is too small | 57 | 0.1% |
| **Total** | **38,230** | 33,440 distinct CVEs |

26,864 unique commits in 5,979 repositories. 4,929 fix-linked advisories (23%) map onto an
existing card; the rest are classes with no card, led by XSS (2,740), path traversal (1,313),
information exposure (929) and injection (660 + 452 + 431).

### What stage 3 will and will not say

* **Does** say: on real, independently-shipped vulnerable code, how often the catalog retrieves
  a relevant card, and how often it answers confidently on code no card covers.
* **Does not** say: that the 20-card vocabulary is adequate. Uncovered classes are reported as
  coverage gaps, not scored as recall misses, so the two failures stay distinguishable.

### Collector bugs found and fixed (all produced plausible-but-wrong output)

1. `gh api` drops query parameters, so `?page=N` returned page 1 three hundred times.
2. The `Link` header is capitalised; a case-sensitive dict returned "no next page" and the
   crawl reported success after 100 rows.
3. `references` is a list of URL *strings*, not objects. Reading `.get("url")` classified 91%
   of advisories as linkless; the guard now refuses a run below 10% fix-linked.
4. `json.dump(sort_keys=True)` silently re-sorted the CWE table alphabetically (CWE-1004 before
   CWE-79).
5. GitHub's `files[].patch` has no `---`/`+++` headers, so a parser keyed on them returned empty
   filenames; filename now comes from the `diff --git a/X b/X` header.

### Stage 2 result

26,719 of 26,864 commits archived with a diff (99.5%); 358 MB of patches over 74,164 touched
source files. Only 8.4% are unmineable (1,126 touch no source file, 1,116 change <=2 lines).
About 34% sit under a non-permissive or unrecognised licence, so they can ship as shape +
permalink only, not verbatim source.

### Stage 3 result (blind, 34,166 fixtures)

| Metric | Value |
| --- | ---: |
| Fixtures whose CWE maps to a card | 6,660 (19.5%) |
| Fixtures with no card | 27,506 (80.5%) |
| Recall@1 (covered) | **0.129** |
| Recall@3 | 0.291 |
| Answered at the shipped threshold 0.5 | 0.637 |
| **False positives on uncovered code** | **0.534** |

Best covered classes: CWE-613 session expiry (hit@1 0.57), CWE-287 auth bypass (0.29),
CWE-502 deserialisation (0.26). Worst: CWE-400 DoS (0.02 — the CWE->card mapping is itself
wrong there) and CWE-190 overflow (0.02). The self-authored benchmark reported 0.68 on 72
fixtures; this is what the same ranker does on code nobody wrote for it.

### Stage 4 result: abstention

The 53% false-positive rate is not a threshold problem: a threshold trades one error for the
other along a fixed curve. A gate built from the ranker's own output does slightly better. At
matched false-positive rates on a held-out half of advisories (16,986 fixtures):

| Operating point | answered | correct, given answered |
| --- | ---: | ---: |
| fp <= 1% (threshold) | 1.8% | 46.7% |
| fp <= 1% (learned gate) | 2.0% | 51.5% |
| fp <= 5% (threshold) | 8.0% | 35.2% |
| fp <= 5% (learned gate) | 8.6% | 36.6% |

**At a false-positive rate a developer would tolerate, the catalog answers 2-9% of real
vulnerability code and is right about a third to half of the time when it does.** The limit
is retrieval quality, not calibration.

### Bugs found and fixed (all produced plausible-but-wrong output)

1. `gh api` drops query parameters, so `?page=N` returned page 1 three hundred times.
2. The `Link` header is capitalised; a case-sensitive dict returned "no next page" and the
   crawl reported success after 100 rows.
3. `references` is a list of URL *strings*, not objects. Reading `.get("url")` classified 91%
   of advisories as linkless; the guard now refuses a run below 10% fix-linked.
4. `json.dump(sort_keys=True)` silently re-sorted the CWE table alphabetically.
5. GitHub's `files[].patch` has no `---`/`+++` headers, so a parser keyed on them returned
   empty filenames; filename now comes from the `diff --git a/X b/X` header.
6. The abstention `specificity` feature was constant (1/(1+df) is ~0.5 either way), so it
   contributed nothing; replaced by IDF.
7. The learned gate abstained on 100% of held-out data: with 1 positive per 70 negatives, plain
   logistic loss makes "never answer" optimal. Fixed with class weights.

## 3. Recommendation
Keep the Lean library and the two-tier structure. Replace "mined from 53 repos" with the CVE
corpus as the evidence base, and publish stage-3 recall per CWE rather than a single headline
number. The honest claim after this work is "here is how the catalog performs on N thousand
independently-labelled vulnerabilities", which is a claim that can be checked and that can fail.
