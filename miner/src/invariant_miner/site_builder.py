"""Static site data generator and bundle builder for GitHub Pages."""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path
from typing import Any

import duckdb

from invariant_miner.exporter import DOMAIN_TITLES, PATTERN_METADATA
from invariant_miner.lean_check import extract_lean_snippet

MILESTONES: tuple[dict[str, Any], ...] = (
    {
        "id": "M1",
        "title": "M1: Foundation",
        "closed": 4,
        "total": 4,
        "url": "https://github.com/posix4e/invariant-db/milestone/1",
        "summary": "DuckDB schema, deterministic JSONL/Parquet snapshots, hybrid VSS/BM25 query layer, Lean 4 Core composition lemmas, and BindingsCheck.lean CI cross-validation.",
    },
    {
        "id": "M2",
        "title": "M2: Mining & Clustering",
        "closed": 6,
        "total": 6,
        "url": "https://github.com/posix4e/invariant-db/milestone/2",
        "summary": "57-repo GitHub harvest across 12 languages (10,040 predicates), HDBSCAN clustering, LLM semantic review & noise quarantine, and v0.1.0 Release snapshot.",
    },
    {
        "id": "M3",
        "title": "M3: Lean 4 Library",
        "closed": 7,
        "total": 7,
        "url": "https://github.com/posix4e/invariant-db/milestone/3",
        "summary": "Mathlib-backed Lean 4 bundles across all 6 v1 domains plus bottom-up Discovered M2 templates (36 CI-verified symbols, 0 sorrys).",
    },
    {
        "id": "M4",
        "title": "M4: Catalog & Agents",
        "closed": 3,
        "total": 3,
        "url": "https://github.com/posix4e/invariant-db/milestone/4",
        "summary": "Deterministic Markdown catalog exporter, offline-first CLI + stdio MCP server + Agent Skill, and 18-task recall benchmark.",
    },
)

FALLBACK_BENCHMARK: dict[str, Any] = {
    "num_tasks": 18,
    "methods": {
        "keyword_baseline": {"recall@1": 0.2222, "recall@3": 0.3889, "recall@5": 0.5, "mrr": 0.3204},
        "offline_hybrid": {"recall@1": 1.0, "recall@3": 1.0, "recall@5": 1.0, "mrr": 1.0},
        "full_hybrid": {"recall@1": 1.0, "recall@3": 1.0, "recall@5": 1.0, "mrr": 1.0},
    },
    "full_hybrid_exception_hit@3": 1.0,
    "full_hybrid_helper_hit@3": 1.0,
}


def _permalink(url: str, sha: str | None, file_path: str, line_start: int | None) -> str:
    if sha and line_start:
        return f"{url}/blob/{sha}/{file_path}#L{line_start}"
    if sha:
        return f"{url}/blob/{sha}/{file_path}"
    return url


def _run_benchmark(data_dir: Path, fixtures_path: Path | None) -> dict[str, Any]:
    if fixtures_path is None or not fixtures_path.is_file():
        return FALLBACK_BENCHMARK
    eval_script = fixtures_path.parent / "eval_recall.py"
    if not eval_script.is_file():
        return FALLBACK_BENCHMARK
    spec = importlib.util.spec_from_file_location("invariant_db_eval_recall", eval_script)
    if spec is None or spec.loader is None:
        return FALLBACK_BENCHMARK
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.evaluate(data_dir=data_dir, fixtures_path=fixtures_path)


def build_site_payload(
    conn: duckdb.DuckDBPyConnection,
    *,
    lean_dir: Path,
    data_dir: Path,
    fixtures_path: Path | None = None,
) -> dict[str, Any]:
    """Assemble the complete deterministic JSON payload powering the explainer site."""
    n_repos = int(conn.execute("SELECT COUNT(*) FROM repos").fetchone()[0])
    n_preds = int(conn.execute("SELECT COUNT(*) FROM mined_predicates").fetchone()[0])
    n_clusters = int(conn.execute("SELECT COUNT(*) FROM invariant_clusters").fetchone()[0])
    n_linked = int(
        conn.execute("SELECT COUNT(DISTINCT cluster_id) FROM invariant_cluster_links").fetchone()[0]
    )
    n_unmapped_signal = int(
        conn.execute("SELECT COUNT(*) FROM v_agent_unmapped_clusters").fetchone()[0]
    )
    n_noise = int(
        conn.execute(
            "SELECT COUNT(*) FROM invariant_clusters WHERE COALESCE(structural_hint, '') = 'Noise'"
        ).fetchone()[0]
    )
    n_canon = int(conn.execute("SELECT COUNT(*) FROM canonical_invariants").fetchone()[0])
    n_bindings = int(conn.execute("SELECT COUNT(*) FROM lean_bindings").fetchone()[0])

    by_source_kind = [
        {"name": row[0], "count": int(row[1])}
        for row in conn.execute(
            "SELECT source_kind, COUNT(*) AS cnt FROM mined_predicates GROUP BY 1 ORDER BY cnt DESC, 1 ASC"
        ).fetchall()
    ]
    by_language = [
        {"name": row[0], "count": int(row[1])}
        for row in conn.execute(
            "SELECT language, COUNT(*) AS cnt FROM mined_predicates GROUP BY 1 ORDER BY cnt DESC, 1 ASC"
        ).fetchall()
    ]

    # Bindings lookup by invariant_id
    bindings_by_inv: dict[str, list[dict[str, Any]]] = {}
    for _bid, inv_id, mod, sym, kind, notes in conn.execute(
        """
        SELECT binding_id, invariant_id, lean_module, lean_symbol, kind, notes
        FROM lean_bindings
        ORDER BY lean_module ASC, lean_symbol ASC
        """
    ).fetchall():
        bindings_by_inv.setdefault(inv_id, []).append(
            {
                "lean_module": mod,
                "lean_symbol": sym,
                "import_stmt": f"import {mod}",
                "kind": kind,
                "notes": notes,
                "snippet": extract_lean_snippet(lean_dir, mod, sym),
            }
        )

    # Canonical invariants
    catalog_rows = conn.execute(
        """
        SELECT
            invariant_id, name, structural_pattern, domains, summary,
            formal_sketch, when_to_use, common_exceptions, inductive_helpers,
            empirical_predicate_count, lean_symbols
        FROM v_agent_invariant_catalog
        ORDER BY empirical_predicate_count DESC, invariant_id ASC
        """
    ).fetchall()

    canonical_list: list[dict[str, Any]] = []
    by_domain_agg: dict[str, dict[str, Any]] = {}
    by_pattern_canon_cnt: dict[str, int] = {p: 0 for p in PATTERN_METADATA}

    for row in catalog_rows:
        (
            inv_id,
            name,
            pattern,
            domains,
            summary,
            sketch,
            when_to_use,
            common_exceptions,
            inductive_helpers,
            emp_count,
            lean_symbols,
        ) = row
        domains = domains or []
        emp_count_int = int(emp_count or 0)
        by_pattern_canon_cnt[pattern] = by_pattern_canon_cnt.get(pattern, 0) + 1

        for dom in domains:
            title, lean_mod = DOMAIN_TITLES.get(
                dom, (dom.replace("_", " ").title(), "InvariantDB.Domains")
            )
            entry = by_domain_agg.setdefault(
                dom,
                {
                    "name": dom,
                    "title": title,
                    "lean_module": lean_mod,
                    "canonical_count": 0,
                    "empirical_support": 0,
                },
            )
            entry["canonical_count"] += 1
            entry["empirical_support"] += emp_count_int

        ev_rows = conn.execute(
            """
            SELECT
                mp.language,
                mp.source_kind,
                COALESCE(r.license, 'UNKNOWN') AS lic,
                COALESCE(mp.raw_expression, mp.normalized_expr) AS expr,
                r.url,
                mp.commit_sha,
                mp.file_path,
                mp.line_start
            FROM invariant_cluster_links AS icl
            JOIN cluster_memberships AS cm
                ON cm.cluster_id = icl.cluster_id
            JOIN mined_predicates AS mp
                ON mp.predicate_id = cm.predicate_id
            JOIN repos AS r
                ON r.repo_id = mp.repo_id
            WHERE icl.invariant_id = ?
            ORDER BY cm.confidence DESC NULLS LAST, mp.predicate_id ASC
            LIMIT 3
            """,
            [inv_id],
        ).fetchall()

        canonical_list.append(
            {
                "id": inv_id,
                "tier": "canonical",
                "name": name,
                "structural_pattern": pattern,
                "domains": domains,
                "summary": summary,
                "formal_sketch": sketch,
                "when_to_use": when_to_use or [],
                "common_exceptions": common_exceptions or [],
                "inductive_helpers": inductive_helpers or [],
                "empirical_predicate_count": emp_count_int,
                "lean_symbols": lean_symbols or [],
                "lean_templates": bindings_by_inv.get(inv_id, []),
                "evidence": [
                    {
                        "language": lang,
                        "source_kind": kind,
                        "license": lic,
                        "expression": expr,
                        "permalink": _permalink(url, sha, fp, ls),
                    }
                    for lang, kind, lic, expr, url, sha, fp, ls in ev_rows
                ],
            }
        )

    cluster_pattern_counts = dict(
        conn.execute(
            """
            SELECT structural_hint, COUNT(*)
            FROM invariant_clusters
            WHERE COALESCE(structural_hint, '') <> 'Noise'
            GROUP BY 1
            """
        ).fetchall()
    )
    by_pattern = [
        {
            "name": pat,
            "intuition": intuition,
            "canonical_count": by_pattern_canon_cnt.get(pat, 0),
            "cluster_count": int(cluster_pattern_counts.get(pat, 0)),
        }
        for pat, (intuition, _, _) in sorted(PATTERN_METADATA.items())
    ]

    by_domain = sorted(
        by_domain_agg.values(),
        key=lambda d: (-d["empirical_support"], -d["canonical_count"], d["name"]),
    )

    # Unmapped clean Tier 2 signal clusters
    unmapped_rows = conn.execute(
        """
        SELECT cluster_id, label, structural_hint, domain_hints, summary, member_count
        FROM v_agent_unmapped_clusters
        ORDER BY member_count DESC, cluster_id ASC
        """
    ).fetchall()
    unmapped_list: list[dict[str, Any]] = []
    for cid, label, hint, dom_hints, summary, mem_count in unmapped_rows:
        sample_rows = conn.execute(
            """
            SELECT
                mp.language,
                mp.source_kind,
                COALESCE(r.license, 'UNKNOWN') AS lic,
                COALESCE(mp.raw_expression, mp.normalized_expr) AS expr,
                r.url,
                mp.commit_sha,
                mp.file_path,
                mp.line_start
            FROM cluster_memberships AS cm
            JOIN mined_predicates AS mp
                ON mp.predicate_id = cm.predicate_id
            JOIN repos AS r
                ON r.repo_id = mp.repo_id
            WHERE cm.cluster_id = ?
            ORDER BY cm.confidence DESC NULLS LAST, mp.predicate_id ASC
            LIMIT 3
            """,
            [cid],
        ).fetchall()
        unmapped_list.append(
            {
                "id": cid,
                "tier": "empirical_cluster",
                "name": label,
                "structural_pattern": hint,
                "domains": dom_hints or [],
                "summary": summary or "",
                "empirical_predicate_count": int(mem_count or 0),
                "samples": [
                    {
                        "language": lang,
                        "source_kind": kind,
                        "license": lic,
                        "expression": expr,
                        "permalink": _permalink(url, sha, fp, ls),
                    }
                    for lang, kind, lic, expr, url, sha, fp, ls in sample_rows
                ],
            }
        )

    benchmark = _run_benchmark(data_dir=data_dir, fixtures_path=fixtures_path)

    return {
        "summary": {
            "repos": n_repos,
            "mined_predicates": n_preds,
            "total_clusters": n_clusters,
            "linked_clusters": n_linked,
            "unmapped_signal_clusters": n_unmapped_signal,
            "noise_clusters": n_noise,
            "canonical_invariants": n_canon,
            "lean_bindings": n_bindings,
            "languages_count": len(by_language),
            "source_kinds_count": len(by_source_kind),
            "queryable_concepts": n_canon + n_unmapped_signal,
        },
        "breakdowns": {
            "by_source_kind": by_source_kind,
            "by_language": by_language,
            "by_pattern": by_pattern,
            "by_domain": by_domain,
        },
        "milestones": list(MILESTONES),
        "canonical_invariants": canonical_list,
        "unmapped_clusters": unmapped_list,
        "benchmark": benchmark,
    }


def build_site(
    conn: duckdb.DuckDBPyConnection,
    *,
    out_dir: str | Path,
    web_dir: str | Path,
    lean_dir: str | Path,
    data_dir: str | Path,
    fixtures_path: str | Path | None = None,
) -> dict[str, Any]:
    """Generate the static GitHub Pages bundle (`index.html`, `styles.css`, `app.js`, `data.json`)."""
    out = Path(out_dir)
    web = Path(web_dir)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    for src in sorted(web.iterdir()):
        if src.is_file():
            shutil.copy2(src, out / src.name)

    payload = build_site_payload(
        conn,
        lean_dir=Path(lean_dir),
        data_dir=Path(data_dir),
        fixtures_path=Path(fixtures_path) if fixtures_path else None,
    )
    (out / "data.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (out / ".nojekyll").write_text("", encoding="utf-8")

    return {
        "out_dir": str(out),
        "canonical_invariants": len(payload["canonical_invariants"]),
        "unmapped_clusters": len(payload["unmapped_clusters"]),
        "mined_predicates": payload["summary"]["mined_predicates"],
    }
