"""Tests for hybrid Autogram + BM25 + vector retrieval and VSS materialization."""

from pathlib import Path

from invariant_miner.query import extract_code_signals, hybrid_query, materialize_vss_table
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"


def test_extract_code_signals_splits_identifiers_and_detects_domains() -> None:
    """Autogram extractor extracts snake/camel tokens and infers domain hints."""
    snippet = """
    fn transferFunds(fromBalance: u64, debitAmount: u64, tenant_id: &str) {
        assert!(fromBalance >= debitAmount);
    }
    """
    sig = extract_code_signals(snippet)
    assert "balance" in sig["tokens"]
    assert "amount" in sig["tokens"]
    assert "tenant" in sig["tokens"]
    assert "ledger" in sig["domain_hints"]
    assert "auth" in sig["domain_hints"]


def test_hybrid_query_and_vss_materialization(tmp_path: Path) -> None:
    """Hybrid query retrieves across Tier 1 and Tier 2 and VSS projection builds cleanly."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        # DuckDB blocks UPDATE on PKs referenced by child FKs; verify via temp export + hydrate
        # or test with a fresh DB before child rows exist. Here we hydrate via Parquet.
        emb_dir = tmp_path / "emb"
        emb_dir.mkdir()
        conn.execute(
            f"""
            COPY (
                SELECT
                    invariant_id,
                    'test' AS embedding_model,
                    CASE
                        WHEN invariant_id = 'ledger.conserved_total_supply'
                        THEN [1.0, 0.0, 0.0]::FLOAT[]
                        ELSE [0.0, 1.0, 0.0]::FLOAT[]
                    END AS embedding
                FROM canonical_invariants
            ) TO '{emb_dir}/canonical_invariant_embeddings.parquet' (FORMAT PARQUET);
            """
        )
    finally:
        conn.close()

    conn = rebuild_db(":memory:", data_dir=DATA_DIR, embeddings_dir=emb_dir)
    try:
        conn.execute(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, summary, structural_hint,
                domain_hints, member_count, centroid
            )
            VALUES (
                'cluster.replay_nonce', 'hdbscan', 'Monotonic replay nonce guard',
                'Rejects requests where nonce <= last_seen_nonce to prevent replay attacks.',
                'Monotonic', ['auth', 'security'], 47, [0.9, 0.1, 0.0]::FLOAT[]
            );
            """
        )

        # Hybrid text-only query on ledger transfer
        ledger_hits = hybrid_query(
            conn,
            "fn transfer(from_balance: u64, to_balance: u64, amount: u64)",
            limit=5,
        )
        assert len(ledger_hits) > 0
        top_ids = [h["id"] for h in ledger_hits[:3]]
        assert "ledger.conserved_total_supply" in top_ids or "ledger.non_negative_balances" in top_ids

        # Hybrid query including vector embedding surfaces both Tier 1 and Tier 2 unmapped cluster
        vec_hits = hybrid_query(
            conn,
            "check_replay_nonce(nonce, last_seen_nonce)",
            query_embedding=[0.95, 0.05, 0.0],
            limit=5,
        )
        assert any(h["tier"] == "empirical_cluster" and h["id"] == "cluster.replay_nonce" for h in vec_hits)

        # Materialize fixed-size FLOAT[3] projection table
        vss_info = materialize_vss_table(conn, "canonical_invariants", dim=3, create_hnsw=False)
        assert vss_info["dim"] == 3
        assert vss_info["row_count"] >= 10
    finally:
        conn.close()
