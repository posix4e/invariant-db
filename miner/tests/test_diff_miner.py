"""Tests for the bug-fix commit miner."""

import subprocess
from pathlib import Path

from invariant_miner.diff_miner import (
    added_line_ranges,
    is_fix_subject,
    mine_git_repo_bugfix_diffs,
    new_guards_between,
)


def test_fix_subject_filter() -> None:
    """Behavioural fixes are kept; lint, docs and test fixes are not."""
    assert is_fix_subject("Fix totalSupply overflow in ERC6909 _mint (#391)")
    assert is_fix_subject("fix(rpc): stop cancelled BAL replays")
    assert is_fix_subject("Avoid overflow when generating Duration values")
    assert not is_fix_subject("fix clippy warnings (#580)")
    assert not is_fix_subject("Fix typo in README")
    assert not is_fix_subject("Improve fn order to decrease fn call cost")
    assert not is_fix_subject("Add Arize tracing samples")


def test_added_line_ranges_ignores_new_and_deleted_files() -> None:
    """Only edits to pre-existing files count; created/deleted files are ignored."""
    diff = """diff --git a/src/ledger.rs b/src/ledger.rs
--- a/src/ledger.rs
+++ b/src/ledger.rs
@@ -10,0 +11,2 @@
+    assert!(reserved_amount <= account_balance);
+    let x = 1;
@@ -40 +42 @@
-    old();
+    new();
diff --git a/src/new.rs b/src/new.rs
--- /dev/null
+++ b/src/new.rs
@@ -0,0 +1,3 @@
+fn f() { assert!(a < b); }
diff --git a/src/gone.rs b/src/gone.rs
--- a/src/gone.rs
+++ /dev/null
@@ -1,2 +0,0 @@
-fn g() {}
"""
    assert added_line_ranges(diff) == {"src/ledger.rs": [(11, 12), (42, 42)]}


def test_new_guards_between_requires_added_line_and_absence_before() -> None:
    """A guard counts only if it sits on an added line and did not exist before the commit."""
    old = "fn f(a: u64, b: u64, r: u64, bal: u64) {\n    assert!(a <= b);\n    step();\n}\n"
    new = (
        "fn f(a: u64, b: u64, r: u64, bal: u64) {\n"
        "    assert!(a <= b);\n"
        "    assert!(r <= bal);\n"
        "    step();\n"
        "}\n"
    )
    common = {"repo_id": "r", "rel_path": "src/f.rs", "commit_sha": "c" * 40}
    preds = new_guards_between(old, new, [(3, 3)], **common)
    assert [(p.raw_expression, p.source_kind, p.line_start) for p in preds] == [
        ("assert!(r <= bal)", "bugfix_diff", 3)
    ]
    # the pre-existing guard is not reported even if its line is inside an added range
    assert new_guards_between(old, new, [(2, 2)], **common) == []
    # non-permissive repositories get the stripped form
    (stripped,) = new_guards_between(old, new, [(3, 3)], is_permissive=False, **common)
    assert stripped.raw_expression is None
    assert stripped.normalized_expr == "v1 <= v2"
    assert stripped.source_kind == "bugfix_diff"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_shallow_boundary_commit_is_not_mined(tmp_path: Path) -> None:
    """The oldest commit of a shallow clone shows its whole tree as added and must be skipped."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main", ".")
    src = origin / "src"
    src.mkdir()
    (src / "a.rs").write_text("fn f(a: u64, b: u64) {\n    assert!(a <= b);\n}\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-q", "-m", "initial import")
    (src / "a.rs").write_text(
        "fn f(a: u64, b: u64) {\n    assert!(a <= b);\n    assert!(b <= cap);\n}\n"
    )
    _git(origin, "add", ".")
    _git(origin, "commit", "-q", "-m", "fix: missing bounds check on b")
    (src / "a.rs").write_text(
        "fn f(a: u64, b: u64) {\n    assert!(a <= b);\n    assert!(b <= cap);\n    assert!(a + b <= total);\n}\n"
    )
    _git(origin, "add", ".")
    _git(origin, "commit", "-q", "-m", "fix overflow of a + b")

    full = mine_git_repo_bugfix_diffs(origin, repo_id="r")
    assert sorted(p.raw_expression for p in full) == [
        "assert!(a + b <= total)",
        "assert!(b <= cap)",
    ]

    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth=1", f"file://{origin}", str(shallow)],
        check=True,
        capture_output=True,
    )
    # depth=1: the only commit is the shallow boundary, so nothing may be attributed to it
    assert mine_git_repo_bugfix_diffs(shallow, repo_id="r") == []


def test_bugfix_diffs_honor_double_star_excludes(tmp_path: Path) -> None:
    """Top-level `lib/...` paths are excluded by `**/lib/**` in bug-fix diff mining."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", ".")
    (repo / "lib").mkdir()
    (repo / "lib" / "a.rs").write_text("fn f(a: u64, b: u64) {}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial import")
    (repo / "lib" / "a.rs").write_text("fn f(a: u64, b: u64) {\n    assert!(a <= b);\n}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "fix: check bounds")

    assert mine_git_repo_bugfix_diffs(repo, repo_id="r", exclude=("**/lib/**",)) == []


def test_bugfix_diffs_skip_vendor_dirs_and_generated_suffixes(tmp_path: Path) -> None:
    """`SKIP_DIRS` and `GENERATED_SUFFIXES` are skipped during bug-fix diff mining."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", ".")
    (repo / "vendor").mkdir()
    (repo / "src").mkdir()
    (repo / "vendor" / "dep.rs").write_text("fn f(a: u64, b: u64) {}\n")
    (repo / "src" / "api.pb.go").write_text("package src\nfunc f(a, b int) {}\n")
    (repo / "src" / "real.rs").write_text("fn f(a: u64, b: u64) {}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial import")

    (repo / "vendor" / "dep.rs").write_text("fn f(a: u64, b: u64) {\n    assert!(a <= b);\n}\n")
    (repo / "src" / "api.pb.go").write_text(
        "package src\nfunc f(a, b int) {\n\tif a > b { panic(\"x\") }\n}\n"
    )
    (repo / "src" / "real.rs").write_text("fn f(a: u64, b: u64) {\n    assert!(a < b);\n}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "fix: validate bounds")

    preds = mine_git_repo_bugfix_diffs(repo, repo_id="r")
    assert [(p.file_path, p.raw_expression) for p in preds] == [("src/real.rs", "assert!(a < b)")]
