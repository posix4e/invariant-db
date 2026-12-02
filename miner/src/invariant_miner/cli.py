"""Agent-friendly CLI for querying and managing invariant-db."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import duckdb

from invariant_miner.cluster_review import apply_cluster_labels, dump_clusters_for_review
from invariant_miner.db import init_db
from invariant_miner.exporter import export_catalog_clean, verify_catalog_up_to_date
from invariant_miner.lean_check import (
    check_canonical_coverage,
    extract_lean_snippet,
    generate_bindings_check,
)
from invariant_miner.query import extract_code_signals, hybrid_query
from invariant_miner.site_builder import build_site
from invariant_miner.snapshots import export_snapshots, rebuild_db


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _open_db(
    *,
    db_path: str | None,
    data_dir: Path,
    embeddings_dir: Path | None,
) -> duckdb.DuckDBPyConnection:
    if db_path and Path(db_path).is_file():
        return duckdb.connect(db_path, read_only=True)
    return rebuild_db(":memory:", data_dir=data_dir, embeddings_dir=embeddings_dir)


def _lookup_domain(conn: duckdb.DuckDBPyConnection, domain: str) -> dict[str, Any]:
    canon_rows = conn.execute(
        """
        SELECT invariant_id, name, structural_pattern, summary, formal_sketch,
               when_to_use, common_exceptions, inductive_helpers,
               empirical_predicate_count, lean_symbols
        FROM v_agent_invariant_catalog
        WHERE list_contains(domains, ?)
        ORDER BY empirical_predicate_count DESC, invariant_id ASC
        """,
        [domain],
    ).fetchall()
    cluster_rows = conn.execute(
        """
        SELECT cluster_id, label, structural_hint, member_count, summary
        FROM v_agent_unmapped_clusters
        WHERE list_contains(domain_hints, ?)
        ORDER BY member_count DESC, cluster_id ASC
        LIMIT 15
        """,
        [domain],
    ).fetchall()
    return {
        "domain": domain,
        "canonical_invariants": [
            {
                "invariant_id": r[0],
                "name": r[1],
                "structural_pattern": r[2],
                "summary": r[3],
                "formal_sketch": r[4],
                "when_to_use": r[5] or [],
                "common_exceptions": r[6] or [],
                "inductive_helpers": r[7] or [],
                "empirical_predicate_count": int(r[8] or 0),
                "lean_symbols": r[9] or [],
            }
            for r in canon_rows
        ],
        "unmapped_clusters": [
            {
                "cluster_id": r[0],
                "label": r[1],
                "structural_hint": r[2],
                "member_count": int(r[3] or 0),
                "summary": r[4],
            }
            for r in cluster_rows
        ],
    }


def _get_lean_template(
    conn: duckdb.DuckDBPyConnection,
    target: str,
    lean_root: Path,
) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT
            lb.binding_id,
            lb.invariant_id,
            lb.lean_module,
            lb.lean_symbol,
            lb.kind,
            lb.notes,
            ci.name,
            ci.summary,
            ci.inductive_helpers
        FROM lean_bindings AS lb
        JOIN canonical_invariants AS ci
            ON ci.invariant_id = lb.invariant_id
        WHERE lb.invariant_id = ?
           OR lb.lean_symbol = ?
           OR (lb.lean_module || '.' || lb.lean_symbol) = ?
        ORDER BY lb.lean_module, lb.lean_symbol
        """,
        [target, target, target],
    ).fetchall()
    templates = []
    for bid, inv_id, mod, sym, kind, notes, name, summary, helpers in rows:
        templates.append(
            {
                "binding_id": bid,
                "invariant_id": inv_id,
                "name": name,
                "lean_module": mod,
                "lean_symbol": sym,
                "import_stmt": f"import {mod}",
                "kind": kind,
                "notes": notes,
                "summary": summary,
                "inductive_helpers": helpers or [],
                "lean_snippet": extract_lean_snippet(lean_root, mod, sym),
            }
        )
    return {"query": target, "templates": templates}


def _list_exceptions(
    conn: duckdb.DuckDBPyConnection,
    *,
    domain: str | None = None,
    pattern: str | None = None,
) -> list[dict[str, Any]]:
    filters: list[str] = []
    params: list[Any] = []
    if domain:
        filters.append("list_contains(domains, ?)")
        params.append(domain)
    if pattern:
        filters.append("structural_pattern = ?")
        params.append(pattern)
    where = f"WHERE {' AND '.join(filters)}" if filters else ""
    rows = conn.execute(
        f"""
        SELECT invariant_id, name, structural_pattern, domains, common_exceptions
        FROM canonical_invariants
        {where}
        ORDER BY invariant_id ASC
        """,
        params,
    ).fetchall()
    return [
        {
            "invariant_id": r[0],
            "name": r[1],
            "structural_pattern": r[2],
            "domains": r[3] or [],
            "common_exceptions": r[4] or [],
        }
        for r in rows
    ]


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    root = _default_repo_root()
    json_parent = argparse.ArgumentParser(add_help=False)
    json_parent.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="Emit JSON output."
    )

    parser = argparse.ArgumentParser(prog="invariant-db", description="Query and manage invariant-db.")
    parser.add_argument("--db", default=None, help="Optional existing .duckdb file path.")
    parser.add_argument("--data-dir", default=str(root / "data"), help="Path to git-tracked data/.")
    parser.add_argument("--embeddings-dir", default=None, help="Optional release embeddings dir.")
    parser.add_argument("--lean-dir", default=str(root / "lean"), help="Path to Lean 4 library root.")
    parser.add_argument("--json", action="store_true", default=False, help="Emit JSON output.")

    sub = parser.add_subparsers(dest="command", required=True)

    q = sub.add_parser(
        "query-by-code", parents=[json_parent], help="Suggest invariants from code, SQL, or signatures."
    )
    q.add_argument("--code", default=None, help="Inline code/SQL/text snippet.")
    q.add_argument("--file", default=None, help="Read snippet from file path.")
    q.add_argument("--domain", default=None, help="Optional domain filter.")
    q.add_argument("--pattern", default=None, help="Optional structural pattern filter.")
    q.add_argument("--limit", type=int, default=8, help="Maximum hits to return.")
    q.add_argument("--no-clusters", action="store_true", help="Exclude unmapped Tier 2 clusters.")

    ld = sub.add_parser(
        "lookup-domain", parents=[json_parent], help="List invariants and clusters for a domain."
    )
    ld.add_argument("domain", help="Domain slug (e.g. ledger, auth, workflow, allocation, consensus, storage).")

    lt = sub.add_parser(
        "get-lean-template", parents=[json_parent], help="Retrieve Lean 4 template & module import."
    )
    lt.add_argument("target", help="Canonical invariant_id or Lean symbol name.")

    le = sub.add_parser(
        "list-exceptions", parents=[json_parent], help="List common exceptions for invariants."
    )
    le.add_argument("--domain", default=None, help="Optional domain filter.")
    le.add_argument("--pattern", default=None, help="Optional structural pattern filter.")

    rb = sub.add_parser(
        "rebuild-db", parents=[json_parent], help="Rebuild a DuckDB file from data/ snapshots."
    )
    rb.add_argument("out_db", help="Output .duckdb file path.")

    es = sub.add_parser(
        "export-snapshots", parents=[json_parent], help="Export DuckDB tables to data/ snapshots."
    )
    es.add_argument("source_db", help="Source .duckdb file path.")

    ec = sub.add_parser(
        "export-catalog", parents=[json_parent], help="Render or verify Markdown catalog under catalog/."
    )
    ec.add_argument("--catalog-dir", default=str(root / "catalog"), help="Target catalog/ directory.")
    ec.add_argument("--check", action="store_true", help="Fail if catalog/ is out of date.")

    cl = sub.add_parser(
        "check-lean", parents=[json_parent], help="Generate Lean BindingsCheck.lean from data/canonical/."
    )
    cl.add_argument(
        "--out",
        default=str(root / "lean" / "InvariantDB" / "Generated" / "BindingsCheck.lean"),
        help="Output Lean file path.",
    )

    dc = sub.add_parser(
        "dump-clusters", parents=[json_parent], help="Dump empirical clusters with samples for LLM review."
    )
    dc.add_argument("--out", required=True, help="Output JSON file path.")
    dc.add_argument("--max-samples", type=int, default=5, help="Representative samples per cluster.")

    ac = sub.add_parser(
        "apply-cluster-labels",
        parents=[json_parent],
        help="Apply LLM-reviewed cluster labels/links and re-export data/ snapshots.",
    )
    ac.add_argument("labels_json", help="Path to LLM-curated cluster labels JSON.")

    bs = sub.add_parser(
        "build-site",
        parents=[json_parent],
        help="Build static GitHub Pages bundle with deterministic DuckDB data.json.",
    )
    bs.add_argument("--out", default=str(root / "_site"), help="Output directory for site bundle.")
    bs.add_argument("--web-dir", default=str(root / "web"), help="Static frontend source directory.")
    bs.add_argument(
        "--fixtures",
        default=str(root / "benchmarks" / "fixtures.json"),
        help="Optional recall benchmark fixtures path.",
    )

    sub.add_parser("mcp", parents=[json_parent], help="Run JSON-RPC 2.0 stdio MCP server.")
    return parser


def _emit(payload: Any, as_json: bool) -> None:
    if as_json or isinstance(payload, dict):
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(payload)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    emb_dir = Path(args.embeddings_dir) if args.embeddings_dir else None
    lean_dir = Path(args.lean_dir)

    if args.command == "mcp":
        from invariant_miner.mcp_server import serve_stdio

        serve_stdio(db_path=args.db, data_dir=data_dir, embeddings_dir=emb_dir, lean_dir=lean_dir)
        return 0

    if args.command == "rebuild-db":
        conn = rebuild_db(args.out_db, data_dir=data_dir, embeddings_dir=emb_dir)
        conn.close()
        _emit({"status": "ok", "db": args.out_db}, args.json)
        return 0

    if args.command == "export-snapshots":
        conn = duckdb.connect(args.source_db, read_only=True)
        try:
            outputs = export_snapshots(conn, data_dir=data_dir, embeddings_dir=emb_dir)
        finally:
            conn.close()
        _emit({k: str(v) for k, v in outputs.items()}, args.json)
        return 0

    conn = _open_db(db_path=args.db, data_dir=data_dir, embeddings_dir=emb_dir)
    try:
        if args.command == "query-by-code":
            if args.file:
                text = Path(args.file).read_text(encoding="utf-8")
            elif args.code is not None:
                text = args.code
            elif not sys.stdin.isatty():
                text = sys.stdin.read()
            else:
                parser.error("Provide --code, --file, or stdin for query-by-code")
            signals = extract_code_signals(text)
            hits = hybrid_query(
                conn,
                text,
                domain=args.domain,
                structural_pattern=args.pattern,
                include_unmapped_clusters=not args.no_clusters,
                limit=args.limit,
            )
            _emit({"signals": signals, "results": hits}, args.json)
            return 0

        if args.command == "lookup-domain":
            _emit(_lookup_domain(conn, args.domain), args.json)
            return 0

        if args.command == "get-lean-template":
            _emit(_get_lean_template(conn, args.target, lean_dir), args.json)
            return 0

        if args.command == "list-exceptions":
            _emit(_list_exceptions(conn, domain=args.domain, pattern=args.pattern), args.json)
            return 0

        if args.command == "export-catalog":
            cat_dir = Path(args.catalog_dir)
            if args.check:
                diffs = verify_catalog_up_to_date(conn, cat_dir)
                if diffs:
                    _emit({"status": "out_of_date", "diffs": diffs}, args.json)
                    return 1
                _emit({"status": "ok", "diffs": []}, args.json)
                return 0
            summary = export_catalog_clean(conn, cat_dir)
            _emit({"status": "exported", **summary}, args.json)
            return 0

        if args.command == "check-lean":
            uncovered = check_canonical_coverage(conn)
            count = generate_bindings_check(conn, args.out)
            if uncovered:
                _emit({"status": "missing_bindings", "uncovered": uncovered, "checked": count}, args.json)
                return 1
            _emit({"status": "ok", "checked": count, "out": args.out}, args.json)
            return 0

        if args.command == "dump-clusters":
            count = dump_clusters_for_review(conn, args.out, max_samples=args.max_samples)
            _emit({"status": "dumped", "clusters": count, "out": args.out}, args.json)
            return 0

        if args.command == "apply-cluster-labels":
            conn.close()
            # Open writable in-memory DB from data/, apply labels, and export back to data/
            rw_conn = rebuild_db(":memory:", data_dir=data_dir, embeddings_dir=emb_dir)
            try:
                stats = apply_cluster_labels(rw_conn, args.labels_json)
                export_snapshots(rw_conn, data_dir=data_dir)
            finally:
                rw_conn.close()
            _emit({"status": "applied", **stats}, args.json)
            return 0

        if args.command == "build-site":
            stats = build_site(
                conn,
                out_dir=args.out,
                web_dir=args.web_dir,
                lean_dir=lean_dir,
                data_dir=data_dir,
                fixtures_path=args.fixtures,
            )
            _emit({"status": "built", **stats}, args.json)
            return 0
    finally:
        conn.close()

    # Unreachable
    init_db(":memory:").close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
