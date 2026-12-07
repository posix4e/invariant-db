"""Unit tests for the Stage 1 scaling pipeline (FastEmbed, ANN+Leiden, discovery, parallel harvest)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from invariant_miner.clustering import (
    assign_to_existing_clusters,
    cluster_predicates,
    cluster_predicates_leiden,
    dedupe_for_clustering,
)
from invariant_miner.db import init_db
from invariant_miner.diff_miner import run_git
from invariant_miner.embeddings import (
    DEFAULT_FASTEMBED_MODEL,
    FastEmbedProvider,
    LocalLSAEmbeddingProvider,
    create_embedding_provider,
    upsert_predicate_embeddings,
)
from invariant_miner.harvest import harvest_from_manifest
from invariant_miner.models import MinedPredicate
from invariant_miner.sampler import GitHubSampler, discover_permissive_repos


def test_run_git_sets_noninteractive_and_lfs_skip_env(tmp_path: Path) -> None:
    """`run_git` disables terminal prompts and LFS smudges."""
    with patch("invariant_miner.diff_miner.subprocess.run") as mock_run:
        mock_run.return_value = SimpleNamespace(returncode=0, stdout="ok\n")
        out = run_git(tmp_path, "status")
    assert out == "ok\n"
    env = mock_run.call_args.kwargs["env"]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_LFS_SKIP_SMUDGE"] == "1"


def test_create_embedding_provider_and_fastembed_dedupe() -> None:
    """`create_embedding_provider` returns LSA by default and FastEmbed dedupes identical cards."""
    assert DEFAULT_FASTEMBED_MODEL == "sentence-transformers/all-MiniLM-L6-v2"
    lsa = create_embedding_provider("lsa", n_components=16)
    assert isinstance(lsa, LocalLSAEmbeddingProvider)
    with pytest.raises(ValueError, match="Unsupported embedding backend"):
        create_embedding_provider("unknown-backend")

    calls: list[tuple[list[str], int | None]] = []

    class FakeTextEmbedding:
        def __init__(self, model_name: str, **_kwargs: object) -> None:
            self.model_name = model_name

        def embed(
            self, texts: list[str], batch_size: int = 64, parallel: int | None = None
        ) -> list[np.ndarray]:
            del batch_size
            calls.append((list(texts), parallel))
            # Give distinct vectors per length/text so order restoration is explicitly checked.
            return [
                np.array([float(len(t)), float(i + 1), 0.0, 0.0], dtype=np.float32)
                for i, t in enumerate(texts)
            ]

    fake_mod = ModuleType("fastembed")
    fake_mod.TextEmbedding = FakeTextEmbedding  # type: ignore[attr-defined]
    with patch.dict(sys.modules, {"fastembed": fake_mod}):
        prov = FastEmbedProvider(model_name=DEFAULT_FASTEMBED_MODEL, batch_size=32, parallel=4)
        vecs = prov.fit_embed(["long_expr > 0", "b > 0", "long_expr > 0"])
        qvec = prov.embed_query("b > 0")

    assert len(calls) == 2
    assert calls[0] == (["b > 0", "long_expr > 0"], 4)  # length-sorted + deduplicated
    assert vecs[0] == vecs[2]
    assert vecs[1] == qvec  # original order preserved despite length-sorting
    assert np.isclose(np.linalg.norm(vecs[0]), 1.0)
    assert np.isclose(np.linalg.norm(qvec), 1.0)


def test_upsert_predicate_embeddings_chunks_cleanly() -> None:
    """Chunked upserts update all predicates without touching other columns."""
    conn = init_db(":memory:")
    conn.execute(
        "INSERT INTO repos (repo_id, url, license) VALUES ('gh:a/b', 'https://github.com/a/b', 'MIT')"
    )
    preds = [
        ("p1", "gh:a/b", "src/a.rs", "runtime_guard", "Rust", "a > 0", "a > 0"),
        ("p2", "gh:a/b", "src/b.rs", "runtime_guard", "Rust", "b > 0", "b > 0"),
        ("p3", "gh:a/b", "src/c.rs", "runtime_guard", "Rust", "c > 0", "c > 0"),
    ]
    conn.executemany(
        """
        INSERT INTO mined_predicates
            (predicate_id, repo_id, file_path, source_kind, language, raw_expression, normalized_expr)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        preds,
    )
    updated = upsert_predicate_embeddings(
        conn,
        ["p1", "p2", "p3"],
        "test-model",
        [[1.0, 0.0], [0.0, 1.0], [0.6, 0.8]],
        chunk_size=2,
    )
    assert updated == 3
    rows = conn.execute(
        "SELECT predicate_id, embedding_model, length(embedding) FROM mined_predicates ORDER BY predicate_id"
    ).fetchall()
    assert rows == [("p1", "test-model", 2), ("p2", "test-model", 2), ("p3", "test-model", 2)]


def _seed_cluster_db() -> object:
    conn = init_db(":memory:")
    for r in ("gh:r1/a", "gh:r2/b", "gh:r3/c", "gh:mono/d"):
        conn.execute(
            "INSERT INTO repos (repo_id, url, license) VALUES (?, ?, 'MIT')",
            [r, f"https://github.com/{r[3:]}"],
        )
    # Two clear multi-repo themes + one single-repo cluster (should become Noise when min_repos=2)
    rows: list[tuple[str, str, str, str, str, list[str], list[float]]] = []
    for i in range(6):
        repo = ("gh:r1/a", "gh:r2/b", "gh:r3/c")[i % 3]
        expr = f"amount_{i} <= balance_{i}"
        rows.append(
            (
                f"bal_{i}",
                repo,
                f"src/ledger_{i}.rs",
                expr,
                f"amount_{i} <= balance",
                ["amount", "balance"],
                [1.0, 0.05 * i, 0.0, 0.0],
            )
        )
    for i in range(6):
        repo = "gh:mono/d"
        expr = f"mono_{i} == 0"
        rows.append(
            (
                f"mono_{i}",
                repo,
                f"src/mono_{i}.rs",
                expr,
                f"mono_{i} == 0",
                ["mono"],
                [0.0, 0.0, 1.0, 0.02 * i],
            )
        )
    for pid, repo, path, raw, norm, vnames, vec in rows:
        vec_arr = np.asarray(vec, dtype=np.float32)
        vec_list = (vec_arr / np.linalg.norm(vec_arr)).tolist()
        conn.execute(
            """
            INSERT INTO mined_predicates (
                predicate_id, repo_id, file_path, source_kind, language,
                raw_expression, normalized_expr, variable_names, embedding_model, embedding
            )
            VALUES (?, ?, ?, 'runtime_guard', 'Rust', ?, ?, ?, 'test', ?)
            """,
            [pid, repo, path, raw, norm, vnames, vec_list],
        )
    return conn


def test_dedupe_and_leiden_cross_repo_gating_and_incremental_assign() -> None:
    """Leiden clusters keep multi-repo groups, flag single-repo groups Noise, and support assignment."""
    mat = np.array([[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]], dtype=np.float32)
    dedup = dedupe_for_clustering(
        ["p1", "p2", "p3"],
        ["r1", "r2", "r1"],
        ["a <= b", "c == d", "A <= B"],
        mat,
    )
    assert dedup.keys == ["a <= b", "c == d"]
    assert dedup.member_groups == [[0, 2], [1]]

    pytest.importorskip("hnswlib")
    pytest.importorskip("igraph")
    pytest.importorskip("leidenalg")

    conn = _seed_cluster_db()
    stats = cluster_predicates_leiden(
        conn,
        min_cluster_size=4,
        min_repos=2,
        min_distinct_exprs=3,
        k_neighbors=5,
        min_similarity=0.8,
        resolution=1.0,
    )
    assert stats["tier2_clusters"] == 1
    assert stats["noise_clusters"] == 1
    assert stats["clusters"] == 2
    assert stats["memberships"] == 12

    visible = conn.execute(
        "SELECT cluster_id, member_count FROM v_agent_unmapped_clusters"
    ).fetchall()
    assert len(visible) == 1
    assert visible[0][1] == 6

    # Verify dispatch through cluster_predicates(..., algorithm="leiden")
    stats2 = cluster_predicates(
        conn,
        algorithm="leiden",
        min_cluster_size=4,
        min_repos=2,
        min_distinct_exprs=3,
        k_neighbors=5,
        min_similarity=0.8,
        resolution=1.0,
    )
    assert stats2 == stats

    # Insert an unclustered near-neighbor + a far outlier and test incremental assignment
    conn.execute(
        """
        INSERT INTO mined_predicates (
            predicate_id, repo_id, file_path, source_kind, language,
            raw_expression, normalized_expr, variable_names, embedding_model, embedding
        )
        VALUES
            ('near_1', 'gh:r1/a', 'src/n.rs', 'runtime_guard', 'Rust',
             'draw <= balance', 'draw <= balance', ['draw', 'balance'], 'test', [0.99, 0.14, 0.0, 0.0]),
            ('far_1', 'gh:r2/b', 'src/f.rs', 'runtime_guard', 'Rust',
             'z == 42', 'z == 42', ['z'], 'test', [0.0, 0.0, 0.0, 1.0])
        """
    )
    inc = assign_to_existing_clusters(conn, assign_threshold=0.85)
    assert inc == {"assigned": 1, "unassigned": 1}
    new_count = conn.execute(
        "SELECT member_count FROM v_agent_unmapped_clusters"
    ).fetchone()
    assert new_count == (7,)


def test_discover_permissive_repos_filters_and_dedupes(tmp_path: Path) -> None:
    """Repo discovery merges baseline, drops non-permissive/archived/forks, and deduplicates."""
    baseline = tmp_path / "base.json"
    baseline.write_text(
        json.dumps({"repos": [{"repo": "org/base", "domain_hint": "ledger", "commit": "a" * 40}]}),
        encoding="utf-8",
    )

    class FakeSampler:
        def search_repos(
            self, query: str, domain_hint: str = "general", per_page: int = 10, page: int = 1
        ) -> list[dict[str, object]]:
            del query, per_page
            if page > 1:
                return []
            return [
                {
                    "repo_id": "gh:org/base",
                    "full_name": "org/base",
                    "url": "https://github.com/org/base",
                    "primary_lang": "Rust",
                    "license": "MIT",
                    "stars": 100,
                    "archived": False,
                    "fork": False,
                    "domain_hint": domain_hint,
                },
                {
                    "repo_id": "gh:org/gpl",
                    "full_name": "org/gpl",
                    "url": "https://github.com/org/gpl",
                    "primary_lang": "Go",
                    "license": "GPL-3.0",
                    "stars": 500,
                    "archived": False,
                    "fork": False,
                    "domain_hint": domain_hint,
                },
                {
                    "repo_id": "gh:org/archived",
                    "full_name": "org/archived",
                    "url": "https://github.com/org/archived",
                    "primary_lang": "Go",
                    "license": "Apache-2.0",
                    "stars": 500,
                    "archived": True,
                    "fork": False,
                    "domain_hint": domain_hint,
                },
                {
                    "repo_id": "gh:org/good1",
                    "full_name": "org/good1",
                    "url": "https://github.com/org/good1",
                    "primary_lang": "Rust",
                    "license": "MIT",
                    "stars": 400,
                    "archived": False,
                    "fork": False,
                    "domain_hint": domain_hint,
                },
            ]

    sampler: GitHubSampler = FakeSampler()  # type: ignore[assignment]
    out = discover_permissive_repos(
        sampler,
        target_repos=10,
        baseline_manifest=baseline,
        queries=(("storage", "database stars:>10", 10),),
        search_sleep_seconds=0.0,
    )
    repos = [r["repo"] for r in out["repos"]]
    assert repos == ["org/base", "org/good1"]
    assert out["repos"][1]["license"] == "MIT"


def _init_git_repo(repo_dir: Path, code: str) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    (repo_dir / "LICENSE").write_text(
        "MIT License\n\nPermission is hereby granted, free of charge", encoding="utf-8"
    )
    (repo_dir / "main.py").write_text(code, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


def test_parallel_and_staged_harvest_from_local_clones(tmp_path: Path) -> None:
    """Workers=2 and harvest -> embed -> cluster stages run cleanly end-to-end."""
    clones_dir = tmp_path / "clones"
    data_dir = tmp_path / "data"
    repo_root = Path(__file__).resolve().parents[2]
    (data_dir / "canonical").mkdir(parents=True, exist_ok=True)
    for fname in ("canonical_invariants.jsonl", "lean_bindings.jsonl"):
        (data_dir / "canonical" / fname).write_text(
            (repo_root / "data" / "canonical" / fname).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    sha1 = _init_git_repo(
        clones_dir / "org__one",
        "def f(a, b):\n    assert a > 0\n    assert a <= b\n    assert b >= 1\n",
    )
    sha2 = _init_git_repo(
        clones_dir / "org__two",
        "def g(x, y):\n    assert x > 0\n    assert x <= y\n    assert y >= 1\n",
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 2,
                "repos": [
                    {
                        "repo": "org/one",
                        "domain_hint": "ledger",
                        "commit": sha1,
                        "license": "MIT",
                    },
                    {
                        "repo": "org/two",
                        "domain_hint": "ledger",
                        "commit": sha2,
                        "license": "MIT",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    conn = init_db(tmp_path / "test.duckdb")
    try:
        r_harvest = harvest_from_manifest(
            conn,
            manifest_path=manifest,
            clones_dir=clones_dir,
            data_dir=data_dir,
            clone_missing=False,
            workers=2,
            stage="harvest",
        )
        assert r_harvest["repos_in_db"] == 2
        assert r_harvest["total_predicates"] >= 4
        assert isinstance(MinedPredicate.model_fields, dict)

        r_embed = harvest_from_manifest(
            conn,
            data_dir=data_dir,
            stage="embed",
            embedding_backend="lsa",
            n_components=16,
        )
        assert r_embed["embedded_predicates"] == r_harvest["total_predicates"]

        has_scale = all(
            importlib.util.find_spec(pkg) is not None for pkg in ("hnswlib", "igraph", "leidenalg")
        )
        r_cluster = harvest_from_manifest(
            conn,
            data_dir=data_dir,
            stage="cluster",
            cluster_algorithm="leiden" if has_scale else "hdbscan",
            min_cluster_size=2,
            min_repos=2,
            min_distinct_exprs=2,
            k_neighbors=4,
            min_similarity=0.1,
        )
        assert r_cluster["clusters"] >= 1
    finally:
        conn.close()


def test_staged_cluster_resolves_leiden_and_hdbscan_defaults(tmp_path: Path) -> None:
    """`harvest_from_manifest(..., stage='cluster')` resolves algorithm-specific defaults."""
    data_dir = tmp_path / "data"
    (data_dir / "canonical").mkdir(parents=True)
    for fname in ("canonical_invariants.jsonl", "lean_bindings.jsonl"):
        (data_dir / "canonical" / fname).write_text("", encoding="utf-8")

    conn = init_db(":memory:")
    try:
        with (
            patch("invariant_miner.harvest.cluster_predicates", return_value={"clusters": 0}) as m,
            patch("invariant_miner.harvest.export_snapshots"),
        ):
            harvest_from_manifest(
                conn, data_dir=data_dir, stage="cluster", cluster_algorithm="leiden"
            )
            assert (
                m.call_args.kwargs["min_cluster_size"],
                m.call_args.kwargs["min_repos"],
                m.call_args.kwargs["min_distinct_exprs"],
            ) == (5, 2, 3)

            harvest_from_manifest(
                conn,
                data_dir=data_dir,
                stage="cluster",
                cluster_algorithm="leiden",
                min_cluster_size=8,
                min_repos=3,
                min_distinct_exprs=4,
            )
            assert (
                m.call_args.kwargs["min_cluster_size"],
                m.call_args.kwargs["min_repos"],
                m.call_args.kwargs["min_distinct_exprs"],
            ) == (8, 3, 4)

            harvest_from_manifest(
                conn, data_dir=data_dir, stage="cluster", cluster_algorithm="hdbscan"
            )
            assert (
                m.call_args.kwargs["min_cluster_size"],
                m.call_args.kwargs["min_repos"],
                m.call_args.kwargs["min_distinct_exprs"],
            ) == (12, 1, 1)
    finally:
        conn.close()
