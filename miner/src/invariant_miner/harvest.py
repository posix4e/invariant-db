"""End-to-end repository harvest, normalization, embedding, and clustering runner."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import duckdb
import httpx
import numpy as np

from invariant_miner.clustering import cluster_predicates, link_clusters_to_canonical
from invariant_miner.db import init_db, stage_update
from invariant_miner.diff_miner import mine_git_repo_bugfix_diffs, run_git
from invariant_miner.embeddings import (
    LocalLSAEmbeddingProvider,
    upsert_predicate_embeddings,
)
from invariant_miner.extractors import EXT_LANGUAGE, extract_predicates_from_text, is_excluded_path
from invariant_miner.extractors.filters import GENERATED_SUFFIXES, SKIP_DIRS
from invariant_miner.models import MinedPredicate
from invariant_miner.normalizer import build_invariant_card, build_predicate_card, enrich_predicate
from invariant_miner.sampler import (
    GitHubSampler,
    detect_license_from_tree,
    is_permissive_license,
    load_corpus_manifest,
    upsert_repo,
)
from invariant_miner.snapshots import _load_jsonl, export_snapshots, quote_sql_str

logger = logging.getLogger(__name__)

_GENERATED_SUFFIXES = GENERATED_SUFFIXES
# One assertion can be worded many ways; prefer the most informative source when the same
# normalized predicate is found more than once in a repository.
_KIND_PRIORITY = {
    "bugfix_diff": 0,
    "formal_spec": 1,
    "sql_constraint": 2,
    "property_test": 3,
    "runtime_guard": 4,
}
DEFAULT_MAX_FILES = 6000
DEFAULT_MAX_FILE_BYTES = 400_000
DEFAULT_MAX_PREDICATES_PER_REPO = 800
CLONE_DEPTH = 60


def _git_head_sha(repo_dir: Path) -> str | None:
    out = run_git(repo_dir, "rev-parse", "HEAD", timeout=10)
    return out.strip() if out is not None else None


def clone_repo(
    url: str, dest: Path, depth: int = CLONE_DEPTH, commit: str | None = None, timeout: int = 1200
) -> bool:
    """Shallow-clone a public repository, optionally pinned to `commit`."""
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)

    ok = (
        run_git(dest, "init", "-q", ".", timeout=timeout) is not None
        and run_git(dest, "remote", "add", "origin", f"{url}.git", timeout=timeout) is not None
        and run_git(dest, "fetch", "-q", f"--depth={depth}", "origin", commit or "HEAD", timeout=timeout)
        is not None
        and run_git(dest, "checkout", "-q", commit or "FETCH_HEAD", timeout=timeout) is not None
    )
    if not ok:
        shutil.rmtree(dest, ignore_errors=True)
    return ok


def _ensure_repo_commit(
    repo_dir: Path,
    url: str,
    commit: str | None,
    *,
    clone_missing: bool,
    depth: int = CLONE_DEPTH,
    timeout: int = 1200,
) -> bool:
    """Ensure `repo_dir` is a git checkout at `commit` (when pinned), cloning/fetching if allowed."""
    if not (repo_dir / ".git").exists():
        return clone_missing and clone_repo(url, repo_dir, depth=depth, commit=commit, timeout=timeout)
    if not commit:
        return True
    head = _git_head_sha(repo_dir)
    if head == commit:
        return True
    if not clone_missing:
        logger.warning("Existing clone %s is at %s, expected %s", repo_dir, head, commit)
        return False

    if (
        run_git(repo_dir, "checkout", "-q", commit, timeout=timeout) is not None
        and _git_head_sha(repo_dir) == commit
    ):
        return True
    if (
        run_git(repo_dir, "fetch", "-q", f"--depth={depth}", "origin", commit, timeout=timeout)
        is not None
        and run_git(repo_dir, "checkout", "-q", commit, timeout=timeout) is not None
        and _git_head_sha(repo_dir) == commit
    ):
        return True
    return clone_repo(url, repo_dir, depth=depth, commit=commit, timeout=timeout) and (
        _git_head_sha(repo_dir) == commit
    )


def _excluded(rel_path: str, exclude: tuple[str, ...]) -> bool:
    return is_excluded_path(rel_path, exclude)


def list_source_files(
    repo_dir: Path,
    *,
    exclude: tuple[str, ...] = (),
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> list[str]:
    """Relative paths of minable files; an even stride sample when there are more than `max_files`.

    Sampling by stride over the sorted list keeps every directory represented instead of taking
    an alphabetical prefix of the tree.
    """
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(repo_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            low = name.lower()
            if Path(low).suffix not in EXT_LANGUAGE or low.endswith(_GENERATED_SUFFIXES):
                continue
            full = Path(dirpath) / name
            rel = full.relative_to(repo_dir).as_posix()
            if _excluded(rel, exclude):
                continue
            try:
                if full.is_symlink() or full.stat().st_size > max_file_bytes:
                    continue
            except OSError:
                continue
            found.append(rel)
    found.sort()
    if len(found) > max_files:
        step = len(found) / max_files
        found = [found[int(i * step)] for i in range(max_files)]
    return found


def dedupe_predicates(preds: list[MinedPredicate]) -> list[MinedPredicate]:
    """Keep one predicate per normalized expression within a repository."""
    best: dict[str, MinedPredicate] = {}
    for pred in sorted(
        preds,
        key=lambda p: (
            _KIND_PRIORITY.get(p.source_kind, 9),
            p.file_path,
            p.line_start or 0,
            p.predicate_id,
        ),
    ):
        best.setdefault(pred.normalized_expr or pred.predicate_id, pred)
    return list(best.values())


def stratified_cap(preds: list[MinedPredicate], cap: int) -> list[MinedPredicate]:
    """Deterministically keep at most `cap` predicates, round-robin across directories."""
    if len(preds) <= cap:
        return sorted(preds, key=lambda p: p.predicate_id)
    groups: dict[str, list[MinedPredicate]] = defaultdict(list)
    for pred in preds:
        parts = pred.file_path.split("/")
        groups["/".join(parts[:3]) if len(parts) > 3 else "/".join(parts[:-1])].append(pred)
    queues = [sorted(groups[key], key=lambda p: p.predicate_id) for key in sorted(groups)]
    out: list[MinedPredicate] = []
    idx = 0
    while len(out) < cap and queues:
        queue = queues[idx % len(queues)]
        out.append(queue.pop(0))
        if not queue:
            queues.pop(idx % len(queues))
        else:
            idx += 1
    return sorted(out, key=lambda p: p.predicate_id)


def mine_local_repo(
    repo_dir: Path,
    *,
    repo_id: str,
    license_spdx: str | None,
    exclude: tuple[str, ...] = (),
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    mine_diffs: bool = True,
) -> list[MinedPredicate]:
    """Extract source predicates and bug-fix guards from a cloned repo (de-duplicated)."""
    permissive = is_permissive_license(license_spdx)
    commit_sha = _git_head_sha(repo_dir)
    collected: list[MinedPredicate] = []

    for rel_path in list_source_files(
        repo_dir, exclude=exclude, max_files=max_files, max_file_bytes=max_file_bytes
    ):
        try:
            text = (repo_dir / rel_path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        try:
            preds = extract_predicates_from_text(
                text,
                repo_id=repo_id,
                rel_path=rel_path,
                commit_sha=commit_sha,
                is_permissive=permissive,
            )
        except (RecursionError, ValueError) as exc:  # pathological generated sources
            logger.warning("Skipping %s:%s (%s)", repo_id, rel_path, exc)
            continue
        collected.extend(enrich_predicate(p) for p in preds)

    if mine_diffs:
        collected.extend(
            enrich_predicate(p)
            for p in mine_git_repo_bugfix_diffs(
                repo_dir, repo_id=repo_id, is_permissive=permissive, exclude=exclude
            )
        )
    return dedupe_predicates(collected)


def insert_predicates(conn: duckdb.DuckDBPyConnection, preds: list[MinedPredicate]) -> int:
    """Batch-insert mined predicates idempotently."""
    if not preds:
        return 0
    rows = [
        (
            p.predicate_id,
            p.repo_id,
            p.commit_sha,
            p.file_path,
            p.line_start,
            p.line_end,
            p.source_kind,
            p.language,
            p.raw_expression,
            p.normalized_expr,
            p.context_snippet,
            p.variable_names,
            p.embedding_model,
            p.embedding,
        )
        for p in preds
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO mined_predicates (
            predicate_id, repo_id, commit_sha, file_path, line_start, line_end,
            source_kind, language, raw_expression, normalized_expr,
            context_snippet, variable_names, embedding_model, embedding
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    return len(rows)


def embed_db(conn: duckdb.DuckDBPyConnection, *, n_components: int = 128) -> dict[str, int]:
    """Compute local LSA embeddings for predicates, canonical invariants and cluster centroids.

    Existing clusters, memberships, links and bindings are preserved: the rows that reference
    the updated tables are set aside and restored, because DuckDB implements UPDATE as
    DELETE+INSERT and would otherwise reject it. The LSA space is fitted on the predicate cards,
    so vectors are only comparable within one call of this function.
    """
    memberships = conn.execute("SELECT * FROM cluster_memberships").fetchall()
    links = conn.execute("SELECT * FROM invariant_cluster_links").fetchall()
    bindings = conn.execute("SELECT * FROM lean_bindings").fetchall()
    conn.execute("DELETE FROM invariant_cluster_links")
    conn.execute("DELETE FROM cluster_memberships")
    conn.execute("DELETE FROM lean_bindings")

    pred_rows = conn.execute(
        """
        SELECT predicate_id, repo_id, commit_sha, file_path, line_start, line_end,
               source_kind, language, raw_expression, normalized_expr,
               context_snippet, variable_names
        FROM mined_predicates
        ORDER BY predicate_id ASC
        """
    ).fetchall()

    provider = LocalLSAEmbeddingProvider(n_components=n_components)
    pred_ids: list[str] = []
    cards: list[str] = []
    for r in pred_rows:
        p = MinedPredicate(
            predicate_id=r[0],
            repo_id=r[1],
            commit_sha=r[2],
            file_path=r[3],
            line_start=r[4],
            line_end=r[5],
            source_kind=r[6],
            language=r[7],
            raw_expression=r[8],
            normalized_expr=r[9],
            context_snippet=r[10],
            variable_names=r[11] or [],
        )
        pred_ids.append(p.predicate_id)
        cards.append(build_predicate_card(p))

    embedded_canonicals = 0
    centroids = 0
    if cards:
        vectors = provider.fit_embed(cards)
        upsert_predicate_embeddings(conn, pred_ids, provider.model_name, vectors)

        # Canonical invariants are embedded as queries into the same vector space.
        canon_rows = conn.execute(
            """
            SELECT invariant_id, name, structural_pattern, domains, summary,
                   when_to_use, common_exceptions, inductive_helpers
            FROM canonical_invariants
            ORDER BY invariant_id ASC
            """
        ).fetchall()
        if canon_rows:
            ci_vals = []
            for row in canon_rows:
                card = build_invariant_card(
                    name=row[1],
                    structural_pattern=row[2],
                    domains=row[3] or [],
                    summary=row[4],
                    when_to_use=row[5] or [],
                    common_exceptions=row[6] or [],
                    inductive_helpers=row[7] or [],
                )
                ci_vals.append((row[0], provider.model_name, provider.embed_query(card)))
            stage_update(
                conn,
                temp_table="_tmp_ci_emb",
                columns_ddl="id VARCHAR, model VARCHAR, vec FLOAT[]",
                rows=ci_vals,
                update_sql="""
                    UPDATE canonical_invariants AS ci
                    SET embedding_model = t.model,
                        embedding = t.vec
                    FROM _tmp_ci_emb AS t
                    WHERE ci.invariant_id = t.id
                """,
            )
            embedded_canonicals = len(ci_vals)

        # Centroids of clusters that already exist (no-op right before a re-clustering).
        if memberships:
            index = {pid: i for i, pid in enumerate(pred_ids)}
            members: dict[str, list[int]] = defaultdict(list)
            for cluster_id, predicate_id, _conf in memberships:
                if predicate_id in index:
                    members[cluster_id].append(index[predicate_id])
            mat = np.asarray(vectors, dtype=np.float32)
            rows = []
            for cluster_id in sorted(members):
                centroid = mat[members[cluster_id]].mean(axis=0)
                norm = float(np.linalg.norm(centroid))
                if norm > 0:
                    centroid = centroid / norm
                rows.append((cluster_id, centroid.astype(np.float32).tolist()))
            stage_update(
                conn,
                temp_table="_tmp_centroid",
                columns_ddl="id VARCHAR, vec FLOAT[]",
                rows=rows,
                update_sql="""
                    UPDATE invariant_clusters AS ic
                    SET centroid = t.vec
                    FROM _tmp_centroid AS t
                    WHERE ic.cluster_id = t.id
                """,
            )
            centroids = len(rows)

    if bindings:
        conn.executemany("INSERT INTO lean_bindings VALUES (?, ?, ?, ?, ?, ?, ?)", bindings)
    if memberships:
        conn.executemany("INSERT INTO cluster_memberships VALUES (?, ?, ?)", memberships)
    if links:
        conn.executemany("INSERT INTO invariant_cluster_links VALUES (?, ?, ?)", links)
    return {
        "embedded_predicates": len(pred_ids),
        "embedded_canonicals": embedded_canonicals,
        "centroids": centroids,
    }


def embed_and_cluster_db(
    conn: duckdb.DuckDBPyConnection,
    *,
    n_components: int = 128,
    min_cluster_size: int = 12,
    auto_link: bool = False,
) -> dict[str, Any]:
    """Embed everything, then re-cluster the predicates with HDBSCAN from scratch.

    Existing clusters, memberships and links are discarded. Links from clusters to canonical
    invariants are *not* created here unless `auto_link` is set: Tier-1 links come from a
    reviewed label file (`apply_cluster_labels`).
    """
    conn.execute("DELETE FROM invariant_cluster_links")
    conn.execute("DELETE FROM cluster_memberships")
    conn.execute("DELETE FROM invariant_clusters")

    embed_stats = embed_db(conn, n_components=n_components)
    cluster_stats = cluster_predicates(conn, min_cluster_size=min_cluster_size)
    linked = link_clusters_to_canonical(conn) if auto_link else 0
    return {
        "embedded_predicates": embed_stats["embedded_predicates"],
        **cluster_stats,
        "linked_clusters": linked,
    }


def _known_repo_metadata(data_dir: Path) -> dict[str, dict[str, Any]]:
    """Repo metadata from an existing snapshot, so re-mining needs no API calls."""
    path = data_dir / "mined" / "repos.parquet"
    if not path.is_file():
        return {}
    con = duckdb.connect(":memory:")
    try:
        rows = con.execute(
            f"SELECT repo_id, url, primary_lang, license, stars, domain_hint "
            f"FROM read_parquet({quote_sql_str(path)})"
        ).fetchall()
    finally:
        con.close()
    return {
        r[0]: {
            "repo_id": r[0],
            "url": r[1],
            "primary_lang": r[2],
            "license": r[3],
            "stars": r[4],
            "domain_hint": r[5],
        }
        for r in rows
    }


def harvest_from_manifest(
    conn: duckdb.DuckDBPyConnection,
    *,
    manifest_path: Path,
    clones_dir: Path,
    data_dir: Path,
    embeddings_dir: Path | None = None,
    clone_missing: bool = True,
    keep_clones: bool = True,
) -> dict[str, Any]:
    """Mine the pinned corpus described by the manifest into `conn` and export snapshots.

    `conn` must be a freshly initialised database. Canonical invariants and Lean bindings are
    loaded from `data_dir`; cluster links are left empty for the review step.
    """
    settings, entries = load_corpus_manifest(manifest_path)
    cap = int(settings.get("max_predicates_per_repo", DEFAULT_MAX_PREDICATES_PER_REPO))
    max_files = int(settings.get("max_files_per_repo", DEFAULT_MAX_FILES))
    known = _known_repo_metadata(data_dir)
    sampler: GitHubSampler | None = None
    clones_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {"mined": {}, "skipped": {}, "empty": [], "failed": []}
    try:
        for entry in entries:
            if entry.skip:
                report["skipped"][entry.repo] = entry.skip
                continue
            repo_dir = clones_dir / entry.slug
            if not _ensure_repo_commit(
                repo_dir, entry.url, entry.commit, clone_missing=clone_missing
            ):
                report["failed"].append(entry.repo)
                continue
            meta = dict(known.get(entry.repo_id) or {})
            if not meta:
                sampler = sampler or GitHubSampler()
                try:
                    meta = sampler.fetch_repo_metadata(entry.repo, domain_hint=entry.domain_hint)
                except (httpx.HTTPError, KeyError, RuntimeError) as exc:
                    logger.warning("No metadata for %s: %s", entry.repo, exc)
                    meta = {"repo_id": entry.repo_id, "url": entry.url}
            meta["repo_id"] = entry.repo_id
            meta["url"] = entry.url
            meta["domain_hint"] = entry.domain_hint
            if not meta.get("license"):
                meta["license"] = detect_license_from_tree(repo_dir)

            preds = mine_local_repo(
                repo_dir,
                repo_id=entry.repo_id,
                license_spdx=meta.get("license"),
                exclude=entry.exclude,
                max_files=max_files,
            )
            total = len(preds)
            preds = stratified_cap(preds, cap)
            if not preds:
                report["empty"].append(entry.repo)
                continue
            upsert_repo(conn, meta)
            insert_predicates(conn, preds)
            report["mined"][entry.repo] = {"found": total, "kept": len(preds)}
            if not keep_clones:
                shutil.rmtree(repo_dir, ignore_errors=True)
    finally:
        if sampler is not None:
            sampler.close()

    for table in ("canonical_invariants", "lean_bindings"):
        _load_jsonl(conn, table, data_dir / "canonical" / f"{table}.jsonl")

    stats = embed_and_cluster_db(conn)
    export_snapshots(conn, data_dir=data_dir, embeddings_dir=embeddings_dir)
    total_preds = conn.execute("SELECT COUNT(*) FROM mined_predicates").fetchone()
    total_repos = conn.execute("SELECT COUNT(*) FROM repos").fetchone()
    return {
        "repos_in_db": int(total_repos[0]) if total_repos else 0,
        "total_predicates": int(total_preds[0]) if total_preds else 0,
        **stats,
        **report,
    }


def main(argv: list[str] | None = None) -> int:
    """`python -m invariant_miner.harvest`: re-mine the pinned corpus from the manifest."""
    root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description="Mine the pinned corpus into data/ snapshots.")
    parser.add_argument("--manifest", default=str(root / "data" / "corpus_manifest.json"))
    parser.add_argument("--data-dir", default=str(root / "data"))
    parser.add_argument("--clones-dir", required=True, help="Directory holding/receiving clones.")
    parser.add_argument("--embeddings-dir", default=None)
    parser.add_argument("--no-clone", action="store_true", help="Fail instead of cloning.")
    args = parser.parse_args(argv)

    conn = init_db(":memory:")
    try:
        report = harvest_from_manifest(
            conn,
            manifest_path=Path(args.manifest),
            clones_dir=Path(args.clones_dir),
            data_dir=Path(args.data_dir),
            embeddings_dir=Path(args.embeddings_dir) if args.embeddings_dir else None,
            clone_missing=not args.no_clone,
        )
    finally:
        conn.close()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
