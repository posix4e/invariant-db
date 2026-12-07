"""End-to-end repository harvest, normalization, embedding, and clustering runner."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import logging
import os
import shutil
import sys
import time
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
    DEFAULT_FASTEMBED_MODEL,
    EmbeddingProvider,
    LocalLSAEmbeddingProvider,
    create_embedding_provider,
    upsert_predicate_embeddings,
)
from invariant_miner.extractors import EXT_LANGUAGE, extract_predicates_from_text, is_excluded_path
from invariant_miner.extractors.filters import GENERATED_SUFFIXES, SKIP_DIRS
from invariant_miner.models import MinedPredicate
from invariant_miner.normalizer import build_invariant_card, build_predicate_card, enrich_predicate
from invariant_miner.sampler import (
    CorpusEntry,
    GitHubSampler,
    detect_license_from_tree,
    discover_permissive_repos,
    is_permissive_license,
    load_corpus_manifest,
    upsert_repo,
)
from invariant_miner.snapshots import _load_jsonl, export_snapshots, quote_sql_str, rebuild_db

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

_CLUSTER_DEFAULTS: dict[str, tuple[int, int, int]] = {
    "hdbscan": (12, 1, 1),
    "leiden": (5, 2, 3),
}


def _resolve_cluster_params(
    algorithm: str,
    *,
    min_cluster_size: int | None,
    min_repos: int | None,
    min_distinct_exprs: int | None,
) -> tuple[int, int, int]:
    """Resolve optional clustering thresholds to algorithm-appropriate defaults."""
    if algorithm not in _CLUSTER_DEFAULTS:
        raise ValueError(f"Unsupported clustering algorithm: {algorithm!r}")
    default_size, default_repos, default_exprs = _CLUSTER_DEFAULTS[algorithm]
    return (
        default_size if min_cluster_size is None else min_cluster_size,
        default_repos if min_repos is None else min_repos,
        default_exprs if min_distinct_exprs is None else min_distinct_exprs,
    )


def _restore_fk_rows(
    conn: duckdb.DuckDBPyConnection,
    *,
    bindings: list[tuple[Any, ...]],
    memberships: list[tuple[Any, ...]],
    links: list[tuple[Any, ...]],
) -> None:
    if bindings:
        conn.executemany("INSERT INTO lean_bindings VALUES (?, ?, ?, ?, ?, ?, ?)", bindings)
    if memberships:
        conn.executemany("INSERT INTO cluster_memberships VALUES (?, ?, ?)", memberships)
    if links:
        conn.executemany("INSERT INTO invariant_cluster_links VALUES (?, ?, ?)", links)


def _safe_rollback(conn: duckdb.DuckDBPyConnection) -> None:
    try:
        conn.execute("ROLLBACK")
    except duckdb.TransactionException:
        pass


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


def embed_db(
    conn: duckdb.DuckDBPyConnection,
    *,
    n_components: int = 128,
    provider: EmbeddingProvider | None = None,
) -> dict[str, int]:
    """Compute embeddings for predicates, canonical invariants and cluster centroids.

    All predicate embeddings, canonical embeddings, and cluster centroids are computed before any
    referencing row is deleted, so provider failures leave the database untouched. Because DuckDB
    implements `UPDATE` on `FLOAT[]` columns as `DELETE+INSERT` and its ART foreign-key index keeps
    child keys deleted inside the same transaction visible until commit, referencing rows
    (`invariant_cluster_links`, `cluster_memberships`, `lean_bindings`) are cleared in a committed
    transaction before the transactional staging `UPDATE` + restore sequence; if the update fails,
    it is rolled back and the saved child rows are re-inserted. With the default LSA provider,
    vectors are comparable only within one call of this function; dense frozen providers
    (`FastEmbedProvider`) keep canonical and new predicate embeddings comparable across runs.
    """
    pred_rows = conn.execute(
        """
        SELECT predicate_id, repo_id, commit_sha, file_path, line_start, line_end,
               source_kind, language, raw_expression, normalized_expr,
               context_snippet, variable_names
        FROM mined_predicates
        ORDER BY predicate_id ASC
        """
    ).fetchall()
    if not pred_rows:
        return {
            "embedded_predicates": 0,
            "embedded_canonicals": 0,
            "centroids": 0,
        }

    prov: EmbeddingProvider = provider or LocalLSAEmbeddingProvider(n_components=n_components)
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

    vectors = prov.fit_embed(cards)
    if len(vectors) != len(pred_ids):
        raise ValueError(
            f"Embedding provider returned {len(vectors)} vectors for {len(pred_ids)} predicates"
        )

    # Canonical invariants are embedded as queries into the same vector space.
    canon_rows = conn.execute(
        """
        SELECT invariant_id, name, structural_pattern, domains, summary,
               when_to_use, common_exceptions, inductive_helpers
        FROM canonical_invariants
        ORDER BY invariant_id ASC
        """
    ).fetchall()
    ci_vals: list[tuple[str, str, list[float]]] = []
    if canon_rows:
        ci_cards = [
            build_invariant_card(
                name=row[1],
                structural_pattern=row[2],
                domains=row[3] or [],
                summary=row[4],
                when_to_use=row[5] or [],
                common_exceptions=row[6] or [],
                inductive_helpers=row[7] or [],
            )
            for row in canon_rows
        ]
        if hasattr(prov, "embed_batch"):
            ci_vecs = prov.embed_batch(ci_cards)
        else:
            ci_vecs = [prov.embed_query(card) for card in ci_cards]
        ci_vals = [
            (row[0], prov.model_name, vec)
            for row, vec in zip(canon_rows, ci_vecs, strict=True)
        ]

    memberships = conn.execute("SELECT * FROM cluster_memberships").fetchall()
    links = conn.execute("SELECT * FROM invariant_cluster_links").fetchall()
    bindings = conn.execute("SELECT * FROM lean_bindings").fetchall()

    # Centroids of clusters that already exist (no-op right before a re-clustering).
    centroid_rows: list[tuple[str, list[float]]] = []
    if memberships:
        index = {pid: i for i, pid in enumerate(pred_ids)}
        members: dict[str, list[int]] = defaultdict(list)
        for cluster_id, predicate_id, _conf in memberships:
            if predicate_id in index:
                members[cluster_id].append(index[predicate_id])
        mat = np.asarray(vectors, dtype=np.float32)
        for cluster_id in sorted(members):
            centroid = mat[members[cluster_id]].mean(axis=0)
            norm = float(np.linalg.norm(centroid))
            if norm > 0:
                centroid = centroid / norm
            centroid_rows.append((cluster_id, centroid.astype(np.float32).tolist()))

    has_fk_rows = bool(links or memberships or bindings)
    if has_fk_rows:
        # Must commit before parent FLOAT[] UPDATEs (DuckDB FK MVCC limitation).
        conn.execute("BEGIN TRANSACTION")
        try:
            conn.execute("DELETE FROM invariant_cluster_links")
            conn.execute("DELETE FROM cluster_memberships")
            conn.execute("DELETE FROM lean_bindings")
            conn.execute("COMMIT")
        except BaseException:
            _safe_rollback(conn)
            raise

    conn.execute("BEGIN TRANSACTION")
    try:
        upsert_predicate_embeddings(conn, pred_ids, prov.model_name, vectors)
        if ci_vals:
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
        if centroid_rows:
            stage_update(
                conn,
                temp_table="_tmp_centroid",
                columns_ddl="id VARCHAR, vec FLOAT[]",
                rows=centroid_rows,
                update_sql="""
                    UPDATE invariant_clusters AS ic
                    SET centroid = t.vec
                    FROM _tmp_centroid AS t
                    WHERE ic.cluster_id = t.id
                """,
            )
        if has_fk_rows:
            _restore_fk_rows(conn, bindings=bindings, memberships=memberships, links=links)
        conn.execute("COMMIT")
    except BaseException:
        _safe_rollback(conn)
        if has_fk_rows:
            try:
                conn.execute("BEGIN TRANSACTION")
                _restore_fk_rows(conn, bindings=bindings, memberships=memberships, links=links)
                conn.execute("COMMIT")
            except BaseException:
                logger.exception("Failed restoring referencing rows after embed_db rollback")
                _safe_rollback(conn)
        raise

    return {
        "embedded_predicates": len(pred_ids),
        "embedded_canonicals": len(ci_vals),
        "centroids": len(centroid_rows),
    }


def embed_and_cluster_db(
    conn: duckdb.DuckDBPyConnection,
    *,
    n_components: int = 128,
    embedding_backend: str = "lsa",
    embedding_model: str = DEFAULT_FASTEMBED_MODEL,
    batch_size: int = 64,
    parallel: int | None = None,
    cluster_algorithm: str = "hdbscan",
    min_cluster_size: int | None = None,
    min_repos: int | None = None,
    min_distinct_exprs: int | None = None,
    k_neighbors: int = 20,
    min_similarity: float = 0.78,
    resolution: float = 1.5,
    threads: int = 0,
    auto_link: bool = False,
) -> dict[str, Any]:
    """Embed everything, then cluster predicates (HDBSCAN default or ANN+Leiden)."""
    eff_min_cluster_size, eff_min_repos, eff_min_distinct_exprs = _resolve_cluster_params(
        cluster_algorithm,
        min_cluster_size=min_cluster_size,
        min_repos=min_repos,
        min_distinct_exprs=min_distinct_exprs,
    )
    provider = create_embedding_provider(
        embedding_backend,
        n_components=n_components,
        model_name=embedding_model,
        threads=threads or None,
        batch_size=batch_size,
        parallel=parallel,
    )
    conn.execute("DELETE FROM invariant_cluster_links")
    conn.execute("DELETE FROM cluster_memberships")
    conn.execute("DELETE FROM invariant_clusters")

    embed_stats = embed_db(conn, n_components=n_components, provider=provider)
    cluster_stats = cluster_predicates(
        conn,
        algorithm=cluster_algorithm,
        min_cluster_size=eff_min_cluster_size,
        min_repos=eff_min_repos,
        min_distinct_exprs=eff_min_distinct_exprs,
        k_neighbors=k_neighbors,
        min_similarity=min_similarity,
        resolution=resolution,
        threads=threads,
    )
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


def _mine_one_entry(
    entry: CorpusEntry,
    *,
    clones_dir: Path,
    known_meta: dict[str, Any] | None,
    cap: int,
    max_files: int,
    clone_missing: bool,
    keep_clones: bool,
    clone_timeout: int,
) -> dict[str, Any]:
    """Worker-safe single-repository clone + mine step for `harvest_from_manifest`."""
    repo_dir = clones_dir / entry.slug
    try:
        if not _ensure_repo_commit(
            repo_dir,
            entry.url,
            entry.commit,
            clone_missing=clone_missing,
            timeout=clone_timeout,
        ):
            return {"status": "failed", "repo": entry.repo}

        meta: dict[str, Any] = dict(known_meta or {})
        if not meta:
            meta = {"repo_id": entry.repo_id, "url": entry.url}
        for key in ("license", "stars", "primary_lang"):
            if entry.extra.get(key) is not None and meta.get(key) is None:
                meta[key] = entry.extra[key]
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
            return {"status": "empty", "repo": entry.repo, "found": total}
        return {
            "status": "ok",
            "repo": entry.repo,
            "meta": meta,
            "preds": preds,
            "found": total,
            "kept": len(preds),
        }
    except Exception as exc:  # noqa: BLE001 — isolate worker repo failures
        logger.warning("Failed mining %s: %s", entry.repo, exc)
        return {"status": "failed", "repo": entry.repo, "error": str(exc)}
    finally:
        if not keep_clones:
            shutil.rmtree(repo_dir, ignore_errors=True)


def _ensure_canonical_loaded(conn: duckdb.DuckDBPyConnection, data_dir: Path) -> None:
    row = conn.execute("SELECT COUNT(*) FROM canonical_invariants").fetchone()
    if row and int(row[0]) == 0:
        _load_jsonl(conn, "canonical_invariants", data_dir / "canonical" / "canonical_invariants.jsonl")
    row_lb = conn.execute("SELECT COUNT(*) FROM lean_bindings").fetchone()
    if row_lb and int(row_lb[0]) == 0:
        _load_jsonl(conn, "lean_bindings", data_dir / "canonical" / "lean_bindings.jsonl")


def harvest_from_manifest(
    conn: duckdb.DuckDBPyConnection,
    *,
    manifest_path: Path | None = None,
    clones_dir: Path | None = None,
    data_dir: Path,
    embeddings_dir: Path | None = None,
    clone_missing: bool = True,
    keep_clones: bool = True,
    clone_timeout: int = 150,
    workers: int = 1,
    max_predicates_override: int | None = None,
    stage: str = "all",
    n_components: int = 128,
    embedding_backend: str = "lsa",
    embedding_model: str = DEFAULT_FASTEMBED_MODEL,
    batch_size: int = 64,
    parallel: int | None = None,
    cluster_algorithm: str = "hdbscan",
    min_cluster_size: int | None = None,
    min_repos: int | None = None,
    min_distinct_exprs: int | None = None,
    k_neighbors: int = 20,
    min_similarity: float = 0.78,
    resolution: float = 1.5,
    threads: int = 0,
) -> dict[str, Any]:
    """Mine, embed, and/or cluster a corpus into `conn` and export snapshots."""
    if stage not in ("all", "harvest", "embed", "cluster"):
        raise ValueError(f"Invalid stage: {stage!r}")

    report: dict[str, Any] = {"mined": {}, "skipped": {}, "empty": [], "failed": []}

    if stage in ("all", "harvest"):
        if manifest_path is None or clones_dir is None:
            raise ValueError("manifest_path and clones_dir are required for harvest stage")
        settings, entries = load_corpus_manifest(manifest_path)
        cap = (
            max_predicates_override
            if max_predicates_override is not None
            else int(settings.get("max_predicates_per_repo", DEFAULT_MAX_PREDICATES_PER_REPO))
        )
        max_files = int(settings.get("max_files_per_repo", DEFAULT_MAX_FILES))
        known = _known_repo_metadata(data_dir)
        clones_dir.mkdir(parents=True, exist_ok=True)

        to_mine: list[CorpusEntry] = []
        for entry in entries:
            if entry.skip:
                report["skipped"][entry.repo] = entry.skip
            else:
                to_mine.append(entry)

        # Resolve any missing metadata upfront sequentially only if not cached & not in manifest
        sampler: GitHubSampler | None = None
        try:
            for entry in to_mine:
                if entry.repo_id not in known and entry.extra.get("license") is None:
                    sampler = sampler or GitHubSampler()
                    try:
                        known[entry.repo_id] = sampler.fetch_repo_metadata(
                            entry.repo, domain_hint=entry.domain_hint
                        )
                    except (httpx.HTTPError, KeyError, RuntimeError) as exc:
                        logger.warning("No metadata for %s: %s", entry.repo, exc)
        finally:
            if sampler is not None:
                sampler.close()

        t0 = time.monotonic()
        done_count = 0
        total_mined_preds = 0
        if workers <= 1:
            for entry in to_mine:
                res = _mine_one_entry(
                    entry,
                    clones_dir=clones_dir,
                    known_meta=known.get(entry.repo_id),
                    cap=cap,
                    max_files=max_files,
                    clone_missing=clone_missing,
                    keep_clones=keep_clones,
                    clone_timeout=clone_timeout,
                )
                done_count += 1
                total_mined_preds += _record_mine_result(conn, report, res)
                if done_count % 25 == 0 or done_count == len(to_mine):
                    elapsed = time.monotonic() - t0
                    print(
                        f"[harvest] {done_count}/{len(to_mine)} repos, "
                        f"{total_mined_preds} predicates ({elapsed:.1f}s)",
                        file=sys.stderr,
                    )
        else:
            with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(
                        _mine_one_entry,
                        entry,
                        clones_dir=clones_dir,
                        known_meta=known.get(entry.repo_id),
                        cap=cap,
                        max_files=max_files,
                        clone_missing=clone_missing,
                        keep_clones=keep_clones,
                        clone_timeout=clone_timeout,
                    )
                    for entry in to_mine
                ]
                for fut in concurrent.futures.as_completed(futures):
                    res = fut.result()
                    done_count += 1
                    total_mined_preds += _record_mine_result(conn, report, res)
                    if done_count % 25 == 0 or done_count == len(to_mine):
                        elapsed = time.monotonic() - t0
                        print(
                            f"[harvest] {done_count}/{len(to_mine)} repos, "
                            f"{total_mined_preds} predicates ({elapsed:.1f}s)",
                            file=sys.stderr,
                        )

    _ensure_canonical_loaded(conn, data_dir)

    stats: dict[str, Any] = {}
    if stage == "all":
        stats = embed_and_cluster_db(
            conn,
            n_components=n_components,
            embedding_backend=embedding_backend,
            embedding_model=embedding_model,
            batch_size=batch_size,
            parallel=parallel,
            cluster_algorithm=cluster_algorithm,
            min_cluster_size=min_cluster_size,
            min_repos=min_repos,
            min_distinct_exprs=min_distinct_exprs,
            k_neighbors=k_neighbors,
            min_similarity=min_similarity,
            resolution=resolution,
            threads=threads,
        )
    elif stage == "embed":
        provider = create_embedding_provider(
            embedding_backend,
            n_components=n_components,
            model_name=embedding_model,
            threads=threads or None,
            batch_size=batch_size,
            parallel=parallel,
        )
        stats = embed_db(conn, n_components=n_components, provider=provider)
    elif stage == "cluster":
        eff_min_cluster_size, eff_min_repos, eff_min_distinct_exprs = _resolve_cluster_params(
            cluster_algorithm,
            min_cluster_size=min_cluster_size,
            min_repos=min_repos,
            min_distinct_exprs=min_distinct_exprs,
        )
        stats = cluster_predicates(
            conn,
            algorithm=cluster_algorithm,
            min_cluster_size=eff_min_cluster_size,
            min_repos=eff_min_repos,
            min_distinct_exprs=eff_min_distinct_exprs,
            k_neighbors=k_neighbors,
            min_similarity=min_similarity,
            resolution=resolution,
            threads=threads,
        )

    export_snapshots(conn, data_dir=data_dir, embeddings_dir=embeddings_dir)
    total_preds = conn.execute("SELECT COUNT(*) FROM mined_predicates").fetchone()
    total_repos = conn.execute("SELECT COUNT(*) FROM repos").fetchone()
    return {
        "stage": stage,
        "repos_in_db": int(total_repos[0]) if total_repos else 0,
        "total_predicates": int(total_preds[0]) if total_preds else 0,
        **stats,
        **report,
    }


def _record_mine_result(
    conn: duckdb.DuckDBPyConnection,
    report: dict[str, Any],
    res: dict[str, Any],
) -> int:
    status = res["status"]
    repo = res["repo"]
    if status == "failed":
        report["failed"].append(repo)
        return 0
    if status == "empty":
        report["empty"].append(repo)
        return 0
    upsert_repo(conn, res["meta"])
    insert_predicates(conn, res["preds"])
    report["mined"][repo] = {"found": res["found"], "kept": res["kept"]}
    return int(res["kept"])


def main(argv: list[str] | None = None) -> int:
    """`python -m invariant_miner.harvest`: discover, mine, embed, and/or cluster a corpus."""
    root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description="Discover, mine, embed, and cluster corpus.")
    parser.add_argument("--manifest", default=str(root / "data" / "corpus_manifest.json"))
    parser.add_argument("--data-dir", default=str(root / "data"))
    parser.add_argument("--clones-dir", default=None, help="Directory holding/receiving clones.")
    parser.add_argument("--embeddings-dir", default=None)
    parser.add_argument("--db-out", default=None, help="Optional persistent DuckDB path.")
    parser.add_argument("--no-clone", action="store_true", help="Fail instead of cloning.")
    parser.add_argument("--no-keep-clones", action="store_true", help="Delete clones after mining.")
    parser.add_argument("--clone-timeout", type=int, default=150)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--max-predicates-per-repo", type=int, default=None)
    parser.add_argument("--allow-partial", action="store_true", help="Exit 0 even if some clones fail.")
    parser.add_argument(
        "--stage",
        choices=("all", "harvest", "embed", "cluster"),
        default="all",
    )
    parser.add_argument("--embedding-backend", choices=("lsa", "fastembed"), default="lsa")
    parser.add_argument("--embedding-model", default=DEFAULT_FASTEMBED_MODEL)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--parallel", type=int, default=None)
    parser.add_argument("--cluster-algorithm", choices=("hdbscan", "leiden"), default="hdbscan")
    parser.add_argument(
        "--min-cluster-size",
        type=int,
        default=None,
        help="Minimum predicates per cluster (defaults: 12 for hdbscan, 5 for leiden).",
    )
    parser.add_argument(
        "--min-repos",
        type=int,
        default=None,
        help="Minimum distinct repos per non-Noise cluster (defaults: 1 for hdbscan, 2 for leiden).",
    )
    parser.add_argument(
        "--min-distinct-exprs",
        type=int,
        default=None,
        help=(
            "Minimum distinct normalized expressions per cluster "
            "(defaults: 1 for hdbscan, 3 for leiden)."
        ),
    )
    parser.add_argument("--k-neighbors", type=int, default=20)
    parser.add_argument("--min-similarity", type=float, default=0.78)
    parser.add_argument("--leiden-resolution", type=float, default=1.5)
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--discover-manifest", default=None, help="Write discovered manifest and exit.")
    parser.add_argument("--baseline-manifest", default=None)
    parser.add_argument("--target-repos", type=int, default=700)
    args = parser.parse_args(argv)

    if args.discover_manifest:
        sampler = GitHubSampler()
        try:
            payload = discover_permissive_repos(
                sampler,
                target_repos=args.target_repos,
                baseline_manifest=args.baseline_manifest,
            )
        finally:
            sampler.close()
        out_path = Path(args.discover_manifest)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {
                    "status": "discovered",
                    "manifest": str(out_path),
                    "repos": len(payload["repos"]),
                },
                indent=2,
            )
        )
        return 0

    data_dir = Path(args.data_dir)
    embeddings_dir = Path(args.embeddings_dir) if args.embeddings_dir else None

    if args.stage in ("all", "harvest") and not args.clones_dir:
        parser.error("--clones-dir is required for --stage all or --stage harvest")

    if args.db_out:
        conn = init_db(args.db_out)
    elif args.stage in ("embed", "cluster"):
        conn = rebuild_db(":memory:", data_dir=data_dir, embeddings_dir=embeddings_dir)
    else:
        conn = init_db(":memory:")

    try:
        report = harvest_from_manifest(
            conn,
            manifest_path=Path(args.manifest),
            clones_dir=Path(args.clones_dir) if args.clones_dir else None,
            data_dir=data_dir,
            embeddings_dir=embeddings_dir,
            clone_missing=not args.no_clone,
            keep_clones=not args.no_keep_clones,
            clone_timeout=args.clone_timeout,
            workers=args.workers,
            max_predicates_override=args.max_predicates_per_repo,
            stage=args.stage,
            embedding_backend=args.embedding_backend,
            embedding_model=args.embedding_model,
            batch_size=args.batch_size,
            parallel=args.parallel,
            cluster_algorithm=args.cluster_algorithm,
            min_cluster_size=args.min_cluster_size,
            min_repos=args.min_repos,
            min_distinct_exprs=args.min_distinct_exprs,
            k_neighbors=args.k_neighbors,
            min_similarity=args.min_similarity,
            resolution=args.leiden_resolution,
            threads=args.threads,
        )
    finally:
        conn.close()
    # Keep stdout compact for huge manifests when reporting stats
    summary = {k: v for k, v in report.items() if k != "mined"}
    summary["mined_repo_count"] = len(report["mined"])
    summary["failed_count"] = len(report["failed"])
    summary["empty_count"] = len(report["empty"])
    summary["skipped_count"] = len(report["skipped"])
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 1 if (report["failed"] and not args.allow_partial) else 0


if __name__ == "__main__":
    sys.exit(main())
