"""Cluster review utilities: dump random member samples and apply a reviewed label file.

Tier-1 links are created only from a reviewed label file (`data/curation/cluster_labels.json`).
The dump shows the reviewer a *random* sample of each cluster's members (seeded by the cluster
id, so it is reproducible) rather than the members closest to the centroid, which are the
least representative of a cluster's spread.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb

from invariant_miner.exporter import PATTERN_METADATA

NOISE_HINT = "Noise"
VALID_STRUCTURAL_HINTS = frozenset(PATTERN_METADATA) | {NOISE_HINT}
DEFAULT_REVIEW_SAMPLES = 15


def _seed_for(cluster_id: str, seed: int) -> int:
    digest = hashlib.sha256(f"{seed}:{cluster_id}".encode()).hexdigest()
    return int(digest[:12], 16)


def dump_clusters_for_review(
    conn: duckdb.DuckDBPyConnection,
    out_path: str | Path,
    max_samples: int = DEFAULT_REVIEW_SAMPLES,
    seed: int = 0,
) -> int:
    """Export every cluster with member statistics and a seeded random sample of members."""
    clusters = conn.execute(
        """
        SELECT cluster_id, member_count, label, structural_hint, domain_hints
        FROM invariant_clusters
        ORDER BY member_count DESC, cluster_id ASC
        """
    ).fetchall()

    members = conn.execute(
        """
        SELECT
            cm.cluster_id,
            mp.language,
            mp.source_kind,
            mp.variable_names,
            COALESCE(mp.raw_expression, mp.normalized_expr) AS expr_text,
            mp.repo_id,
            mp.file_path
        FROM cluster_memberships AS cm
        JOIN mined_predicates AS mp
            ON mp.predicate_id = cm.predicate_id
        ORDER BY cm.cluster_id ASC, mp.predicate_id ASC
        """
    ).fetchall()

    by_cluster: dict[str, list[tuple[str, str, list[str], str, str, str]]] = {}
    for cid, lang, kind, vnames, expr, repo_id, file_path in members:
        by_cluster.setdefault(cid, []).append(
            (lang, kind, vnames or [], expr or "", repo_id, file_path)
        )

    payload: list[dict[str, Any]] = []
    for cid, mem_count, cur_label, cur_hint, cur_domains in clusters:
        rows = by_cluster.get(cid, [])
        lang_counts = Counter(r[0] for r in rows)
        kind_counts = Counter(r[1] for r in rows)
        var_counts = Counter(v for r in rows for v in r[2])
        repo_counts = Counter(r[4] for r in rows)

        distinct: dict[str, tuple[str, str]] = {}
        for _, _, _, expr, repo_id, file_path in rows:
            snippet = " ".join(expr.split())[:200]
            if snippet and snippet not in distinct:
                distinct[snippet] = (repo_id, file_path)
        keys = sorted(distinct)
        random.Random(_seed_for(cid, seed)).shuffle(keys)
        chosen = sorted(keys[:max_samples])

        payload.append(
            {
                "cluster_id": cid,
                "member_count": int(mem_count or 0),
                "distinct_expressions": len(distinct),
                "current_label": cur_label,
                "current_structural_hint": cur_hint,
                "current_domain_hints": cur_domains or [],
                "languages": [k for k, _ in lang_counts.most_common(3)],
                "source_kinds": [k for k, _ in kind_counts.most_common(3)],
                "repo_count": len(repo_counts),
                "top_repos": [f"{k} ({n})" for k, n in repo_counts.most_common(3)],
                "top_vars": [k for k, _ in var_counts.most_common(8)],
                "samples": chosen,
                "sample_sources": [
                    f"{distinct[s][0]}:{distinct[s][1].rsplit('/', 1)[-1]}" for s in chosen
                ],
            }
        )

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(payload)


def load_label_entries(labels_path: str | Path) -> list[dict[str, Any]]:
    """Read a label file (list of entries, or `{cluster_id: entry}`) into a list of dicts."""
    raw = json.loads(Path(labels_path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("clusters"), list):
        raw = raw["clusters"]
    if isinstance(raw, dict):
        entries: list[Any] = [
            {"cluster_id": cid, **val}
            if isinstance(val, dict)
            else {"cluster_id": cid, "_bad": val}
            for cid, val in raw.items()
        ]
    elif isinstance(raw, list):
        entries = list(raw)
    else:
        msg = "label file must be a JSON list of entries or an object keyed by cluster_id"
        raise ValueError(msg)  # noqa: TRY004 - callers treat every bad label file as ValueError
    return entries


def validate_label_entries(
    entries: list[dict[str, Any]],
    *,
    known_clusters: set[str],
    known_invariants: set[str],
    require_full_coverage: bool = False,
) -> list[str]:
    """Return every problem with a label file; an empty list means it is safe to apply."""
    problems: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(entries):
        if not isinstance(item, dict) or "_bad" in item:
            problems.append(f"entry {idx}: not an object")
            continue
        cid = item.get("cluster_id")
        if not isinstance(cid, str) or not cid:
            problems.append(f"entry {idx}: missing cluster_id")
            continue
        if cid in seen:
            problems.append(f"{cid}: listed more than once")
        seen.add(cid)
        if cid not in known_clusters:
            problems.append(f"{cid}: no such cluster")
        if not str(item.get("label", "")).strip():
            problems.append(f"{cid}: empty label")
        is_noise = bool(item.get("is_noise", False))
        hint = item.get("structural_hint")
        canon = item.get("canonical_invariant_id")
        if is_noise:
            if hint not in (None, NOISE_HINT):
                problems.append(f"{cid}: is_noise with structural_hint {hint!r}")
            if canon:
                problems.append(f"{cid}: a noise cluster cannot be linked to {canon}")
        else:
            if hint not in VALID_STRUCTURAL_HINTS or hint == NOISE_HINT:
                problems.append(
                    f"{cid}: structural_hint {hint!r} is not one of "
                    f"{sorted(VALID_STRUCTURAL_HINTS - {NOISE_HINT})}"
                )
            if canon is not None and canon not in known_invariants:
                problems.append(f"{cid}: unknown canonical_invariant_id {canon!r}")
            if canon and not str(item.get("rationale", "")).strip():
                problems.append(f"{cid}: a link to {canon} needs a rationale")
        domains = item.get("domain_hints")
        if domains is not None and not (
            isinstance(domains, list) and all(isinstance(d, str) for d in domains)
        ):
            problems.append(f"{cid}: domain_hints must be a list of strings")
    if require_full_coverage:
        for cid in sorted(known_clusters - seen):
            problems.append(f"{cid}: cluster has no entry in the label file")
    return problems


def apply_cluster_labels(
    conn: duckdb.DuckDBPyConnection,
    labels_path: str | Path,
    *,
    require_full_coverage: bool = False,
) -> dict[str, int]:
    """Apply reviewed labels, noise tags and canonical links into DuckDB.

    The file is validated first; any problem raises `ValueError` and nothing is changed.
    """
    entries = load_label_entries(labels_path)
    if not entries:
        return {"updated": 0, "noise_tagged": 0, "linked": 0, "unmapped_signal": 0}

    valid_canon = {
        r[0] for r in conn.execute("SELECT invariant_id FROM canonical_invariants").fetchall()
    }
    existing_clusters = {
        r[0] for r in conn.execute("SELECT cluster_id FROM invariant_clusters").fetchall()
    }
    problems = validate_label_entries(
        entries,
        known_clusters=existing_clusters,
        known_invariants=valid_canon,
        require_full_coverage=require_full_coverage,
    )
    if problems:
        shown = "; ".join(problems[:20])
        more = f" (+{len(problems) - 20} more)" if len(problems) > 20 else ""
        raise ValueError(f"invalid label file: {shown}{more}")

    # Backup child FK tables so DuckDB allows UPDATE on invariant_clusters
    memberships_backup = conn.execute("SELECT * FROM cluster_memberships").fetchall()
    links_rows = conn.execute(
        "SELECT invariant_id, cluster_id, support_notes FROM invariant_cluster_links"
    ).fetchall()
    links_by_cluster: dict[str, tuple[str, str, str]] = {
        cid: (inv_id, cid, notes or "") for inv_id, cid, notes in links_rows
    }

    conn.execute("DELETE FROM cluster_memberships")
    conn.execute("DELETE FROM invariant_cluster_links")

    conn.execute(
        """
        CREATE TEMP TABLE IF NOT EXISTS _tmp_cluster_labels (
            cluster_id VARCHAR PRIMARY KEY,
            label VARCHAR,
            summary VARCHAR,
            structural_hint VARCHAR,
            domain_hints VARCHAR[]
        )
        """
    )
    conn.execute("DELETE FROM _tmp_cluster_labels")

    stage_rows: list[tuple[str, str, str, str, list[str]]] = []
    noise_tagged = 0
    linked = 0
    unmapped_signal = 0

    for item in entries:
        cid = item["cluster_id"]
        is_noise = bool(item.get("is_noise", False))
        label = str(item.get("label", ""))[:120]
        summary = str(item.get("summary", ""))
        if is_noise:
            hint = NOISE_HINT
            domains = ["noise"]
            noise_tagged += 1
            links_by_cluster.pop(cid, None)
        else:
            hint = str(item["structural_hint"])
            domains = [str(d) for d in (item.get("domain_hints") or ["general"])]
            canon_id = item.get("canonical_invariant_id")
            if canon_id:
                links_by_cluster[cid] = (canon_id, cid, str(item.get("rationale", "")).strip())
                linked += 1
            else:
                links_by_cluster.pop(cid, None)
                unmapped_signal += 1

        stage_rows.append((cid, label, summary, hint, domains))

    if stage_rows:
        conn.executemany(
            "INSERT INTO _tmp_cluster_labels VALUES (?, ?, ?, ?, ?)",
            stage_rows,
        )
        conn.execute(
            """
            UPDATE invariant_clusters AS ic
            SET label = t.label,
                summary = t.summary,
                structural_hint = t.structural_hint,
                domain_hints = t.domain_hints
            FROM _tmp_cluster_labels AS t
            WHERE ic.cluster_id = t.cluster_id
            """
        )

    if memberships_backup:
        conn.executemany(
            "INSERT INTO cluster_memberships VALUES (?, ?, ?)",
            memberships_backup,
        )
    if links_by_cluster:
        conn.executemany(
            "INSERT INTO invariant_cluster_links (invariant_id, cluster_id, support_notes) VALUES (?, ?, ?)",
            sorted(links_by_cluster.values(), key=lambda x: (x[0], x[1])),
        )

    return {
        "updated": len(stage_rows),
        "noise_tagged": noise_tagged,
        "linked": linked,
        "unmapped_signal": unmapped_signal,
    }
