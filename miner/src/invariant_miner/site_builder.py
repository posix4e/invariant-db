"""Static site data generator and bundle builder for GitHub Pages.

Everything the page shows that depends on the data (counts, benchmark numbers, the
terminal demo, the `sorry` count) is computed here at build time and written to
`data.json`. Nothing of that kind is hard-coded in this module or in `web/`.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

import duckdb

from invariant_miner.exporter import DOMAIN_TITLES, PATTERN_METADATA
from invariant_miner.lean_check import extract_lean_snippet
from invariant_miner.query import suggest_invariants
from invariant_miner.sampler import is_permissive_license

REPO_URL = "https://github.com/posix4e/invariant-db"

# Roadmap milestones: titles and links only. Progress lives on GitHub; the site does not
# restate issue counts or completion status.
MILESTONES: tuple[dict[str, str], ...] = (
    {
        "id": "M1",
        "title": "M1: Foundation",
        "url": f"{REPO_URL}/milestone/1",
        "summary": "DuckDB schema, deterministic JSONL/Parquet snapshots, the query layer, "
        "and the Lean 4 core library with a generated bindings check.",
    },
    {
        "id": "M2",
        "title": "M2: Mining & Clustering",
        "url": f"{REPO_URL}/milestone/2",
        "summary": "Harvesting predicates from open-source repositories, clustering them, "
        "and reviewing the clusters.",
    },
    {
        "id": "M3",
        "title": "M3: Lean 4 Library",
        "url": f"{REPO_URL}/milestone/3",
        "summary": "Mathlib-backed Lean 4 definitions and lemmas for each domain.",
    },
    {
        "id": "M4",
        "title": "M4: Catalog & Agents",
        "url": f"{REPO_URL}/milestone/4",
        "summary": "Markdown catalog exporter, offline CLI, stdio MCP server, agent skill, "
        "and the retrieval benchmark.",
    },
    {
        "id": "M5",
        "title": "M5: Audit Remediation",
        "url": f"{REPO_URL}/milestone/5",
        "summary": "Fixes for the findings of the independent audit.",
    },
)

# Snippet for the hero demo. The output shown on the page is whatever the ranker returns
# for it at build time.
DEMO_SNIPPET = (
    "function transfer(address to, uint256 amount) external { "
    "require(balances[msg.sender] >= amount); "
    "balances[msg.sender] -= amount; balances[to] += amount; }"
)
DEMO_LIMIT = 3
EVIDENCE_PER_ITEM = 3
EVIDENCE_CANDIDATES = 60
TOP_UNMAPPED = 6

_GITHUB_REPO_RE = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+$", re.ASCII)
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_SORRY_RE = re.compile(r"(?<![\w.'])sorry(?![\w'])")


def safe_permalink(
    url: str | None,
    sha: str | None,
    file_path: str | None,
    line_start: int | None,
) -> str | None:
    """Build a GitHub permalink, or return None when any part is not what we expect.

    The repository URL must be exactly `https://github.com/<owner>/<repo>`; the path is
    percent-encoded; a commit SHA that is not hexadecimal degrades to the repository link.
    """
    if not isinstance(url, str) or not _GITHUB_REPO_RE.fullmatch(url):
        return None
    if {".", ".."}.intersection(url.split("/")[3:]):
        return None
    if not isinstance(sha, str) or not _COMMIT_SHA_RE.fullmatch(sha):
        return url
    if not isinstance(file_path, str) or not file_path or file_path.startswith("/"):
        return url
    segments = file_path.split("/")
    if any(seg in {"", ".", ".."} for seg in segments) or "\\" in file_path:
        return url
    link = f"{url}/blob/{sha}/{quote(file_path, safe='/')}"
    if isinstance(line_start, int) and not isinstance(line_start, bool) and line_start > 0:
        link += f"#L{line_start}"
    return link


def _evidence_entries(rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    """Turn evidence rows into display entries: licence-gated and de-duplicated.

    An expression is reproduced only when the repository's licence is on the permissive
    allow-list. Otherwise the entry carries the permalink and `expression: null`.
    Identical expressions (and repeated links) are shown once.
    """
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for lang, kind, lic, expr, url, sha, file_path, line_start in rows:
        permissive = is_permissive_license(lic)
        link = safe_permalink(url, sha, file_path, line_start)
        shown = " ".join(str(expr).split()) if (permissive and expr) else None
        key = ("expr", shown) if shown else ("link", link or "")
        if key in seen or (shown is None and link is None):
            continue
        seen.add(key)
        entries.append(
            {
                "language": lang,
                "source_kind": kind,
                "license": lic or "UNKNOWN",
                "reproduced": shown is not None,
                "expression": shown,
                "permalink": link,
            }
        )
        if len(entries) >= EVIDENCE_PER_ITEM:
            break
    return entries


def _strip_lean_comments(text: str) -> str:
    """Remove `--` line comments and (nested) `/- -/` block comments from Lean source."""
    out: list[str] = []
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        two = text[i : i + 2]
        if two == "/-":
            depth += 1
            i += 2
        elif depth and two == "-/":
            depth -= 1
            i += 2
        elif depth:
            i += 1
        elif two == "--":
            while i < n and text[i] != "\n":
                i += 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def lean_library_stats(lean_dir: Path) -> dict[str, Any]:
    """Scan the Lean sources: toolchain, file counts and `sorry` uses outside comments."""
    lean_dir = Path(lean_dir)
    toolchain_file = lean_dir / "lean-toolchain"
    toolchain = (
        toolchain_file.read_text(encoding="utf-8").strip() if toolchain_file.is_file() else None
    )
    sources = sorted(
        p
        for p in lean_dir.rglob("*.lean")
        if ".lake" not in p.parts and "lake-packages" not in p.parts and "Generated" not in p.parts
    )
    sorry_count = 0
    for path in sources:
        code = _strip_lean_comments(path.read_text(encoding="utf-8", errors="replace"))
        sorry_count += len(_SORRY_RE.findall(code))
    domain_dir = lean_dir / "InvariantDB" / "Domains"
    return {
        "toolchain": toolchain,
        "source_files": len(sources),
        "domain_modules": len(list(domain_dir.glob("*.lean"))) if domain_dir.is_dir() else 0,
        "sorry_count": sorry_count,
    }


def _run_benchmark(data_dir: Path, fixtures_path: Path | None) -> dict[str, Any] | None:
    """Run benchmarks/eval_recall.py next to the fixtures; None when it is not available."""
    if fixtures_path is None or not fixtures_path.is_file():
        return None
    eval_script = fixtures_path.parent / "eval_recall.py"
    if not eval_script.is_file():
        return None
    spec = importlib.util.spec_from_file_location("invariant_db_eval_recall", eval_script)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.evaluate(data_dir=data_dir, fixtures_path=fixtures_path)


def build_demo(conn: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """Run the hero demo query and keep the fields the page prints."""
    report = suggest_invariants(conn, DEMO_SNIPPET, limit=DEMO_LIMIT)
    return {
        "command": f"invariant-db query-by-code --limit {DEMO_LIMIT} --code '{DEMO_SNIPPET}'",
        "no_confident_match": report["no_confident_match"],
        "confidence_threshold": report["confidence_threshold"],
        "results": [
            {
                "tier": hit["tier"],
                "id": hit["id"],
                "name": hit["name"],
                "score": hit["score"],
                "confident": hit["confident"],
                "matched_terms": hit["matched_terms"],
                "common_exceptions": hit["common_exceptions"][:2],
                "lean_symbols": hit["lean_symbols"][:1],
            }
            for hit in report["results"]
        ],
    }


def build_site_payload(
    conn: duckdb.DuckDBPyConnection,
    *,
    lean_dir: Path,
    data_dir: Path,
    fixtures_path: Path | None = None,
) -> dict[str, Any]:
    """Assemble the complete deterministic JSON payload powering the explainer site."""

    def count(sql: str) -> int:
        return int(conn.execute(sql).fetchone()[0])

    n_repos = count("SELECT COUNT(*) FROM repos")
    n_preds = count("SELECT COUNT(*) FROM mined_predicates")
    n_clusters = count("SELECT COUNT(*) FROM invariant_clusters")
    n_linked = count("SELECT COUNT(DISTINCT cluster_id) FROM invariant_cluster_links")
    n_unmapped_signal = count("SELECT COUNT(*) FROM v_agent_unmapped_clusters")
    n_noise = count(
        "SELECT COUNT(*) FROM invariant_clusters WHERE COALESCE(structural_hint, '') = 'Noise'"
    )
    n_canon = count("SELECT COUNT(*) FROM canonical_invariants")
    n_bindings = count("SELECT COUNT(*) FROM lean_bindings")
    n_bindings_verified = count("SELECT COUNT(*) FROM lean_bindings WHERE verified_in_ci")

    by_source_kind = [
        {"name": row[0], "count": int(row[1])}
        for row in conn.execute(
            "SELECT source_kind, COUNT(*) AS cnt FROM mined_predicates "
            "GROUP BY 1 ORDER BY cnt DESC, 1 ASC"
        ).fetchall()
    ]
    by_language = [
        {"name": row[0], "count": int(row[1])}
        for row in conn.execute(
            "SELECT language, COUNT(*) AS cnt FROM mined_predicates "
            "GROUP BY 1 ORDER BY cnt DESC, 1 ASC"
        ).fetchall()
    ]

    # Bindings lookup by invariant_id
    bindings_by_inv: dict[str, list[dict[str, Any]]] = {}
    for inv_id, mod, sym, kind, notes in conn.execute(
        """
        SELECT invariant_id, lean_module, lean_symbol, kind, notes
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
            f"""
            SELECT
                mp.language,
                mp.source_kind,
                r.license,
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
            LIMIT {EVIDENCE_CANDIDATES}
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
                "evidence": _evidence_entries(ev_rows),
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

    # Unmapped Tier 2 signal clusters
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
            f"""
            SELECT
                mp.language,
                mp.source_kind,
                r.license,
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
            LIMIT {EVIDENCE_CANDIDATES}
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
                "samples": _evidence_entries(sample_rows),
            }
        )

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
            "lean_bindings_verified_in_ci": n_bindings_verified,
            "languages_count": len(by_language),
            "source_kinds_count": len(by_source_kind),
            "queryable_concepts": n_canon + n_unmapped_signal,
        },
        "lean": lean_library_stats(lean_dir),
        "breakdowns": {
            "by_source_kind": by_source_kind,
            "by_language": by_language,
            "by_pattern": by_pattern,
            "by_domain": by_domain,
        },
        "milestones": [dict(m) for m in MILESTONES],
        "top_unmapped_clusters": [
            {"id": c["id"], "name": c["name"], "count": c["empirical_predicate_count"]}
            for c in unmapped_list[:TOP_UNMAPPED]
        ],
        "demo": build_demo(conn),
        "canonical_invariants": canonical_list,
        "unmapped_clusters": unmapped_list,
        "benchmark": _run_benchmark(data_dir=data_dir, fixtures_path=fixtures_path),
    }


_BUNDLE_MARKERS = ("data.json", ".nojekyll", "index.html")


def build_site(
    conn: duckdb.DuckDBPyConnection,
    *,
    out_dir: str | Path,
    web_dir: str | Path,
    lean_dir: str | Path,
    data_dir: str | Path,
    fixtures_path: str | Path | None = None,
) -> dict[str, Any]:
    """Generate the static GitHub Pages bundle (`web/` assets plus `data.json`)."""
    out = Path(out_dir)
    web = Path(web_dir)
    if not web.is_dir():
        raise FileNotFoundError(f"web directory not found: {web}")
    if out.exists():
        # Refuse to wipe a directory that is not a previous bundle.
        if not out.is_dir():
            raise ValueError(f"output path is not a directory: {out}")
        leftover = any(out.iterdir())
        if leftover and not any((out / marker).exists() for marker in _BUNDLE_MARKERS):
            raise ValueError(
                f"refusing to replace {out}: it is not empty and is not a previous site bundle"
            )

    # Build the payload before touching the output directory, so a failure leaves it intact.
    payload = build_site_payload(
        conn,
        lean_dir=Path(lean_dir),
        data_dir=Path(data_dir),
        fixtures_path=Path(fixtures_path) if fixtures_path else None,
    )

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    for src in sorted(web.iterdir()):
        if src.is_file():
            shutil.copy2(src, out / src.name)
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
