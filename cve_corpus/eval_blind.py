"""Stage 3: blind retrieval evaluation on real, independently-labelled fixes.

The original benchmark's failure was that fixtures were written against the cards. Here the
query is code that a third party shipped with a vulnerability in it: the *pre-fix* text of the
lines the fix commit touched. Nobody wrote those lines against this catalog.

Three signals per fixture, reported separately, never blended:

* `injected`  — the pre-fix text of the source hunks the commit changed (what the defender saw).
* `added`     — the guard the fix *added*. Not a retrieval query (it did not exist pre-fix);
                it is the canonical shape of the invariant, used to decide which card "ought"
                to have fired. This is the label, not the query.
* `negative`  — pre-fix text from changed hunks whose CWE maps to no card: code where the
                catalog should abstain. Used to measure the false-positive rate.

Labels come from the CWE recorded on the advisory, mapped to a card by `CWE_TO_CARD`. Fixtures
whose CWE maps to no card are reported as *uncovered* rather than scored as misses, so the
result separates "the ranker failed" from "the catalog has no card for this class of bug".

Run: `python cve_corpus/eval_blind.py --limit 300`
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "miner" / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from collect_advisories import CWE_TO_CARD, CWE_TO_PATTERN  # noqa: E402

from invariant_miner.query import CONFIDENCE_THRESHOLD, suggest_invariants  # noqa: E402
from invariant_miner.snapshots import rebuild_db  # noqa: E402

GENERIC_CWE_PREFIX = ("NVD-CWE-noinfo", "NVD-CWE-Other")
HUNK_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", re.M)


def _blocks(patch: str) -> list[tuple[str, str]]:
    """Split a unified diff into (file, body) blocks.

    Handles both real `git format-patch` output and the synthetic form built from GitHub's
    `files[].patch`, which has a `diff --git a/X b/X` line but no `---`/`+++` headers.
    """
    out = []
    parts = re.split(r"^(diff --git .*)$", patch, flags=re.M)
    # parts alternates: [prelude, header, body, header, body, ...]
    for i in range(1, len(parts), 2):
        header, body = parts[i], parts[i + 1] if i + 1 < len(parts) else ""
        m = re.search(r" b/(\S+)", header) or re.search(r"^\+\+\+ b/(\S+)", body, re.M)
        out.append((m.group(1) if m else "", body))
    return out


def pre_fix_hunks(patch: str) -> list[tuple[str, str]]:
    """Split a unified diff into (file, removed+context text) chunks.

    Only lines that existed before the fix are kept: context (` `) and removed (`-`) lines.
    Added lines (`+`) are what the fix introduced and did not exist in the vulnerable code.
    """
    out: list[tuple[str, str]] = []
    for fn, block in _blocks(patch):
        body: list[str] = []
        for line in block.splitlines():
            if line.startswith(("+++", "---", "index ", "@@")):
                if body:
                    out.append((fn, "\n".join(body)))
                    body = []
                continue
            if line.startswith("-") or line.startswith(" "):
                body.append(line[1:])
        if body:
            out.append((fn, "\n".join(body)))
    return out


def added_lines(patch: str) -> list[tuple[str, str]]:
    """Added lines per file: the guard the fix introduced."""
    out: list[tuple[str, str]] = []
    for fn, block in _blocks(patch):
        adds = [
            line[1:]
            for line in block.splitlines()
            if line.startswith("+") and not line.startswith("+++")
        ]
        if adds:
            out.append((fn, "\n".join(adds)))
    return out


def _severity_rank(sev: str | None) -> int:
    return {"critical": 0, "high": 1, "medium": 2, "low": 3}.get((sev or "").lower(), 4)


def _is_source(path: str) -> bool:
    """Docs, lockfiles and CI config are not code a defender would reason about."""
    low = path.lower()
    if low.endswith((".md", ".rst", ".txt", ".mdx", ".yaml", ".yml", ".json", ".lock", ".po")):
        return False
    return "/docs/" not in f"/{low}" and not low.startswith(".github/")


def build_fixtures(db_path: Path, limit: int = 0) -> list[dict]:
    conn = sqlite3.connect(db_path)
    catalog = db_path.parent / "advisories.duckdb"
    conn.execute("ATTACH DATABASE ? AS cat", [str(catalog)])
    rows = conn.execute(
        """
        SELECT p.repo, p.sha, p.patch, p.n_added, p.n_removed, p.n_source_files,
               a.ghsa_id, a.cve_id, a.cwes, a.severity, a.summary
        FROM patches p
        JOIN cat.fix_commits fc ON fc.repo = p.repo AND fc.sha = p.sha
        JOIN cat.advisories a ON a.ghsa_id = fc.ghsa_id
        WHERE p.status = 'ok' AND p.patch IS NOT NULL AND p.n_source_files > 0
        """
    ).fetchall()
    fixtures = []
    for repo, sha, patch, nadd, nrem, nsrc, ghsa, cve, cwes, sev, summary in rows:
        cwe_list = [c for c in (cwes or "").split(",") if c]
        if any(c.startswith(GENERIC_CWE_PREFIX) for c in cwe_list):
            cwe_list = [c for c in cwe_list if not c.startswith(GENERIC_CWE_PREFIX)]
        for cwe in cwe_list or [""]:
            card = CWE_TO_CARD.get(cwe)
            pre = pre_fix_hunks(patch)[:4]
            adds = added_lines(patch)[:4]
            pre = [(f, t) for f, t in pre if _is_source(f)]
            adds = [(f, t) for f, t in adds if _is_source(f)]
            if not pre:
                continue  # the fix touched only docs/config: no vulnerable code to query
            fixtures.append(
                {
                    "ghsa_id": ghsa,
                    "cve_id": cve,
                    "repo": repo,
                    "sha": sha,
                    "cwe": cwe,
                    "card": card,
                    "severity": sev,
                    "summary": summary,
                    "pre": pre,
                    "added": adds,
                    "n_added": nadd,
                    "n_removed": nrem,
                }
            )
    fixtures.sort(key=lambda f: (_severity_rank(f["severity"]), f["ghsa_id"]))
    return fixtures[:limit] if limit else fixtures


def evaluate(fixtures: list[dict], limit_per: int = 0) -> dict:
    # Rank against the canonical tier only: an adjudicator that cannot name the invariant
    # has no business comparing candidates, and the Tier 2 clusters are unformalised.
    conn = rebuild_db(":memory:", data_dir=REPO_ROOT / "data")
    scored, covered, uncovered = [], [], []
    for fixture in fixtures:
        if not fixture["pre"]:
            continue
        hits = suggest_invariants(
            conn,
            "\n".join(text for _, text in fixture["pre"]),
            include_unmapped_clusters=False,
            limit=5,
        )["results"]
        top = hits[0] if hits else None
        row = {
            "ghsa_id": fixture["ghsa_id"],
            "repo": fixture["repo"],
            "cwe": fixture["cwe"],
            "card": fixture["card"],
            "top": top["id"] if top else None,
            "top_score": round(top["score"], 3) if top else 0.0,
            "confident": bool(top and top["score"] >= CONFIDENCE_THRESHOLD),
            "rank_of_expected": next(
                (i for i, h in enumerate(hits, 1) if h["id"] == fixture["card"]), None
            ),
        }
        scored.append(row)
        (covered if fixture["card"] else uncovered).append(row)
    return {"rows": scored, "covered": covered, "uncovered": uncovered}


def summarise(result: dict, total_advisories: int) -> dict:
    covered = result["covered"]
    uncovered = result["uncovered"]
    n = len(covered)
    recall1 = sum(1 for r in covered if r["rank_of_expected"] == 1) / n if n else 0.0
    recall3 = sum(1 for r in covered if r["rank_of_expected"] and r["rank_of_expected"] <= 3) / n if n else 0.0
    answered = sum(1 for r in covered if r["confident"]) / n if n else 0.0
    fp = sum(1 for r in uncovered if r["confident"])
    by_cwe: dict[str, dict] = {}
    for r in covered:
        e = by_cwe.setdefault(r["cwe"], {"n": 0, "hit@1": 0, "hit@3": 0, "answered": 0})
        e["n"] += 1
        e["hit@1"] += r["rank_of_expected"] == 1
        e["hit@3"] += bool(r["rank_of_expected"] and r["rank_of_expected"] <= 3)
        e["answered"] += r["confident"]
    return {
        "advisories_in_catalog": total_advisories,
        "covered_fixtures": n,
        "uncovered_fixtures": len(uncovered),
        "covered_share_of_fixtures": round(n / max(n + len(uncovered), 1), 4),
        "recall@1": round(recall1, 4),
        "recall@3": round(recall3, 4),
        "answered_rate": round(answered, 4),
        "abstained_rate": round(1 - answered, 4),
        "fp_confident_on_uncovered": fp,
        "fp_rate_on_uncovered": round(fp / max(len(uncovered), 1), 4),
        "confidence_threshold": CONFIDENCE_THRESHOLD,
        "by_cwe": dict(sorted(by_cwe.items(), key=lambda kv: -kv[1]["n"])),
        "covered_card_counts": dict(Counter(r["card"] for r in covered).most_common()),
    }


def write_markdown(summary: dict, path: Path) -> None:
    lines = [
        "# Blind evaluation on real security fixes",
        "",
        "<!-- Generated by cve_corpus/eval_blind.py. Do not edit by hand. -->",
        "",
        "Queries are the pre-fix text of source hunks a real fix commit changed. Labels are the",
        "CWE on the advisory, mapped to a catalog card. Fixtures whose CWE has no card are",
        "*uncovered*, not misses.",
        "",
        f"- advisories in catalog: **{summary['advisories_in_catalog']:,}**",
        f"- scored fixtures on a covered card: **{summary['covered_fixtures']:,}**",
        f"- fixtures with no card (uncovered): **{summary['uncovered_fixtures']:,}**",
        f"- Recall@1 on covered: **{summary['recall@1']:.3f}** · Recall@3: {summary['recall@3']:.3f}",
        f"- answered (score ≥ {summary['confidence_threshold']}): {summary['answered_rate']:.3f}",
        f"- false positives on uncovered: {summary['fp_rate_on_uncovered']:.3f} "
        f"({summary['fp_confident_on_uncovered']} fixtures)",
        "",
        "## By CWE",
        "",
        "| CWE | fixtures | hit@1 | hit@3 | answered |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for cwe, e in summary["by_cwe"].items():
        lines.append(
            f"| {cwe} | {e['n']} | {e['hit@1'] / e['n']:.2f} | {e['hit@3'] / e['n']:.2f} | "
            f"{e['answered'] / e['n']:.2f} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="cve/patches.duckdb")
    parser.add_argument("--out-dir", default="cve")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)
    out = Path(args.out_dir)
    fixtures = build_fixtures(Path(args.db), limit=args.limit)
    result = evaluate(fixtures)
    conn = sqlite3.connect(Path(args.db))
    conn.execute("ATTACH DATABASE ? AS cat", [str(Path(args.db).parent / "advisories.duckdb")])
    total = conn.execute("SELECT COUNT(*) FROM cat.advisories").fetchone()[0]
    summary = summarise(result, total)
    for key in ("recall@1", "recall@3", "answered_rate", "fp_rate_on_uncovered"):
        print(f"{key:22s} {summary[key]:.3f}")
    print(f"covered {summary['covered_fixtures']:,}  uncovered {summary['uncovered_fixtures']:,}")
    (out / "eval.json").write_text(json.dumps({"summary": summary, "rows": result["rows"]}, indent=2))
    write_markdown(summary, out / "eval.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
