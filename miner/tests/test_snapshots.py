"""Tests for deterministic JSONL/Parquet snapshot export and DB rebuild."""

from pathlib import Path

from invariant_miner.db import init_db
from invariant_miner.snapshots import export_snapshots, rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"


def test_seed_canonical_snapshots_rebuild_cleanly() -> None:
    """Seed files in data/canonical/ load into a fresh DB without errors."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM canonical_invariants").fetchone()
        assert cnt is not None and cnt[0] >= 10
        bindings = conn.execute("SELECT COUNT(*) FROM lean_bindings").fetchone()
        assert bindings is not None and bindings[0] >= 11
    finally:
        conn.close()


def test_export_and_rebuild_roundtrip(tmp_path: Path) -> None:
    """Exporting and rebuilding preserves non-embedding tables and optionally hydrates vectors."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            """
            INSERT INTO repos (repo_id, url, primary_lang, license, stars, domain_hint)
            VALUES ('r1', 'https://github.com/example/r1', 'Rust', 'MIT', 100, 'ledger');

            INSERT INTO mined_predicates (
                predicate_id, repo_id, commit_sha, file_path, line_start, line_end,
                source_kind, language, raw_expression, normalized_expr,
                variable_names, embedding_model, embedding
            )
            VALUES (
                'p1', 'r1', 'abc123', 'src/lib.rs', 10, 12,
                'runtime_guard', 'Rust', 'assert!(balance >= amount)',
                'ge(balance, amount)', ['balance', 'amount'], 'lsa-128', [0.5, 0.5]::FLOAT[]
            );

            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, summary, structural_hint,
                domain_hints, member_count, centroid
            )
            VALUES (
                'c1', 'hdbscan', 'Balance guard', 'Guards debit balance', 'NonNegative',
                ['ledger'], 1, [0.5, 0.5]::FLOAT[]
            );

            INSERT INTO cluster_memberships (cluster_id, predicate_id, confidence)
            VALUES ('c1', 'p1', 0.99);

            INSERT INTO canonical_invariants (
                invariant_id, name, structural_pattern, domains, summary,
                embedding_model, embedding
            )
            VALUES (
                'ledger.non_negative', 'Non-Negative', 'NonNegative', ['ledger'],
                'Non-exempt balances >= 0', 'lsa-128', [0.5, 0.5]::FLOAT[]
            );

            INSERT INTO invariant_cluster_links (invariant_id, cluster_id, support_notes)
            VALUES ('ledger.non_negative', 'c1', 'matched');

            INSERT INTO lean_bindings (
                binding_id, invariant_id, lean_module, lean_symbol, kind, verified_in_ci
            )
            VALUES (
                'b1', 'ledger.non_negative', 'InvariantDB.Core.Patterns', 'NonNegative', 'def', TRUE
            );
            """
        )

        git_dir = tmp_path / "data"
        emb_dir = tmp_path / "release_emb"
        export_snapshots(conn, data_dir=git_dir, embeddings_dir=emb_dir)
    finally:
        conn.close()

    # Rebuild without embeddings (simulating plain git clone)
    conn_offline = rebuild_db(":memory:", data_dir=git_dir)
    try:
        row = conn_offline.execute(
            "SELECT raw_expression, embedding FROM mined_predicates WHERE predicate_id = 'p1'"
        ).fetchone()
        assert row is not None
        assert row[0] == "assert!(balance >= amount)"
        assert row[1] is None
    finally:
        conn_offline.close()

    # Rebuild with embeddings hydrated
    conn_full = rebuild_db(":memory:", data_dir=git_dir, embeddings_dir=emb_dir)
    try:
        row = conn_full.execute(
            "SELECT embedding_model, embedding FROM mined_predicates WHERE predicate_id = 'p1'"
        ).fetchone()
        assert row is not None
        assert row[0] == "lsa-128"
        assert len(row[1]) == 2
    finally:
        conn_full.close()
