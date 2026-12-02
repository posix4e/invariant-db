"""Data-quality and license-policy gate for the git-tracked snapshots under `data/`.

Run as `python -m invariant_miner.quality --data-dir data --check`. Every check is a hard
property the extractor and harvest are meant to guarantee by construction; the gate exists so
that a regression in either shows up in CI instead of in the published catalog.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import duckdb

from invariant_miner.cluster_review import load_label_entries
from invariant_miner.extractors import is_unit_test_path
from invariant_miner.lexing import is_balanced
from invariant_miner.normalizer import is_abstracted_shape
from invariant_miner.query import tokenize_identifier
from invariant_miner.sampler import is_permissive_license
from invariant_miner.snapshots import rebuild_db

# A row that is only the declaration line of a test/spec construct states no condition.
_DECLARATION_ONLY = re.compile(
    r"^(?:@given\b|proptest!|(?:await\s+)?fc\.assert\s*\($|fc\.(?:async)?[Pp]roperty\s*\($"
    r"|function\s+invariant_\w*\s*\([^)]*\)[^=<>!]*$|(?:theorem|lemma|def)\s+\S+\s*$)"
)
# CVL `rule name(args) {` / `invariant name(args)` headers with no expression after them.
_CVL_HEADER_ONLY = re.compile(
    r"^(?:rule|invariant)\s+\w+\s*(?:\([^)]*\))?\s*:?\s*(?:assert)?\s*\{?$"
)
_EMPTY_DEFINITION = re.compile(r"==\s*$")
# `a, b` with no call and no operator: an equality assertion whose relation was dropped.
_BARE_PAIR = re.compile(r"^[\w.\[\]]+\s*,\s*[\w.\[\]]+$")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

MAX_REPO_SHARE = 0.15
MIN_LINK_SUPPORT = 0.6  # share of reviewed samples that must be instances of the invariant
REVIEW_SAMPLE_TARGET = 15
MIN_ROWS_PER_LANGUAGE = 20
_NO_PATH_RULE_LANGS = frozenset({"TLA+", "Dafny", "Lean", "Certora"})


def _tokens(text: str) -> set[str]:
    out: set[str] = set()
    for ident in _IDENT_RE.findall(text):
        out.update(tokenize_identifier(ident))
    return out


def compute_quality(
    conn: duckdb.DuckDBPyConnection, labels: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Measure the snapshot loaded in `conn` and list every violated guarantee.

    `labels` are the entries of the reviewed label file. When given, every cluster must have
    been reviewed, the stored labels and links must be exactly what the file says, and every
    link must rest on enough reviewed samples.
    """
    rows = conn.execute(
        """
        SELECT mp.predicate_id, mp.repo_id, mp.file_path, mp.source_kind, mp.language,
               mp.raw_expression, mp.normalized_expr, mp.context_snippet, mp.commit_sha, r.license
        FROM mined_predicates AS mp
        JOIN repos AS r ON r.repo_id = mp.repo_id
        ORDER BY mp.predicate_id
        """
    ).fetchall()
    total = len(rows)
    violations: dict[str, list[str]] = {}

    def flag(rule: str, item: str) -> None:
        violations.setdefault(rule, []).append(item)

    per_repo: dict[str, int] = {}
    per_language: dict[str, int] = {}
    seen_in_repo: set[tuple[str, str]] = set()
    stripped_rows = 0
    for pid, repo_id, path, kind, lang, raw, norm, ctx, sha, lic in rows:
        per_repo[repo_id] = per_repo.get(repo_id, 0) + 1
        per_language[lang] = per_language.get(lang, 0) + 1
        text = norm or ""
        if not text.strip():
            flag("empty_expression", pid)
        if not is_balanced(text):
            flag("unbalanced_brackets", pid)
        if (
            _DECLARATION_ONLY.match(text)
            or (lang == "TLA+" and _EMPTY_DEFINITION.search(text))
            or (lang == "Certora" and _CVL_HEADER_ONLY.match(text))
        ):
            flag("declaration_only", pid)
        if kind in ("runtime_guard", "property_test", "bugfix_diff") and _BARE_PAIR.match(text):
            flag("relation_dropped", pid)
        if (repo_id, text) in seen_in_repo:
            flag("duplicate_within_repo", pid)
        seen_in_repo.add((repo_id, text))
        if (
            kind in ("runtime_guard", "sql_constraint", "bugfix_diff")
            and lang not in _NO_PATH_RULE_LANGS
            and is_unit_test_path(path)
        ):
            flag("test_path_guard", pid)
        if not sha or not re.fullmatch(r"[0-9a-f]{40}", sha):
            flag("missing_commit_sha", pid)
        if not is_permissive_license(lic):
            stripped_rows += 1
            if raw is not None or ctx is not None:
                flag("license_verbatim_text", pid)
            if not is_abstracted_shape(text):
                flag("license_identifier_leak", pid)

    for repo_id, count in per_repo.items():
        if total and count / total > MAX_REPO_SHARE:
            flag("repo_dominates_corpus", f"{repo_id} ({count}/{total})")
    for (repo_id,) in conn.execute(
        "SELECT r.repo_id FROM repos AS r ANTI JOIN mined_predicates AS mp USING (repo_id)"
    ).fetchall():
        flag("repo_without_predicates", repo_id)
    for lang, count in per_language.items():
        if count < MIN_ROWS_PER_LANGUAGE:
            flag("language_below_minimum", f"{lang} ({count})")

    # Tier-1 links. A quarantined cluster must never be linked. The share of members whose
    # names overlap the invariant's vocabulary is reported for information only: a correct
    # link can share few tokens (and a wrong one many), so it is not a pass/fail criterion.
    link_rows = conn.execute(
        """
        SELECT icl.invariant_id, icl.cluster_id, ic.structural_hint,
               ci.name, ci.summary, ci.when_to_use, ci.inductive_helpers
        FROM invariant_cluster_links AS icl
        JOIN invariant_clusters AS ic USING (cluster_id)
        JOIN canonical_invariants AS ci USING (invariant_id)
        ORDER BY 1, 2
        """
    ).fetchall()
    link_vocabulary_overlap: dict[str, float] = {}
    for inv_id, cid, hint, name, summary, when_to_use, helpers in link_rows:
        if hint == "Noise":
            flag("noise_cluster_linked", f"{inv_id} <- {cid}")
        vocab = _tokens(" ".join([name, summary, *(when_to_use or []), *(helpers or [])]))
        members = conn.execute(
            """
            SELECT mp.variable_names
            FROM cluster_memberships AS cm
            JOIN mined_predicates AS mp USING (predicate_id)
            WHERE cm.cluster_id = ?
            """,
            [cid],
        ).fetchall()
        if not members:
            flag("linked_cluster_empty", f"{inv_id} <- {cid}")
            continue
        hits = sum(1 for (names,) in members if vocab.intersection(names or []))
        link_vocabulary_overlap[f"{inv_id} <- {cid}"] = round(hits / len(members), 3)

    if labels is not None:
        _check_review(conn, labels, flag)

    distinct = conn.execute(
        "SELECT COUNT(DISTINCT normalized_expr) FROM mined_predicates"
    ).fetchone()
    return {
        "predicates": total,
        "distinct_normalized": int(distinct[0]) if distinct else 0,
        "repos": len(per_repo),
        "license_stripped_rows": stripped_rows,
        "by_language": dict(sorted(per_language.items(), key=lambda kv: (-kv[1], kv[0]))),
        "links_checked": len(link_rows),
        "link_vocabulary_overlap": link_vocabulary_overlap,
        "reviewed_clusters": None if labels is None else len(labels),
        "violations": {rule: sorted(items) for rule, items in sorted(violations.items())},
    }


def _check_review(conn: duckdb.DuckDBPyConnection, labels: list[dict[str, Any]], flag: Any) -> None:
    """Compare the database with the reviewed label file (`data/curation/cluster_labels.json`)."""
    by_id = {str(e.get("cluster_id")): e for e in labels if isinstance(e, dict)}
    clusters = conn.execute(
        """
        SELECT ic.cluster_id, ic.label, ic.structural_hint,
               (SELECT COUNT(DISTINCT COALESCE(mp.raw_expression, mp.normalized_expr))
                  FROM cluster_memberships AS cm JOIN mined_predicates AS mp USING (predicate_id)
                 WHERE cm.cluster_id = ic.cluster_id) AS distinct_exprs
        FROM invariant_clusters AS ic ORDER BY 1
        """
    ).fetchall()
    known = set()
    for cid, label, hint, distinct_exprs in clusters:
        known.add(cid)
        entry = by_id.get(cid)
        if entry is None:
            flag("cluster_without_review", cid)
            continue
        expected_hint = "Noise" if entry.get("is_noise") else entry.get("structural_hint")
        if label != str(entry.get("label", ""))[:120] or hint != expected_hint:
            flag("label_differs_from_review", cid)
        reviewed = int(entry.get("reviewed_samples") or 0)
        if reviewed < min(REVIEW_SAMPLE_TARGET, int(distinct_exprs or 0)):
            flag("too_few_reviewed_samples", f"{cid} ({reviewed})")
    for cid in sorted(set(by_id) - known):
        flag("review_for_unknown_cluster", cid)

    stored = {
        (inv, cid)
        for inv, cid in conn.execute(
            "SELECT invariant_id, cluster_id FROM invariant_cluster_links"
        ).fetchall()
    }
    reviewed_links = set()
    for cid, entry in by_id.items():
        inv = entry.get("canonical_invariant_id")
        if not inv or entry.get("is_noise"):
            continue
        reviewed_links.add((inv, cid))
        reviewed = int(entry.get("reviewed_samples") or 0)
        supporting = int(entry.get("supporting_samples") or 0)
        if not reviewed or supporting / reviewed < MIN_LINK_SUPPORT:
            flag("link_below_review_threshold", f"{inv} <- {cid} ({supporting}/{reviewed})")
        if not str(entry.get("rationale", "")).strip():
            flag("link_without_rationale", f"{inv} <- {cid}")
    for inv, cid in sorted(stored ^ reviewed_links):
        flag("link_differs_from_review", f"{inv} <- {cid}")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description="Data-quality and license-policy gate.")
    parser.add_argument("--data-dir", default=str(root / "data"))
    parser.add_argument("--check", action="store_true", help="Exit non-zero on any violation.")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    labels_path = data_dir / "curation" / "cluster_labels.json"
    labels = load_label_entries(labels_path) if labels_path.is_file() else None
    conn = rebuild_db(":memory:", data_dir=data_dir)
    try:
        report = compute_quality(conn, labels)
        if labels is None and report["links_checked"]:
            report["violations"].setdefault("links_without_review_file", []).append(
                str(labels_path)
            )
    finally:
        conn.close()
    summary = dict(report)
    summary["violations"] = {
        rule: {"count": len(items), "examples": items[:5]}
        for rule, items in report["violations"].items()
    }
    summary.pop("link_vocabulary_overlap")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if args.check and report["violations"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
