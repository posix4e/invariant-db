"""End-to-end repository harvest, normalization, embedding, and clustering runner."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

import duckdb
import httpx

from invariant_miner.clustering import cluster_predicates, link_clusters_to_canonical
from invariant_miner.diff_miner import mine_git_repo_bugfix_diffs
from invariant_miner.embeddings import (
    LocalLSAEmbeddingProvider,
    upsert_predicate_embeddings,
)
from invariant_miner.extractors import EXT_LANGUAGE, extract_predicates_from_text
from invariant_miner.models import MinedPredicate
from invariant_miner.normalizer import build_invariant_card, build_predicate_card, enrich_predicate
from invariant_miner.sampler import (
    STRATIFIED_SEED_TARGETS,
    GitHubSampler,
    RepoTarget,
    is_permissive_license,
    upsert_repo,
)
from invariant_miner.snapshots import export_snapshots, load_snapshots

SKIP_DIRS = frozenset(
    {
        ".git",
        ".lake",
        ".venv",
        "node_modules",
        "target",
        "dist",
        "build",
        "vendor",
        "third_party",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
    }
)


def _git_head_sha(repo_dir: Path) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    if proc.returncode == 0:
        return proc.stdout.strip()
    return None


def clone_repo(url: str, dest: Path, depth: int = 10) -> bool:
    """Shallow-clone a public repository cleanly."""
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    try:
        proc = subprocess.run(
            ["git", "clone", "--quiet", f"--depth={depth}", url, str(dest)],
            capture_output=True,
            text=True,
            check=False,
            timeout=90,
        )
    except subprocess.TimeoutExpired:
        shutil.rmtree(dest, ignore_errors=True)
        return False
    return proc.returncode == 0


def mine_local_repo(
    repo_dir: Path,
    *,
    repo_id: str,
    license_spdx: str | None,
    max_files: int = 800,
    max_file_bytes: int = 250_000,
    mine_diffs: bool = True,
) -> list[MinedPredicate]:
    """Extract source predicates and bug-fix diff guards from a cloned repo."""
    permissive = is_permissive_license(license_spdx)
    commit_sha = _git_head_sha(repo_dir)
    collected: dict[str, MinedPredicate] = {}

    file_count = 0
    for path in sorted(repo_dir.rglob("*")):
        if file_count >= max_files:
            break
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        if ext not in EXT_LANGUAGE:
            continue
        try:
            if path.stat().st_size > max_file_bytes:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        file_count += 1
        rel_path = str(path.relative_to(repo_dir))
        for pred in extract_predicates_from_text(
            text,
            repo_id=repo_id,
            rel_path=rel_path,
            commit_sha=commit_sha,
            is_permissive=permissive,
        ):
            enriched = enrich_predicate(pred)
            collected.setdefault(enriched.predicate_id, enriched)

    if mine_diffs:
        for pred in mine_git_repo_bugfix_diffs(
            repo_dir,
            repo_id=repo_id,
            is_permissive=permissive,
            max_commits=20,
        ):
            enriched = enrich_predicate(pred)
            collected.setdefault(enriched.predicate_id, enriched)

    return list(collected.values())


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


def embed_and_cluster_db(
    conn: duckdb.DuckDBPyConnection,
    *,
    n_components: int = 128,
    min_cluster_size: int = 12,
) -> dict[str, Any]:
    """Compute local LSA embeddings for mined predicates + canonicals and run HDBSCAN."""
    # Clear dependent FK rows first so DuckDB allows UPDATE on mined_predicates / canonical_invariants
    conn.execute("DELETE FROM invariant_cluster_links")
    conn.execute("DELETE FROM cluster_memberships")
    conn.execute("DELETE FROM invariant_clusters")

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

    if cards:
        vectors = provider.fit_embed(cards)
        upsert_predicate_embeddings(conn, pred_ids, provider.model_name, vectors)

        # Also embed canonical_invariants into the same vector space (temp-disable bindings FK via delete+reload or safe update)
        canon_rows = conn.execute(
            """
            SELECT invariant_id, name, structural_pattern, domains, summary,
                   when_to_use, common_exceptions, inductive_helpers
            FROM canonical_invariants
            ORDER BY invariant_id ASC
            """
        ).fetchall()
        if canon_rows:
            bindings_backup = conn.execute("SELECT * FROM lean_bindings").fetchall()
            conn.execute("DELETE FROM lean_bindings")
            conn.execute("CREATE TEMP TABLE IF NOT EXISTS _tmp_ci_emb (id VARCHAR, model VARCHAR, vec FLOAT[])")
            conn.execute("DELETE FROM _tmp_ci_emb")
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
            conn.executemany("INSERT INTO _tmp_ci_emb VALUES (?, ?, ?)", ci_vals)
            conn.execute(
                """
                UPDATE canonical_invariants AS ci
                SET embedding_model = t.model,
                    embedding = t.vec
                FROM _tmp_ci_emb AS t
                WHERE ci.invariant_id = t.id
                """
            )
            if bindings_backup:
                conn.executemany(
                    "INSERT INTO lean_bindings VALUES (?, ?, ?, ?, ?, ?, ?)",
                    bindings_backup,
                )

    cluster_stats = cluster_predicates(conn, min_cluster_size=min_cluster_size)
    linked = link_clusters_to_canonical(conn)
    return {
        "embedded_predicates": len(pred_ids),
        **cluster_stats,
        "linked_clusters": linked,
    }


def run_harvest(
    conn: duckdb.DuckDBPyConnection,
    *,
    work_dir: Path,
    data_dir: Path,
    embeddings_dir: Path | None = None,
    targets: tuple[RepoTarget, ...] = STRATIFIED_SEED_TARGETS,
    search_queries: tuple[tuple[str, str], ...] = (),
    max_search_per_query: int = 5,
    max_predicates_per_repo: int = 800,
) -> dict[str, Any]:
    """Run full harvest against public GitHub repos and export snapshots."""
    load_snapshots(conn, data_dir=data_dir)
    sampler = GitHubSampler()
    work_dir.mkdir(parents=True, exist_ok=True)

    repo_records: dict[str, dict[str, Any]] = {}
    logger = logging.getLogger(__name__)
    try:
        for tgt in targets:
            try:
                meta = sampler.fetch_repo_metadata(
                    tgt.full_name,
                    domain_hint=tgt.domain_hint,
                    fallback_lang=tgt.primary_lang,
                )
                repo_records[meta["repo_id"]] = meta
            except (httpx.HTTPError, KeyError, RuntimeError) as exc:
                logger.warning("Skipping %s: %s", tgt.full_name, exc)

        for q, dom in search_queries:
            try:
                found = sampler.search_repos(q, domain_hint=dom, per_page=max_search_per_query)
                for meta in found:
                    repo_records.setdefault(meta["repo_id"], meta)
            except (httpx.HTTPError, KeyError, RuntimeError) as exc:
                logger.warning("Search failed for %r: %s", q, exc)
    finally:
        sampler.close()

    cloned_repos = 0
    for repo_id, meta in repo_records.items():
        upsert_repo(conn, meta)
        slug = repo_id.replace("gh:", "").replace("/", "__")
        repo_dir = work_dir / slug
        if not clone_repo(meta["url"], repo_dir, depth=10):
            continue
        cloned_repos += 1
        preds = mine_local_repo(
            repo_dir,
            repo_id=repo_id,
            license_spdx=meta.get("license"),
        )
        if len(preds) > max_predicates_per_repo:
            # Keep deterministic high-signal slice: prioritize formal_spec/sql/property/bugfix
            priority = {"formal_spec": 0, "sql_constraint": 1, "property_test": 2, "bugfix_diff": 3, "runtime_guard": 4}
            preds.sort(key=lambda p: (priority.get(p.source_kind, 5), p.predicate_id))
            preds = preds[:max_predicates_per_repo]
        insert_predicates(conn, preds)
        shutil.rmtree(repo_dir, ignore_errors=True)

    stats = embed_and_cluster_db(conn)
    export_snapshots(conn, data_dir=data_dir, embeddings_dir=embeddings_dir)

    total_preds = conn.execute("SELECT COUNT(*) FROM mined_predicates").fetchone()
    total_repos = conn.execute("SELECT COUNT(*) FROM repos").fetchone()
    return {
        "repos_in_db": int(total_repos[0]) if total_repos else 0,
        "repos_cloned": cloned_repos,
        "total_predicates": int(total_preds[0]) if total_preds else 0,
        **stats,
    }
