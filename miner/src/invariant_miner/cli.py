"""Agent-friendly CLI for querying and managing invariant-db.

Every subcommand prints exactly one JSON document on stdout and exits 0 on success.
On failure it prints a JSON object `{"error": {"code", "message", ...}}` on stderr,
prints nothing on stdout, and exits non-zero (2 for usage or input errors, 1 otherwise).
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import sys
from pathlib import Path
from typing import Any, NoReturn

import duckdb

from invariant_miner.cluster_labeler import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_LINK_THRESHOLD,
    DEFAULT_MAX_TOKENS,
    SUPPORTED_PROVIDERS,
    label_clusters_batch,
)
from invariant_miner.cluster_review import (
    DEFAULT_AUDIT_SAMPLE_SIZE,
    DEFAULT_AUDIT_SEED,
    DEFAULT_REVIEW_SAMPLES,
    apply_cluster_labels,
    dump_clusters_for_review,
    sample_clusters_for_audit,
)
from invariant_miner.exporter import export_catalog_clean, verify_catalog_up_to_date
from invariant_miner.lean_check import (
    check_canonical_coverage,
    check_theorem_coverage,
    extract_lean_snippet,
    generate_bindings_check,
)
from invariant_miner.query import extract_code_signals, suggest_invariants
from invariant_miner.site_builder import build_site
from invariant_miner.snapshots import export_snapshots, rebuild_db

EXIT_FAILURE = 1
EXIT_USAGE = 2
DEFAULT_QUERY_LIMIT = 8


class CliError(Exception):
    """A failure that is reported to the caller as a JSON error object."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "error",
        exit_code: int = EXIT_FAILURE,
        **details: Any,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.exit_code = exit_code
        self.details = details


def _json_text(payload: Any) -> str:
    encoding = (getattr(sys.stdout, "encoding", None) or "").lower()
    return json.dumps(payload, indent=2, ensure_ascii="utf" not in encoding)


def _emit(payload: Any) -> None:
    """Print one JSON document on stdout."""
    print(_json_text(payload))


def _emit_error(code: str, message: str, **details: Any) -> None:
    """Print one JSON error object on stderr."""
    body = {"code": code, "message": message, **details}
    print(_json_text({"error": body}), file=sys.stderr)


class _JsonArgumentParser(argparse.ArgumentParser):
    """Argument parser whose usage errors are JSON objects on stderr (exit code 2)."""

    def error(self, message: str) -> NoReturn:
        _emit_error("usage", message, usage=self.format_usage().strip())
        raise SystemExit(EXIT_USAGE)


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}") from exc
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {number}")
    return number


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _open_db(
    *,
    db_path: str | None,
    data_dir: Path,
    embeddings_dir: Path | None,
) -> duckdb.DuckDBPyConnection:
    """Open `--db` read-only, or rebuild an in-memory database from `data_dir`."""
    if db_path:
        if not Path(db_path).is_file():
            raise CliError(f"--db file does not exist: {db_path}", code="db_not_found")
        return duckdb.connect(db_path, read_only=True)
    if not Path(data_dir).is_dir():
        raise CliError(f"--data-dir does not exist: {data_dir}", code="data_dir_not_found")
    return rebuild_db(":memory:", data_dir=data_dir, embeddings_dir=embeddings_dir)


def query_by_code_payload(
    conn: duckdb.DuckDBPyConnection,
    text: str,
    *,
    domain: str | None = None,
    structural_pattern: str | None = None,
    include_clusters: bool = True,
    limit: int = DEFAULT_QUERY_LIMIT,
) -> dict[str, Any]:
    """Payload shared by `query-by-code` and the MCP `query_by_code` tool."""
    if not text.strip():
        raise ValueError("the code snippet is empty")
    report = suggest_invariants(
        conn,
        text,
        domain=domain,
        structural_pattern=structural_pattern,
        include_unmapped_clusters=include_clusters,
        limit=limit,
    )
    return {"signals": extract_code_signals(text), **report}


def _known_domains(conn: duckdb.DuckDBPyConnection) -> list[str]:
    rows = conn.execute(
        """
        SELECT DISTINCT d FROM (
            SELECT unnest(domains) AS d FROM canonical_invariants
            UNION ALL
            SELECT unnest(domain_hints) AS d FROM v_agent_unmapped_clusters
        )
        WHERE d IS NOT NULL
        ORDER BY d ASC
        """
    ).fetchall()
    return [r[0] for r in rows]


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
    found = bool(canon_rows or cluster_rows)
    payload: dict[str, Any] = {
        "domain": domain,
        "found": found,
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
    if not found:
        payload["known_domains"] = _known_domains(conn)
    return payload


def _template_suggestions(conn: duckdb.DuckDBPyConnection, target: str) -> list[str]:
    candidates: list[str] = [
        r[0]
        for r in conn.execute(
            "SELECT invariant_id FROM canonical_invariants ORDER BY invariant_id ASC"
        ).fetchall()
    ]
    for mod, sym in conn.execute(
        "SELECT DISTINCT lean_module, lean_symbol FROM lean_bindings ORDER BY 1, 2"
    ).fetchall():
        candidates.extend([sym, f"{mod}.{sym}"])
    needle = target.lower()
    out = [c for c in candidates if needle and needle in c.lower()]
    for close in difflib.get_close_matches(target, candidates, n=5, cutoff=0.6):
        if close not in out:
            out.append(close)
    return out[:5]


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
    payload: dict[str, Any] = {"query": target, "found": bool(templates), "templates": templates}
    if not templates:
        payload["suggestions"] = _template_suggestions(conn, target)
    return payload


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
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Accepted for compatibility; output is always JSON.",
    )

    parser = _JsonArgumentParser(
        prog="invariant-db",
        description=(
            "Query and manage invariant-db. Every subcommand prints one JSON document on "
            "stdout; errors are a JSON object on stderr with a non-zero exit code."
        ),
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Existing .duckdb file to open read-only (default: rebuild in memory from --data-dir).",
    )
    parser.add_argument("--data-dir", default=str(root / "data"), help="Path to git-tracked data/.")
    parser.add_argument(
        "--embeddings-dir",
        default=None,
        help=(
            "Directory of release embedding Parquet files to hydrate stored vectors (used by "
            "rebuild-db and export-snapshots). query-by-code does not use them: this CLI does "
            "not embed queries."
        ),
    )
    parser.add_argument(
        "--lean-dir", default=str(root / "lean"), help="Path to Lean 4 library root."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Accepted for compatibility; output is always JSON.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    q = sub.add_parser(
        "query-by-code",
        parents=[json_parent],
        help="Suggest invariants for a code, SQL or spec snippet (lexical ranking, no embeddings).",
        description=(
            "Rank catalog items for a snippet given with exactly one of --code, --file or '-' "
            "(stdin). Ranking is lexical: identifier tokens, a concept lexicon and BM25. "
            "Scores are comparable across queries of any length; `no_confident_match` is "
            "true when no hit is `confident`. A canonical hit is confident from "
            "`confidence_threshold`; a Tier 2 cluster hit needs a higher score."
        ),
    )
    q.add_argument("stdin", nargs="?", choices=["-"], default=None, metavar="-",
                   help="Read the snippet from stdin.")  # fmt: skip
    q.add_argument("--code", default=None, help="Inline code/SQL/text snippet.")
    q.add_argument("--file", default=None, help="Read the snippet from this file ('-' for stdin).")
    q.add_argument("--domain", default=None, help="Only items in this domain.")
    q.add_argument("--pattern", default=None, help="Only items with this structural pattern.")
    q.add_argument(
        "--limit",
        type=_positive_int,
        default=DEFAULT_QUERY_LIMIT,
        help=f"Maximum hits to return, >= 1 (default {DEFAULT_QUERY_LIMIT}).",
    )
    q.add_argument("--no-clusters", action="store_true", help="Exclude unmapped Tier 2 clusters.")

    ld = sub.add_parser(
        "lookup-domain", parents=[json_parent], help="List invariants and clusters for a domain."
    )
    ld.add_argument("domain", help="Domain slug, e.g. ledger. Unknown slugs list the known ones.")

    lt = sub.add_parser(
        "get-lean-template", parents=[json_parent], help="Retrieve Lean 4 template & module import."
    )
    lt.add_argument("target", help="Canonical invariant_id, Lean symbol, or Module.Symbol.")

    le = sub.add_parser(
        "list-exceptions", parents=[json_parent], help="List common exceptions for invariants."
    )
    le.add_argument("--domain", default=None, help="Optional domain filter.")
    le.add_argument("--pattern", default=None, help="Optional structural pattern filter.")

    rb = sub.add_parser(
        "rebuild-db", parents=[json_parent], help="Build a DuckDB file from data/ snapshots."
    )
    rb.add_argument("out_db", help="Output .duckdb file path.")
    rb.add_argument("--force", action="store_true", help="Replace the output file if it exists.")

    es = sub.add_parser(
        "export-snapshots", parents=[json_parent], help="Export DuckDB tables to data/ snapshots."
    )
    es.add_argument("source_db", help="Source .duckdb file path.")

    ec = sub.add_parser(
        "export-catalog",
        parents=[json_parent],
        help="Render or verify Markdown catalog under catalog/.",
    )
    ec.add_argument(
        "--catalog-dir", default=str(root / "catalog"), help="Target catalog/ directory."
    )
    ec.add_argument("--check", action="store_true", help="Fail if catalog/ is out of date.")

    cl = sub.add_parser(
        "check-lean",
        parents=[json_parent],
        help=(
            "Generate the Lean cross-check file from data/canonical/ and require every canonical"
            " invariant to have a binding, at least one of them a theorem."
        ),
    )
    cl.add_argument(
        "--out",
        default=str(root / "lean" / "InvariantDB" / "Generated" / "BindingsCheck.lean"),
        help="Output Lean file path.",
    )
    cl.add_argument(
        "--no-elaborate-sketches",
        action="store_true",
        help="Only resolve the identifiers of each formal_sketch instead of type-checking it.",
    )

    dc = sub.add_parser(
        "dump-clusters",
        parents=[json_parent],
        help="Dump every cluster with statistics and a seeded random sample of members for review.",
    )
    dc.add_argument("--out", required=True, help="Output JSON file path.")
    dc.add_argument(
        "--max-samples",
        type=_positive_int,
        default=DEFAULT_REVIEW_SAMPLES,
        help="Random member samples per cluster.",
    )

    sa = sub.add_parser(
        "sample-audit",
        parents=[json_parent],
        help="Write a deterministic stratified audit sample of clusters for manual/LLM QA.",
    )
    sa.add_argument("--out", required=True, help="Output JSON file path.")
    sa.add_argument(
        "--sample-size",
        type=_positive_int,
        default=DEFAULT_AUDIT_SAMPLE_SIZE,
        help=f"Target number of clusters to sample (default {DEFAULT_AUDIT_SAMPLE_SIZE}).",
    )
    sa.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_AUDIT_SEED,
        help=f"Deterministic sampling seed (default {DEFAULT_AUDIT_SEED}).",
    )
    sa.add_argument(
        "--max-samples",
        type=_positive_int,
        default=DEFAULT_REVIEW_SAMPLES,
        help="Random member samples per sampled cluster.",
    )
    sa.add_argument(
        "--include-noise",
        action="store_true",
        help="Include clusters currently tagged as Noise in the audit pool.",
    )

    lc = sub.add_parser(
        "label-clusters",
        parents=[json_parent],
        help=(
            "Label clusters in batches via an OpenAI- or Anthropic-compatible API, "
            "or emit offline --dry-run request JSONL with zero API key."
        ),
    )
    lc.add_argument(
        "--out",
        required=True,
        help="Output batch request JSONL (--dry-run) or validated cluster_labels.json (live).",
    )
    lc.add_argument(
        "--input",
        default=None,
        help="Optional pre-dumped JSON from dump-clusters or sample-audit (default: read from DB).",
    )
    lc.add_argument(
        "--provider",
        choices=SUPPORTED_PROVIDERS,
        default="openai",
        help="Endpoint dialect (default: openai).",
    )
    lc.add_argument(
        "--model",
        default=None,
        help="Model identifier (default: provider-specific default).",
    )
    lc.add_argument(
        "--base-url",
        default=None,
        help="Override API base URL for compatible endpoints (e.g. local proxy/vLLM).",
    )
    lc.add_argument(
        "--api-key-env",
        default=None,
        help="Environment variable holding the API key (default: OPENAI_API_KEY / ANTHROPIC_API_KEY).",
    )
    lc.add_argument(
        "--batch-size",
        type=_positive_int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Clusters per request batch (default {DEFAULT_BATCH_SIZE}).",
    )
    lc.add_argument(
        "--max-samples",
        type=_positive_int,
        default=DEFAULT_REVIEW_SAMPLES,
        help="Random member samples per cluster when reading from DB.",
    )
    lc.add_argument(
        "--max-tokens",
        type=_positive_int,
        default=DEFAULT_MAX_TOKENS,
        help=f"Max output tokens per batch request (default {DEFAULT_MAX_TOKENS}).",
    )
    lc.add_argument(
        "--link-threshold",
        type=float,
        default=DEFAULT_LINK_THRESHOLD,
        help=f"Minimum supporting_samples / reviewed_samples share for Tier 1 links (default {DEFAULT_LINK_THRESHOLD}).",
    )
    lc.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="HTTP request timeout in seconds (default 60.0).",
    )
    lc.add_argument(
        "--max-retries",
        type=int,
        default=2,
        help="Retry count on HTTP 429/5xx responses (default 2).",
    )
    lc.add_argument(
        "--rubric",
        default=None,
        help="Optional path to review rubric Markdown (default: data/curation/REVIEW_INSTRUCTIONS.md).",
    )
    lc.add_argument(
        "--resume",
        action="store_true",
        help="Skip clusters already saved in --out (or --existing) and merge new batches incrementally.",
    )
    lc.add_argument(
        "--existing",
        default=None,
        help="Optional existing cluster_labels.json whose cluster_ids to skip.",
    )
    lc.add_argument(
        "--exclude-noise",
        action="store_true",
        help="Exclude clusters currently marked Noise before batching.",
    )
    lc.add_argument(
        "--dry-run",
        action="store_true",
        help="Emit deterministic batch request JSONL offline without requiring an API key.",
    )

    ac = sub.add_parser(
        "apply-cluster-labels",
        parents=[json_parent],
        help="Apply reviewed cluster labels/links and re-export data/ snapshots.",
    )
    ac.add_argument(
        "labels_json",
        nargs="?",
        default=str(root / "data" / "curation" / "cluster_labels.json"),
        help="Reviewed label file (default: data/curation/cluster_labels.json).",
    )
    ac.add_argument(
        "--allow-partial",
        action="store_true",
        help="Accept a label file that does not cover every cluster.",
    )
    ac.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and apply in memory, report the counts, and leave data/ untouched.",
    )

    bs = sub.add_parser(
        "build-site",
        parents=[json_parent],
        help="Build static GitHub Pages bundle with deterministic DuckDB data.json.",
    )
    bs.add_argument("--out", default=str(root / "_site"), help="Output directory for site bundle.")
    bs.add_argument(
        "--web-dir", default=str(root / "web"), help="Static frontend source directory."
    )
    bs.add_argument(
        "--fixtures",
        default=str(root / "benchmarks" / "fixtures.json"),
        help="Optional recall benchmark fixtures path.",
    )

    sub.add_parser("mcp", parents=[json_parent], help="Run JSON-RPC 2.0 stdio MCP server.")
    return parser


def _read_query_text(args: argparse.Namespace) -> str:
    """Return the snippet from exactly one explicit source; never read stdin implicitly."""
    from_stdin = args.stdin == "-" or args.file == "-"
    sources = [args.code is not None, args.file not in (None, "-"), from_stdin]
    if sum(sources) != 1:
        raise CliError(
            "give exactly one of --code, --file or '-' (read stdin)",
            code="usage",
            exit_code=EXIT_USAGE,
        )
    if args.code is not None:
        text = args.code
    elif from_stdin:
        text = sys.stdin.read()
    else:
        path = Path(args.file)
        if not path.is_file():
            raise CliError(f"--file does not exist: {args.file}", code="file_not_found")
        text = path.read_text(encoding="utf-8", errors="replace")
    if not text.strip():
        raise CliError("the query is empty", code="empty_query", exit_code=EXIT_USAGE)
    return text


def _rebuild_db_file(
    out_db: str, *, force: bool, data_dir: Path, emb_dir: Path | None
) -> dict[str, Any]:
    out = Path(out_db)
    if out.is_dir():
        raise CliError(f"output path is a directory: {out}", code="invalid_output")
    existed = out.exists()
    if existed and not force:
        raise CliError(f"{out} already exists; pass --force to replace it", code="output_exists")
    if not Path(data_dir).is_dir():
        raise CliError(f"--data-dir does not exist: {data_dir}", code="data_dir_not_found")
    if not out.parent.is_dir():
        raise CliError(f"output directory does not exist: {out.parent}", code="invalid_output")

    # Build next to the target and rename, so a failed build never leaves a partial file
    # and an existing database is replaced only by a complete one.
    tmp = out.with_name(out.name + ".tmp")
    stale = [tmp, tmp.with_name(tmp.name + ".wal")]
    for path in stale:
        path.unlink(missing_ok=True)
    try:
        conn = rebuild_db(tmp, data_dir=data_dir, embeddings_dir=emb_dir)
        conn.close()
        out.with_name(out.name + ".wal").unlink(missing_ok=True)
        os.replace(tmp, out)
    finally:
        for path in stale:
            path.unlink(missing_ok=True)
    return {"status": "ok", "db": str(out), "replaced": existed}


def _run(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    emb_dir = Path(args.embeddings_dir) if args.embeddings_dir else None
    lean_dir = Path(args.lean_dir)

    if args.command == "mcp":
        from invariant_miner.mcp_server import serve_stdio

        if args.db and not Path(args.db).is_file():
            raise CliError(f"--db file does not exist: {args.db}", code="db_not_found")
        serve_stdio(db_path=args.db, data_dir=data_dir, embeddings_dir=emb_dir, lean_dir=lean_dir)
        return 0

    if args.command == "rebuild-db":
        _emit(_rebuild_db_file(args.out_db, force=args.force, data_dir=data_dir, emb_dir=emb_dir))
        return 0

    if args.command == "export-snapshots":
        if not Path(args.source_db).is_file():
            raise CliError(f"source database does not exist: {args.source_db}", code="db_not_found")
        conn = duckdb.connect(args.source_db, read_only=True)
        try:
            outputs = export_snapshots(conn, data_dir=data_dir, embeddings_dir=emb_dir)
        finally:
            conn.close()
        _emit({k: str(v) for k, v in outputs.items()})
        return 0

    if args.command == "query-by-code":
        # Validate the query before paying for a database rebuild.
        query_text = _read_query_text(args)

    if args.command == "apply-cluster-labels":
        if not Path(args.labels_json).is_file():
            raise CliError(f"labels file does not exist: {args.labels_json}", code="file_not_found")
        # Apply on a writable in-memory database built from data/, then export back to data/.
        rw_conn = _open_db(db_path=None, data_dir=data_dir, embeddings_dir=emb_dir)
        try:
            stats = apply_cluster_labels(
                rw_conn, args.labels_json, require_full_coverage=not args.allow_partial
            )
            if not args.dry_run:
                export_snapshots(rw_conn, data_dir=data_dir)
        finally:
            rw_conn.close()
        _emit({"status": "validated" if args.dry_run else "applied", **stats})
        return 0

    conn = _open_db(db_path=args.db, data_dir=data_dir, embeddings_dir=emb_dir)
    try:
        if args.command == "query-by-code":
            _emit(
                query_by_code_payload(
                    conn,
                    query_text,
                    domain=args.domain,
                    structural_pattern=args.pattern,
                    include_clusters=not args.no_clusters,
                    limit=args.limit,
                )
            )
            return 0

        if args.command == "lookup-domain":
            _emit(_lookup_domain(conn, args.domain))
            return 0

        if args.command == "get-lean-template":
            _emit(_get_lean_template(conn, args.target, lean_dir))
            return 0

        if args.command == "list-exceptions":
            _emit(_list_exceptions(conn, domain=args.domain, pattern=args.pattern))
            return 0

        if args.command == "export-catalog":
            cat_dir = Path(args.catalog_dir)
            if args.check:
                diffs = verify_catalog_up_to_date(conn, cat_dir)
                if diffs:
                    _emit({"status": "out_of_date", "diffs": diffs})
                    return 1
                _emit({"status": "ok", "diffs": []})
                return 0
            summary = export_catalog_clean(conn, cat_dir)
            _emit({"status": "exported", **summary})
            return 0

        if args.command == "check-lean":
            uncovered = check_canonical_coverage(conn)
            without_theorem = check_theorem_coverage(conn)
            count = generate_bindings_check(
                conn, args.out, elaborate_sketches=not args.no_elaborate_sketches
            )
            if uncovered or without_theorem:
                _emit(
                    {
                        "status": "missing_bindings",
                        "uncovered": uncovered,
                        "without_theorem": without_theorem,
                        "checked": count,
                    }
                )
                return 1
            _emit({"status": "ok", "checked": count, "out": args.out})
            return 0

        if args.command == "dump-clusters":
            count = dump_clusters_for_review(conn, args.out, max_samples=args.max_samples)
            _emit({"status": "dumped", "clusters": count, "out": args.out})
            return 0

        if args.command == "sample-audit":
            summary = sample_clusters_for_audit(
                conn,
                args.out,
                sample_size=args.sample_size,
                seed=args.seed,
                max_samples=args.max_samples,
                include_noise=args.include_noise,
            )
            _emit({"status": "sampled", **summary})
            return 0

        if args.command == "label-clusters":
            report = label_clusters_batch(
                conn,
                out_path=args.out,
                input_path=args.input,
                data_dir=data_dir,
                rubric_path=args.rubric,
                provider=args.provider,
                model=args.model,
                base_url=args.base_url,
                api_key_env=args.api_key_env,
                batch_size=args.batch_size,
                max_samples=args.max_samples,
                max_tokens=args.max_tokens,
                link_threshold=args.link_threshold,
                timeout=args.timeout,
                max_retries=args.max_retries,
                resume=args.resume,
                existing_labels_path=args.existing,
                exclude_noise=args.exclude_noise,
                dry_run=args.dry_run,
            )
            if report["status"] == "partial_error":
                raise CliError(
                    f"{report['batches_failed']} batch(es) failed validation or HTTP requests",
                    code="labeling_failed",
                    saved_clusters=report["saved_clusters"],
                    batches_succeeded=report["batches_succeeded"],
                    batches_failed=report["batches_failed"],
                    errors=report["errors"][:20],
                    out=report["out"],
                )
            _emit(report)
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
            _emit({"status": "built", **stats})
            return 0
    finally:
        conn.close()

    raise CliError(f"unknown command: {args.command}", code="usage", exit_code=EXIT_USAGE)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint. Returns the process exit code; never lets a traceback escape."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # usage error (already reported as JSON) or --help
        return exc.code if isinstance(exc.code, int) else EXIT_USAGE

    try:
        return _run(args)
    except CliError as exc:
        _emit_error(exc.code, exc.message, **exc.details)
        return exc.exit_code
    except BrokenPipeError:
        # The reader went away (e.g. `| head`): stop quietly instead of dumping a traceback.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        return EXIT_FAILURE
    except KeyboardInterrupt:
        _emit_error("interrupted", "interrupted")
        return 130
    except Exception as exc:
        if os.environ.get("INVARIANT_DB_DEBUG"):
            raise
        if isinstance(exc, FileNotFoundError):
            code = "file_not_found"
        elif isinstance(exc, json.JSONDecodeError):
            code = "invalid_json"
        elif isinstance(exc, duckdb.Error):
            code = "database_error"
        elif isinstance(exc, (ValueError, TypeError, KeyError)):
            code = "invalid_input"
        elif isinstance(exc, OSError):
            code = "io_error"
        else:
            code = "internal_error"
        message = str(exc) or type(exc).__name__
        if isinstance(exc, KeyError):
            message = f"missing key {exc}"
        _emit_error(code, message, exception=type(exc).__name__)
        return EXIT_FAILURE


if __name__ == "__main__":
    raise SystemExit(main())
