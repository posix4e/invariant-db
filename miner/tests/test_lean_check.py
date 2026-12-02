"""Tests for DB-to-Lean symbol cross-validator."""

from pathlib import Path

from invariant_miner.lean_check import check_canonical_coverage, generate_bindings_check
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"


def test_generate_bindings_check_and_coverage(tmp_path: Path) -> None:
    """`generate_bindings_check` emits valid Lean #check module and all seeds have bindings."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        uncovered = check_canonical_coverage(conn)
        assert uncovered == []

        out_file = tmp_path / "BindingsCheck.lean"
        count = generate_bindings_check(conn, out_file)
        assert count >= 11
        content = out_file.read_text(encoding="utf-8")
        assert content.startswith("/- Auto-generated")
        assert "module\n" in content
        assert "public import InvariantDB.Domains.Ledger" in content
        assert "#check @InvariantDB.Domains.Ledger.ClosedLedgerSpec" in content
    finally:
        conn.close()
