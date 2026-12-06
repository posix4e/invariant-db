"""Tests for deterministic DuckDB -> Markdown catalog exporter."""

from pathlib import Path

from invariant_miner.exporter import (
    DOMAIN_TITLES,
    export_catalog_clean,
    verify_catalog_up_to_date,
)
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"


def test_exporter_is_deterministic_and_verifiable(tmp_path: Path) -> None:
    """Exporting catalog twice produces identical files and `verify_catalog_up_to_date` passes."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        cat_dir = tmp_path / "catalog"
        summary = export_catalog_clean(conn, cat_dir)
        assert summary["patterns"] == 10
        assert (cat_dir / "README.md").is_file()
        assert (cat_dir / "patterns" / "conserved.md").is_file()
        assert (cat_dir / "domains" / "ledger.md").is_file()
        for dom in ("accounting", "pricing_slippage", "rate_limiting", "replay_security", "security"):
            assert dom in DOMAIN_TITLES
            domain_md = (cat_dir / "domains" / f"{dom}.md").read_text(encoding="utf-8")
            assert "`InvariantDB.Domains`" not in domain_md

        assert verify_catalog_up_to_date(conn, cat_dir) == []

        # Introduce drift and ensure verifier catches it
        (cat_dir / "README.md").write_text("# stale", encoding="utf-8")
        diffs = verify_catalog_up_to_date(conn, cat_dir)
        assert "README.md" in diffs
    finally:
        conn.close()
