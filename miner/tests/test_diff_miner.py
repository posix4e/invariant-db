"""Tests for bug-fix diff miner."""

from invariant_miner.diff_miner import extract_guards_from_diff


def test_extract_guards_from_diff_ignores_moved_lines_and_captures_new_guards() -> None:
    """Diff miner captures newly introduced guards and ignores reformatted/moved lines."""
    diff = """diff --git a/src/ledger.rs b/src/ledger.rs
--- a/src/ledger.rs
+++ b/src/ledger.rs
@@ -10,2 +10,4 @@
-    assert!(old_moved >= 0);
+    assert!(old_moved >= 0);
+    assert!(reserved_amount <= account_balance);
+    assert!(x != null);
"""
    preds = extract_guards_from_diff(
        diff, repo_id="r1", commit_sha="deadbeef", is_permissive=True
    )
    assert len(preds) == 1
    assert preds[0].source_kind == "bugfix_diff"
    assert preds[0].commit_sha == "deadbeef"
    assert preds[0].line_start == 11
    assert "reserved" in preds[0].variable_names
