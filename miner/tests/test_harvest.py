"""Tests for corpus manifest loading, file sampling, de-duplication, capping and licenses."""

import json
import subprocess
from pathlib import Path

from invariant_miner.extractors import is_excluded_path
from invariant_miner.harvest import (
    _ensure_repo_commit,
    _git_head_sha,
    dedupe_predicates,
    list_source_files,
    stratified_cap,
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
