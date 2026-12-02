"""Agent-in-the-loop cluster review utilities: dump samples and apply LLM labels."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb


def dump_clusters_for_review(
    conn: duckdb.DuckDBPyConnection,
    out_path: str | Path,
    max_samples: int = 5,
) -> int:
    """Export every empirical cluster with member stats, top vars, and representative samples."""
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
            cm.confidence
        FROM cluster_memberships AS cm
        JOIN mined_predicates AS mp
            ON mp.predicate_id = cm.predicate_id
        ORDER BY cm.cluster_id ASC, cm.confidence DESC NULLS LAST, mp.predicate_id ASC
        """
    ).fetchall()

    by_cluster: dict[str, list[tuple[str, str, list[str], str]]] = {}
    for cid, lang, kind, vnames, expr, _ in members:
        by_cluster.setdefault(cid, []).append((lang, kind, vnames or [], expr or ""))

    payload: list[dict[str, Any]] = []
    for cid, mem_count, cur_label, cur_hint, cur_domains in clusters:
        rows = by_cluster.get(cid, [])
        lang_counts = Counter(r[0] for r in rows)
        kind_counts = Counter(r[1] for r in rows)
        var_counts = Counter(v for r in rows for v in r[2])

        samples: list[str] = []
        seen_samples: set[str] = set()
        for _, _, _, expr in rows:
            snippet = " ".join(expr.split())[:160]
            if snippet and snippet not in seen_samples:
                seen_samples.add(snippet)
                samples.append(snippet)
                if len(samples) >= max_samples:
                    break

        payload.append(
            {
                "cluster_id": cid,
                "member_count": int(mem_count or 0),
                "current_label": cur_label,
                "current_structural_hint": cur_hint,
                "current_domain_hints": cur_domains or [],
                "languages": [k for k, _ in lang_counts.most_common(3)],
                "source_kinds": [k for k, _ in kind_counts.most_common(3)],
                "top_vars": [k for k, _ in var_counts.most_common(8)],
                "samples": samples,
            }
        )

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(payload)


def apply_cluster_labels(
    conn: duckdb.DuckDBPyConnection,
    labels_path: str | Path,
) -> dict[str, int]:
    """Apply LLM-curated labels, summaries, noise tags, and canonical links into DuckDB."""
    raw = json.loads(Path(labels_path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        entries = [
            {"cluster_id": cid, **val} if isinstance(val, dict) else {"cluster_id": cid}
            for cid, val in raw.items()
        ]
    else:
        entries = list(raw)

    if not entries:
        return {"updated": 0, "noise_tagged": 0, "linked": 0, "unmapped_signal": 0}

    valid_canon_rows = conn.execute("SELECT invariant_id FROM canonical_invariants").fetchall()
    valid_canon = {r[0] for r in valid_canon_rows}
    existing_clusters = {
        r[0] for r in conn.execute("SELECT cluster_id FROM invariant_clusters").fetchall()
    }

    # Backup child FK tables so DuckDB allows UPDATE on invariant_clusters
    memberships_backup = conn.execute("SELECT * FROM cluster_memberships").fetchall()
    links_rows = conn.execute("SELECT invariant_id, cluster_id, support_notes FROM invariant_cluster_links").fetchall()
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
        if cid not in existing_clusters:
            continue
        is_noise = bool(item.get("is_noise", False))
        label = str(item.get("label", ""))[:120]
        summary = str(item.get("summary", ""))
        if is_noise:
            hint = "Noise"
            domains = ["noise"]
            noise_tagged += 1
            links_by_cluster.pop(cid, None)
        else:
            hint = str(item.get("structural_hint", "Bounded"))
            domains = [str(d) for d in (item.get("domain_hints") or ["general"])]
            canon_id = item.get("canonical_invariant_id")
            if canon_id and canon_id in valid_canon:
                links_by_cluster[cid] = (
                    canon_id,
                    cid,
                    "LLM-synthesized semantic alignment",
                )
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
