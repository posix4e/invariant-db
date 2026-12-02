"""Tests for static GitHub Pages bundle builder (`site_builder`)."""

import json
from pathlib import Path

from invariant_miner.site_builder import build_site
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_build_site_generates_complete_bundle_and_data_json(tmp_path: Path) -> None:
    """`build_site` produces valid HTML/CSS/JS, .nojekyll, and accurate DuckDB data.json."""
    conn = rebuild_db(":memory:", data_dir=REPO_ROOT / "data")
    try:
        out_dir = tmp_path / "_site"
        summary = build_site(
            conn,
            out_dir=out_dir,
            web_dir=REPO_ROOT / "web",
            lean_dir=REPO_ROOT / "lean",
            data_dir=REPO_ROOT / "data",
            fixtures_path=REPO_ROOT / "benchmarks" / "fixtures.json",
        )
        assert summary["canonical_invariants"] == 20
        assert summary["unmapped_clusters"] == 51
        assert summary["mined_predicates"] == 10040

        for fname in ("index.html", "styles.css", "app.js", "data.json", ".nojekyll"):
            assert (out_dir / fname).is_file(), f"Missing {fname}"

        payload = json.loads((out_dir / "data.json").read_text(encoding="utf-8"))
        assert payload["summary"]["repos"] == 57
        assert payload["summary"]["total_clusters"] == 251
        assert payload["summary"]["linked_clusters"] == 78
        assert payload["summary"]["noise_clusters"] == 122
        assert payload["summary"]["lean_bindings"] == 36
        assert payload["benchmark"]["methods"]["full_hybrid"]["recall@1"] == 1.0

        # Ensure Lean snippets were embedded for canonical templates
        ledger_item = next(
            x for x in payload["canonical_invariants"] if x["id"] == "ledger.conserved_total_supply"
        )
        assert any(t["snippet"] for t in ledger_item["lean_templates"])
    finally:
        conn.close()
