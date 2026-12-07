"""Tests for corpus manifest loading, file sampling, de-duplication, capping and licenses."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import duckdb
import pytest

from invariant_miner.db import init_db
from invariant_miner.extractors import is_excluded_path
from invariant_miner.harvest import (
    _ensure_repo_commit,
    _git_head_sha,
    _resolve_cluster_params,
    dedupe_predicates,
    embed_and_cluster_db,
    embed_db,
    list_source_files,
    stratified_cap,
)
from invariant_miner.harvest import (
    main as harvest_main,
)
from invariant_miner.models import MinedPredicate
from invariant_miner.sampler import (
    classify_license_text,
    detect_license_from_tree,
    is_permissive_license,
    load_corpus_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _pred(pid: str, path: str, norm: str, kind: str = "runtime_guard") -> MinedPredicate:
    return MinedPredicate(
        predicate_id=pid,
        repo_id="r",
        file_path=path,
        line_start=1,
        line_end=1,
        source_kind=kind,
        language="Rust",
        raw_expression=norm,
        normalized_expr=norm,
    )


def test_dedupe_prefers_the_most_informative_kind() -> None:
    """One row per normalized expression; bug-fix and spec rows win over plain guards."""
    preds = [
        _pred("p1", "src/a.rs", "a <= b"),
        _pred("p2", "src/b.rs", "a <= b", kind="bugfix_diff"),
        _pred("p3", "src/c.rs", "x == y"),
        _pred("p4", "src/d.rs", "x == y"),
    ]
    kept = {p.normalized_expr: p for p in dedupe_predicates(preds)}
    assert len(kept) == 2
    assert kept["a <= b"].predicate_id == "p2"
    assert kept["x == y"].predicate_id == "p3"


def test_stratified_cap_spreads_across_directories() -> None:
    """The cap keeps every directory represented instead of an alphabetical prefix."""
    preds = [_pred(f"a{i:03d}", f"pkg/a/x/f{i}.rs", f"a{i} > 0") for i in range(50)]
    preds += [_pred(f"b{i:03d}", f"pkg/b/y/f{i}.rs", f"b{i} > 0") for i in range(5)]
    preds += [_pred(f"c{i:03d}", f"pkg/c/z/f{i}.rs", f"c{i} > 0") for i in range(5)]
    kept = stratified_cap(preds, 12)
    assert len(kept) == 12
    by_dir = {d: sum(1 for p in kept if p.file_path.startswith(f"pkg/{d}/")) for d in "abc"}
    assert by_dir == {"a": 4, "b": 4, "c": 4}
    assert stratified_cap(preds, 12) == kept  # deterministic
    assert len(stratified_cap(preds[:3], 12)) == 3


def test_list_source_files_samples_evenly_and_honours_excludes(tmp_path: Path) -> None:
    """Excluded globs, vendored and generated files are skipped; oversize trees are strided."""
    for name in ("a", "m", "z"):
        d = tmp_path / "src" / name
        d.mkdir(parents=True)
        for i in range(10):
            (d / f"f{i}.rs").write_text("fn f() {}\n")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "node_modules" / "x" / "i.js").write_text("x\n")
    (tmp_path / "src" / "a" / "api.pb.go").write_text("package a\n")
    (tmp_path / "src" / "a" / "notes.txt").write_text("n\n")

    everything = list_source_files(tmp_path)
    assert len(everything) == 30
    assert all(not f.startswith("node_modules") and not f.endswith(".pb.go") for f in everything)

    assert len(list_source_files(tmp_path, exclude=("src/m/**",))) == 20

    sampled = list_source_files(tmp_path, max_files=6)
    assert len(sampled) == 6
    assert {f.split("/")[1] for f in sampled} == {"a", "m", "z"}


def test_license_classification_is_conservative(tmp_path: Path) -> None:
    """Titles decide; source-available text is never classified as permissive."""
    mpl = "Mozilla Public License, version 2.0\n\n1. Definitions ... GNU Affero General Public License"
    assert classify_license_text(mpl) == "MPL-2.0"
    assert (
        classify_license_text("MIT License\n\nPermission is hereby granted, free of charge")
        == "MIT"
    )
    assert classify_license_text("Business Source License 1.1\n...Apache License, Version 2.0") == (
        "BUSL-1.1"
    )
    mixed = "Permission is hereby granted, free of charge ... subject to the Commons Clause"
    assert classify_license_text(mixed) is None
    assert classify_license_text("Some bespoke terms") is None
    assert is_permissive_license("PostgreSQL") is True
    assert is_permissive_license("BUSL-1.1") is False
    assert is_permissive_license("MPL-2.0") is False

    (tmp_path / "LICENSE").write_text("Apache License\nVersion 2.0, January 2004\n")
    assert detect_license_from_tree(tmp_path) == "Apache-2.0"
    assert detect_license_from_tree(tmp_path / "missing") is None


def test_committed_corpus_manifest_is_well_formed() -> None:
    """Every mined repository is pinned to a full commit SHA; skips carry a reason."""
    settings, entries = load_corpus_manifest(REPO_ROOT / "data" / "corpus_manifest.json")
    assert settings["max_predicates_per_repo"] > 0
    assert len({e.repo for e in entries}) == len(entries)
    for entry in entries:
        assert entry.repo.count("/") == 1
        if entry.skip:
            assert len(entry.skip) > 10
        else:
            assert entry.commit and len(entry.commit) == 40
    raw = json.loads((REPO_ROOT / "data" / "corpus_manifest.json").read_text())
    assert [r["repo"].lower() for r in raw["repos"]] == sorted(
        r["repo"].lower() for r in raw["repos"]
    )


def test_is_excluded_path_handles_double_star_zero_segments() -> None:
    """`**/` globs match zero or more directories, including top-level paths."""
    assert is_excluded_path("lib/foo.sol", ("**/lib/**",)) is True
    assert is_excluded_path("a/lib/foo.sol", ("**/lib/**",)) is True
    assert is_excluded_path("mylib/foo.sol", ("**/lib/**",)) is False
    assert is_excluded_path("pkg/testserver_a.go", ("pkg/**/testserver*.go",)) is True
    assert is_excluded_path("pkg/sub/testserver_a.go", ("pkg/**/testserver*.go",)) is True
    assert is_excluded_path("api.pb.go", ("**/*.pb.go",)) is True


def test_ensure_repo_commit_checks_reused_clone_head(tmp_path: Path) -> None:
    """Reused clones must match the pinned manifest commit or be checked out cleanly."""
    origin = tmp_path / "origin"
    origin.mkdir()

    def git(cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    git(origin, "init", "-q", "-b", "main", ".")
    (origin / "f.rs").write_text("fn f() {}\n")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "c1")
    c1 = _git_head_sha(origin)
    assert c1 is not None

    (origin / "f.rs").write_text("fn g() {}\n")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "c2")
    c2 = _git_head_sha(origin)
    assert c2 is not None and c2 != c1

    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", f"file://{origin}", str(clone)], check=True)
    assert _ensure_repo_commit(clone, f"file://{origin}", c2, clone_missing=False) is True
    assert _ensure_repo_commit(clone, f"file://{origin}", c1, clone_missing=False) is False
    assert _ensure_repo_commit(clone, f"file://{origin}", c1, clone_missing=True) is True
    assert _git_head_sha(clone) == c1


def test_resolve_cluster_params_and_cli_defaults(tmp_path: Path) -> None:
    """Leiden defaults to (5, 2, 3), HDBSCAN to (12, 1, 1), and explicit overrides win."""
    assert _resolve_cluster_params(
        "leiden", min_cluster_size=None, min_repos=None, min_distinct_exprs=None
    ) == (5, 2, 3)
    assert _resolve_cluster_params(
        "hdbscan", min_cluster_size=None, min_repos=None, min_distinct_exprs=None
    ) == (12, 1, 1)
    assert _resolve_cluster_params(
        "leiden", min_cluster_size=9, min_repos=1, min_distinct_exprs=4
    ) == (9, 1, 4)
    with pytest.raises(ValueError, match="Unsupported clustering algorithm"):
        _resolve_cluster_params(
            "unknown", min_cluster_size=None, min_repos=None, min_distinct_exprs=None
        )

    conn = init_db(":memory:")
    try:
        with patch("invariant_miner.harvest.cluster_predicates", return_value={"clusters": 0}) as m:
            embed_and_cluster_db(conn, cluster_algorithm="leiden")
            assert (
                m.call_args.kwargs["min_cluster_size"],
                m.call_args.kwargs["min_repos"],
                m.call_args.kwargs["min_distinct_exprs"],
            ) == (5, 2, 3)

            embed_and_cluster_db(conn, cluster_algorithm="hdbscan")
            assert (
                m.call_args.kwargs["min_cluster_size"],
                m.call_args.kwargs["min_repos"],
                m.call_args.kwargs["min_distinct_exprs"],
            ) == (12, 1, 1)

            embed_and_cluster_db(
                conn,
                cluster_algorithm="leiden",
                min_cluster_size=7,
                min_repos=4,
                min_distinct_exprs=6,
            )
            assert (
                m.call_args.kwargs["min_cluster_size"],
                m.call_args.kwargs["min_repos"],
                m.call_args.kwargs["min_distinct_exprs"],
            ) == (7, 4, 6)
    finally:
        conn.close()

    data_dir = tmp_path / "data"
    (data_dir / "canonical").mkdir(parents=True)
    for fname in ("canonical_invariants.jsonl", "lean_bindings.jsonl"):
        (data_dir / "canonical" / fname).write_text("", encoding="utf-8")
    db_path = tmp_path / "cli.duckdb"
    init_db(db_path).close()

    with (
        patch("invariant_miner.harvest.cluster_predicates", return_value={"clusters": 0}) as m,
        patch("invariant_miner.harvest.export_snapshots"),
    ):
        rc = harvest_main(
            [
                "--stage",
                "cluster",
                "--db-out",
                str(db_path),
                "--data-dir",
                str(data_dir),
                "--cluster-algorithm",
                "leiden",
            ]
        )
        assert rc == 0
        assert (
            m.call_args.kwargs["min_cluster_size"],
            m.call_args.kwargs["min_repos"],
            m.call_args.kwargs["min_distinct_exprs"],
        ) == (5, 2, 3)

        rc = harvest_main(
            [
                "--stage",
                "cluster",
                "--db-out",
                str(db_path),
                "--data-dir",
                str(data_dir),
                "--cluster-algorithm",
                "leiden",
                "--min-cluster-size",
                "9",
                "--min-repos",
                "1",
                "--min-distinct-exprs",
                "5",
            ]
        )
        assert rc == 0
        assert (
            m.call_args.kwargs["min_cluster_size"],
            m.call_args.kwargs["min_repos"],
            m.call_args.kwargs["min_distinct_exprs"],
        ) == (9, 1, 5)

        rc = harvest_main(
            [
                "--stage",
                "cluster",
                "--db-out",
                str(db_path),
                "--data-dir",
                str(data_dir),
                "--cluster-algorithm",
                "hdbscan",
            ]
        )
        assert rc == 0
        assert (
            m.call_args.kwargs["min_cluster_size"],
            m.call_args.kwargs["min_repos"],
            m.call_args.kwargs["min_distinct_exprs"],
        ) == (12, 1, 1)


def _seed_persistent_fk_db(db_path: Path) -> None:
    conn = init_db(db_path)
    try:
        conn.execute(
            "INSERT INTO repos (repo_id, url, license) "
            "VALUES ('gh:a/b', 'https://github.com/a/b', 'MIT')"
        )
        conn.execute(
            """
            INSERT INTO mined_predicates (
                predicate_id, repo_id, file_path, source_kind, language,
                raw_expression, normalized_expr, embedding_model, embedding
            )
            VALUES
                ('p1', 'gh:a/b', 'src/a.rs', 'runtime_guard', 'Rust',
                 'a > 0', 'a > 0', 'prev-model', [1.0, 0.0]),
                ('p2', 'gh:a/b', 'src/b.rs', 'runtime_guard', 'Rust',
                 'b > 0', 'b > 0', 'prev-model', [0.0, 1.0])
            """
        )
        conn.execute(
            """
            INSERT INTO canonical_invariants (
                invariant_id, name, structural_pattern, summary, embedding_model, embedding
            )
            VALUES ('ci1', 'Positive', 'Bounded', 'Value is positive', 'prev-model', [1.0, 0.0])
            """
        )
        conn.execute(
            """
            INSERT INTO invariant_clusters (cluster_id, algorithm, label, member_count, centroid)
            VALUES ('cl1', 'hdbscan', 'Positive guards', 2, [0.7, 0.7])
            """
        )
        conn.execute(
            "INSERT INTO cluster_memberships VALUES ('cl1', 'p1', 0.9), ('cl1', 'p2', 0.8)"
        )
        conn.execute("INSERT INTO invariant_cluster_links VALUES ('ci1', 'cl1', 'curated')")
        conn.execute(
            "INSERT INTO lean_bindings "
            "VALUES ('lb1', 'ci1', 'Inv.Positive', 'pos_thm', 'theorem', true, 'ok')"
        )
    finally:
        conn.close()


def _snapshot_fk_state(db_path: Path) -> dict[str, object]:
    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        return {
            "bindings": conn.execute("SELECT * FROM lean_bindings ORDER BY binding_id").fetchall(),
            "memberships": conn.execute(
                "SELECT * FROM cluster_memberships ORDER BY cluster_id, predicate_id"
            ).fetchall(),
            "links": conn.execute(
                "SELECT * FROM invariant_cluster_links ORDER BY invariant_id, cluster_id"
            ).fetchall(),
            "pred_models": conn.execute(
                "SELECT predicate_id, embedding_model FROM mined_predicates ORDER BY predicate_id"
            ).fetchall(),
            "ci_models": conn.execute(
                "SELECT invariant_id, embedding_model FROM canonical_invariants ORDER BY invariant_id"
            ).fetchall(),
            "centroids": conn.execute(
                "SELECT cluster_id, centroid FROM invariant_clusters ORDER BY cluster_id"
            ).fetchall(),
        }
    finally:
        conn.close()


def test_embed_db_preserves_fk_tables_on_failures_and_updates(tmp_path: Path) -> None:
    """`embed_db` computes before deleting and rolls back + restores FK rows on write errors."""
    db_path = tmp_path / "persist.duckdb"
    _seed_persistent_fk_db(db_path)
    before = _snapshot_fk_state(db_path)

    class FailingFitProvider:
        model_name = "broken-fit"

        def fit_embed(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError(f"fit failed for {len(texts)} cards")

        def embed_query(self, text: str) -> list[float]:
            return [1.0, 0.0]

    conn = duckdb.connect(str(db_path))
    try:
        with pytest.raises(RuntimeError, match="fit failed"):
            embed_db(conn, provider=FailingFitProvider())
    finally:
        conn.close()
    assert _snapshot_fk_state(db_path) == before

    class FailingQueryProvider:
        model_name = "broken-query"

        def fit_embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.6, 0.8] for _ in texts]

        def embed_query(self, text: str) -> list[float]:
            raise RuntimeError("canonical embed failed")

    conn = duckdb.connect(str(db_path))
    try:
        with pytest.raises(RuntimeError, match="canonical embed failed"):
            embed_db(conn, provider=FailingQueryProvider())
    finally:
        conn.close()
    assert _snapshot_fk_state(db_path) == before

    class GoodProvider:
        model_name = "new-model"

        def fit_embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.6, 0.8] for _ in texts]

        def embed_query(self, text: str) -> list[float]:
            return [0.8, 0.6]

    # Simulate failure after predicate embeddings were staged, inside the write transaction.
    conn = duckdb.connect(str(db_path))
    try:
        with (
            patch(
                "invariant_miner.harvest.stage_update",
                side_effect=RuntimeError("simulated write error"),
            ),
            pytest.raises(RuntimeError, match="simulated write error"),
        ):
            embed_db(conn, provider=GoodProvider())
    finally:
        conn.close()
    assert _snapshot_fk_state(db_path) == before

    # Successful run updates models/centroids and keeps all FK rows intact across reopen.
    conn = duckdb.connect(str(db_path))
    try:
        stats = embed_db(conn, provider=GoodProvider())
    finally:
        conn.close()
    assert stats == {"embedded_predicates": 2, "embedded_canonicals": 1, "centroids": 1}
    after = _snapshot_fk_state(db_path)
    assert after["bindings"] == before["bindings"]
    assert after["memberships"] == before["memberships"]
    assert after["links"] == before["links"]
    assert after["pred_models"] == [("p1", "new-model"), ("p2", "new-model")]
    assert after["ci_models"] == [("ci1", "new-model")]


def test_embed_db_empty_predicates_leaves_lean_bindings_untouched() -> None:
    """When no predicates exist, `embed_db` returns zeros without mutating `lean_bindings`."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            "INSERT INTO canonical_invariants (invariant_id, name, structural_pattern, summary) "
            "VALUES ('ci1', 'Positive', 'Bounded', 's')"
        )
        conn.execute(
            "INSERT INTO lean_bindings "
            "VALUES ('lb1', 'ci1', 'Inv.Positive', 'pos_thm', 'theorem', true, 'ok')"
        )
        assert embed_db(conn) == {
            "embedded_predicates": 0,
            "embedded_canonicals": 0,
            "centroids": 0,
        }
        assert conn.execute("SELECT COUNT(*) FROM lean_bindings").fetchone() == (1,)
    finally:
        conn.close()
