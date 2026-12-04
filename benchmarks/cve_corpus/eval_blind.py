"""Stage 3: blind retrieval evaluation on real, independently-labelled fixes.

The original benchmark's failure was that fixtures were written against the cards. Here the
query is code that a third party shipped with a vulnerability in it: the *pre-fix* text of the
lines a fix commit touched. Nobody wrote those lines against this catalog.

How a fixture is built:

* **One fixture per fix commit.** A commit linked to several advisories, or to an advisory
  with several CWEs, is still one piece of code and is scored once. Its labels are the union.
  Commits whose query text is identical (a fix back-ported to release branches) are merged.
* **Query**: the pre-fix text (context and removed lines) of the first `MAX_HUNKS` hunks in
  authored, non-test source files. Docs, changelogs, lockfiles, tests and vendored or
  generated code are skipped *before* the hunks are counted.
* **Label**: the advisory's CWEs mapped to cards by `CWE_TO_CARD`. A fixture with at least
  one mapped CWE is *covered*; any of its mapped cards counts as a hit. A fixture with none
  is *uncovered* and is used to measure how often the ranker answers confidently anyway.

What the label can and cannot say: a CWE names the class of the bug, not the invariant the
code needed, and "uncovered" means "no mapped CWE", not "no card could apply". Recall here is
a floor on usefulness and the false-positive rate a ceiling on harm; both are reported next
to baselines and broken down by query length, so we can check that length normalisation
keeps false positives flat across sizes and see how recall changes with context length.

Run: `python benchmarks/cve_corpus/eval_blind.py --limit 300`
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT / "miner" / "src"))
sys.path.insert(0, str(HERE))

from collect_advisories import CWE_TO_CARD, existing_or_legacy
from paths import is_query_source

from invariant_miner.query import CONFIDENCE_THRESHOLD, suggest_invariants
from invariant_miner.snapshots import rebuild_db

METHOD_VERSION = 2
MAX_HUNKS = 4
TOP_K = 5
GENERIC_CWE_PREFIX = ("NVD-CWE-noinfo", "NVD-CWE-Other")
#: Query-length buckets, in lines of pre-fix text: (label, low inclusive, high exclusive).
LENGTH_BUCKETS = (
    ("1-9", 1, 10),
    ("10-19", 10, 20),
    ("20-39", 20, 40),
    ("40-79", 40, 80),
    ("80+", 80, 10**9),
)
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_DIFF_HEADER_RE = re.compile(r"^(diff --git .*)$", re.MULTILINE)
_HEADER_PATH_RE = re.compile(r"^diff --git (?:a/(.+) b/\1|a/.*? b/(.+))$")


@dataclass(frozen=True)
class Hunk:
    """One hunk of a unified diff, reduced to what existed before the fix."""

    path: str
    #: Context and removed lines, in order: the text of this region before the commit.
    pre: str
    removed: int
    added: int


def _blocks(patch: str) -> list[tuple[str, str]]:
    """Split a unified diff into (file, body) blocks.

    Handles both `git diff` output and the form built from GitHub's `files[].patch`, which
    has a `diff --git a/X b/X` line but no `---`/`+++` headers.
    """
    out = []
    parts = _DIFF_HEADER_RE.split(patch)
    # parts alternates: [prelude, header, body, header, body, ...]
    for i in range(1, len(parts), 2):
        header, body = parts[i], parts[i + 1] if i + 1 < len(parts) else ""
        m = _HEADER_PATH_RE.match(header)
        if m and m.group(1) is not None:
            path = m.group(1)
        else:
            plus = re.search(r"^\+\+\+ b/(.*)$", body, re.MULTILINE)
            path = plus.group(1) if plus else (m.group(2) if m else "")
        out.append((path.strip(), body))
    return out


def split_hunks(patch: str) -> list[Hunk]:
    """Every hunk of a unified diff, with its pre-fix text.

    Lines are classified only inside a hunk (after an `@@` line), so a removed line that
    happens to start with `--` is content, not a file header. Added lines did not exist in
    the vulnerable code and are counted but not kept.
    """
    hunks: list[Hunk] = []
    for path, block in _blocks(patch):
        pre: list[str] | None = None
        removed = added = 0
        for line in [*block.splitlines(), "@@"]:
            if line.startswith("@@"):
                if pre is not None:
                    hunks.append(Hunk(path, "\n".join(pre), removed, added))
                pre, removed, added = [], 0, 0
            elif pre is None:
                continue  # file header: index, mode, ---, +++
            elif line.startswith("-"):
                pre.append(line[1:])
                removed += 1
            elif line.startswith("+"):
                added += 1
            elif line.startswith(" ") or not line:
                pre.append(line[1:])
            # anything else ("\ No newline at end of file") is diff bookkeeping
    return hunks


def query_hunks(patch: str) -> list[Hunk]:
    """The first `MAX_HUNKS` hunks with pre-fix text in authored, non-test source files."""
    usable = [h for h in split_hunks(patch) if h.pre.strip() and is_query_source(h.path)]
    return usable[:MAX_HUNKS]


def _cwe_list(cwes: str | None) -> list[str]:
    return [c for c in (cwes or "").split(",") if c and not c.startswith(GENERIC_CWE_PREFIX)]


def _advisory_groups(links: dict[tuple[str, str], list[tuple[str, str, str]]]) -> dict[str, str]:
    """Advisory -> representative of its connected component (advisories sharing a commit).

    A held-out split keyed on this cannot put two fixtures of the same vulnerability on
    opposite sides, even when an advisory has several commits or a commit several advisories.
    """
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for advisories in links.values():
        roots = sorted({find(ghsa) for ghsa, _, _ in advisories})
        for other in roots[1:]:
            parent[other] = roots[0]
    return {ghsa: find(ghsa) for ghsa in parent}


def build_fixtures(db_path: Path, limit: int = 0) -> tuple[list[dict], dict[str, int]]:
    """One fixture per archived fix commit, plus counts of what was left out and why."""
    conn = sqlite3.connect(db_path)
    try:
        catalog = existing_or_legacy(db_path.parent / "advisories.sqlite")
        conn.execute("ATTACH DATABASE ? AS cat", [str(catalog)])

        links: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
        for repo, sha, ghsa, cwes, severity in conn.execute(
            """
            SELECT fc.repo, fc.sha, a.ghsa_id, a.cwes, a.severity
            FROM cat.fix_commits fc
            JOIN cat.advisories a ON a.ghsa_id = fc.ghsa_id
            ORDER BY fc.repo, fc.sha, a.ghsa_id
            """
        ):
            links[(repo, sha)].append((ghsa, cwes or "", severity or ""))
        group_of = _advisory_groups(links)

        stats = {"commits_archived": 0, "no_source_hunk": 0, "duplicate_query": 0}
        by_query: dict[str, dict] = {}
        for repo, sha, patch in conn.execute(
            "SELECT repo, sha, patch FROM patches "
            "WHERE status = 'ok' AND patch IS NOT NULL ORDER BY repo, sha"
        ):
            advisories = links.get((repo, sha))
            if not advisories:
                continue
            stats["commits_archived"] += 1
            hunks = query_hunks(patch)
            if not hunks:
                stats["no_source_hunk"] += 1
                continue
            query = "\n".join(h.pre for h in hunks)
            ghsa_ids = [ghsa for ghsa, _, _ in advisories]
            cwes = sorted({c for _, cwe_text, _ in advisories for c in _cwe_list(cwe_text)})
            digest = hashlib.sha256(query.encode()).hexdigest()
            kept = by_query.get(digest)
            if kept is not None:
                # The same pre-fix text: a back-port of a fix already counted. Keep its labels.
                stats["duplicate_query"] += 1
                kept["ghsa_ids"] = sorted({*kept["ghsa_ids"], *ghsa_ids})
                kept["cwes"] = sorted({*kept["cwes"], *cwes})
                kept["group"] = min(kept["group"], *(group_of[g] for g in ghsa_ids))
                kept["severity"] = min(
                    (kept["severity"], *(s.lower() for _, _, s in advisories)),
                    key=_severity_rank,
                )
                continue
            by_query[digest] = {
                "repo": repo,
                "sha": sha,
                "ghsa_ids": ghsa_ids,
                "group": min(group_of[g] for g in ghsa_ids),
                "cwes": cwes,
                "severity": min((s.lower() for _, _, s in advisories), key=_severity_rank),
                "files": sorted({h.path for h in hunks}),
                "query": query,
                "query_lines": query.count("\n") + 1,
                "removed_lines": sum(h.removed for h in hunks),
            }
    finally:
        conn.close()
    fixtures = list(by_query.values())
    for fixture in fixtures:
        fixture["cards"] = sorted({CWE_TO_CARD[c] for c in fixture["cwes"] if c in CWE_TO_CARD})
    # A commit sha is as good as a random number: `--limit N` is then a fair sample.
    fixtures.sort(key=lambda f: f["sha"])
    return (fixtures[:limit] if limit else fixtures), stats


def _severity_rank(severity: str) -> int:
    return _SEVERITY_RANK.get(severity, 4)


def evaluate(fixtures: list[dict], conn=None) -> list[dict]:
    """Run each fixture's query against the canonical tier; one scored row per fixture.

    Tier 2 clusters are left out: they are unformalised, and a tool that cannot name the
    invariant has nothing to be right or wrong about here.
    """
    owns_conn = conn is None
    if owns_conn:
        conn = rebuild_db(":memory:", data_dir=REPO_ROOT / "data")
    try:
        rows = []
        for fixture in fixtures:
            hits = suggest_invariants(
                conn, fixture["query"], include_unmapped_clusters=False, limit=TOP_K
            )["results"]
            rank_of = {h["id"]: i for i, h in enumerate(hits, 1)}
            top = hits[0] if hits else None
            rows.append(
                {
                    "repo": fixture["repo"],
                    "sha": fixture["sha"],
                    "ghsa_ids": fixture["ghsa_ids"],
                    "group": fixture["group"],
                    "cwes": fixture["cwes"],
                    "cards": fixture["cards"],
                    "ranks": {card: rank_of.get(card) for card in fixture["cards"]},
                    "top": top["id"] if top else None,
                    "top_score": top["score"] if top else 0.0,
                    "second_score": hits[1]["score"] if len(hits) > 1 else 0.0,
                    "bm25": top["bm25_score"] if top else 0.0,
                    "n_matched": len(top["matched_terms"]) if top else 0,
                    "coverage": top["autogram_score"] if top else 0.0,
                    "confident": bool(top and top["confident"]),
                    "query_lines": fixture["query_lines"],
                    "removed_lines": fixture["removed_lines"],
                }
            )
        return rows
    finally:
        if owns_conn:
            conn.close()


def is_hit(row: dict, k: int) -> bool:
    """True when any of the fixture's expected cards is in the top `k`."""
    return any(rank is not None and rank <= k for rank in row["ranks"].values())


def _share(count: int, total: int) -> float:
    return round(count / total, 4) if total else 0.0


def _baselines(covered: list[dict], n_cards: int) -> dict[str, float]:
    """What recall costs nothing: a uniformly random ranking, and one fixed answer."""
    n = len(covered)
    random_at = {
        k: sum(1 - math.comb(n_cards - len(r["cards"]), k) / math.comb(n_cards, k) for r in covered)
        for k in (1, 3)
    }
    common = [card for card, _ in Counter(c for r in covered for c in r["cards"]).most_common()]
    constant_at = {
        k: sum(1 for r in covered if set(r["cards"]).intersection(common[:k])) for k in (1, 3)
    }
    return {
        "random_recall@1": round(random_at[1] / n, 4) if n else 0.0,
        "random_recall@3": round(random_at[3] / n, 4) if n else 0.0,
        "most_common_card_recall@1": _share(constant_at[1], n),
        "most_common_cards_recall@3": _share(constant_at[3], n),
    }


def summarise(rows: list[dict], *, n_cards: int, stats: dict[str, int]) -> dict:
    covered = [r for r in rows if r["cards"]]
    uncovered = [r for r in rows if not r["cards"]]
    n = len(covered)

    by_cwe: dict[str, dict[str, int]] = {}
    for r in covered:
        for cwe in r["cwes"]:
            card = CWE_TO_CARD.get(cwe)
            if card is None:
                continue
            rank = r["ranks"][card]
            e = by_cwe.setdefault(cwe, {"n": 0, "hit@1": 0, "hit@3": 0, "answered": 0})
            e["n"] += 1
            e["hit@1"] += rank == 1
            e["hit@3"] += rank is not None and rank <= 3
            e["answered"] += r["confident"]

    by_length = {}
    for label, low, high in LENGTH_BUCKETS:
        bucket = [r for r in rows if low <= r["query_lines"] < high]
        unc = [r for r in bucket if not r["cards"]]
        cov = [r for r in bucket if r["cards"]]
        by_length[label] = {
            "n": len(bucket),
            "confident": _share(sum(r["confident"] for r in bucket), len(bucket)),
            "uncovered_n": len(unc),
            "uncovered_confident": _share(sum(r["confident"] for r in unc), len(unc)),
            "covered_n": len(cov),
            "covered_recall@1": _share(sum(is_hit(r, 1) for r in cov), len(cov)),
        }

    context_only = [r for r in rows if r["removed_lines"] == 0]
    lengths = sorted(r["query_lines"] for r in rows)
    return {
        "method_version": METHOD_VERSION,
        "commits_archived": stats.get("commits_archived", 0),
        "commits_without_source_hunk": stats.get("no_source_hunk", 0),
        "duplicate_queries_merged": stats.get("duplicate_query", 0),
        "fixtures": len(rows),
        "covered_fixtures": n,
        "uncovered_fixtures": len(uncovered),
        "covered_share_of_fixtures": _share(n, len(rows)),
        "canonical_cards": n_cards,
        "recall@1": _share(sum(is_hit(r, 1) for r in covered), n),
        "recall@3": _share(sum(is_hit(r, 3) for r in covered), n),
        **_baselines(covered, n_cards),
        "confidence_threshold": CONFIDENCE_THRESHOLD,
        "answered_rate": _share(sum(r["confident"] for r in covered), n),
        "fp_confident_on_uncovered": sum(r["confident"] for r in uncovered),
        "fp_rate_on_uncovered": _share(sum(r["confident"] for r in uncovered), len(uncovered)),
        "median_query_lines": lengths[len(lengths) // 2] if lengths else 0,
        "context_only_fixtures": len(context_only),
        "by_query_lines": by_length,
        "by_cwe": dict(sorted(by_cwe.items(), key=lambda kv: -kv[1]["n"])),
        "expected_card_counts": dict(Counter(c for r in covered for c in r["cards"]).most_common()),
    }


def write_markdown(summary: dict, path: Path) -> None:
    s = summary
    lines = [
        "# Blind evaluation on real security fixes",
        "",
        "<!-- Generated by benchmarks/cve_corpus/eval_blind.py. Do not edit by hand. -->",
        "",
        "One fixture per fix commit. The query is the pre-fix text of the first source hunks",
        "the commit changed; the label is the advisory's CWEs mapped to catalog cards. A",
        "fixture with no mapped CWE is *uncovered*, not a miss.",
        "",
        (
            f"- fix commits archived: **{s['commits_archived']:,}** "
            f"({s['commits_without_source_hunk']:,} changed no source hunk, "
            f"{s['duplicate_queries_merged']:,} duplicated another commit's query)"
        ),
        (
            f"- fixtures: **{s['fixtures']:,}** — covered {s['covered_fixtures']:,}, "
            f"uncovered {s['uncovered_fixtures']:,}"
        ),
        f"- Recall@1 on covered: **{s['recall@1']:.3f}** · Recall@3: {s['recall@3']:.3f}",
        (
            f"- baselines over {s['canonical_cards']} cards — random: "
            f"{s['random_recall@1']:.3f} / {s['random_recall@3']:.3f}; always the most common "
            f"card(s): {s['most_common_card_recall@1']:.3f} / {s['most_common_cards_recall@3']:.3f}"
        ),
        (
            f"- covered fixtures answered (score ≥ {s['confidence_threshold']}): "
            f"{s['answered_rate']:.3f}"
        ),
        (
            f"- confident answers on uncovered fixtures: **{s['fp_rate_on_uncovered']:.3f}** "
            f"({s['fp_confident_on_uncovered']:,})"
        ),
        (
            f"- median query: {s['median_query_lines']} lines; "
            f"{s['context_only_fixtures']:,} fixtures removed no line (context only)"
        ),
        "",
        "## By query length",
        "",
        "The ranker normalises BM25 evidence by sqrt(reference / size) above the reference",
        "query size; this table checks how confident share and recall behave by query length.",
        "",
        (
            "| Lines in query | fixtures | confident | uncovered | uncovered confident "
            "| covered | covered hit@1 |"
        ),
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, e in s["by_query_lines"].items():
        lines.append(
            f"| {label} | {e['n']:,} | {e['confident']:.2f} | {e['uncovered_n']:,} | "
            f"{e['uncovered_confident']:.2f} | {e['covered_n']:,} | "
            f"{e['covered_recall@1']:.2f} |"
        )
    lines += [
        "",
        "## By CWE",
        "",
        "A fixture with two mapped CWEs appears in both rows.",
        "",
        "| CWE | fixtures | hit@1 | hit@3 | answered |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for cwe, e in s["by_cwe"].items():
        lines.append(
            f"| {cwe} | {e['n']:,} | {e['hit@1'] / e['n']:.2f} | {e['hit@3'] / e['n']:.2f} | "
            f"{e['answered'] / e['n']:.2f} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="cve/patches.sqlite")
    parser.add_argument("--out-dir", default="cve")
    parser.add_argument("--limit", type=int, default=0, help="score a sample of N fixtures")
    args = parser.parse_args(argv)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    fixtures, stats = build_fixtures(existing_or_legacy(Path(args.db)), limit=args.limit)
    conn = rebuild_db(":memory:", data_dir=REPO_ROOT / "data")
    try:
        n_cards = conn.execute("SELECT COUNT(*) FROM canonical_invariants").fetchone()[0]
        rows = evaluate(fixtures, conn)
    finally:
        conn.close()
    summary = summarise(rows, n_cards=n_cards, stats=stats)

    for key in ("recall@1", "recall@3", "answered_rate", "fp_rate_on_uncovered"):
        print(f"{key:22s} {summary[key]:.3f}")
    print(f"covered {summary['covered_fixtures']:,}  uncovered {summary['uncovered_fixtures']:,}")
    (out / "eval.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    (out / "eval_summary.json").write_text(json.dumps({"summary": summary}, indent=2) + "\n")
    write_markdown(summary, out / "eval.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
