"""Tests for normalizer, local LSA embeddings, HDBSCAN clustering, and linking."""

from invariant_miner.db import init_db
from invariant_miner.harvest import embed_and_cluster_db, insert_predicates
from invariant_miner.models import MinedPredicate
from invariant_miner.normalizer import enrich_predicate, normalize_expression


def test_normalizer_and_clustering_pipeline() -> None:
    """Normalizer, LSA embedding, HDBSCAN clustering, and canonical linking work end-to-end."""
    assert normalize_expression('assert balance >= 100 && tag == "usd"', "Rust") == (
        "[rust] assert balance >= <NUM> and tag == <STR>"
    )

    conn = init_db(":memory:")
    try:
        conn.execute(
            """
            INSERT INTO canonical_invariants (
                invariant_id, name, structural_pattern, domains, summary, when_to_use
            )
            VALUES (
                'ledger.non_negative_balances', 'Non-Negative', 'NonNegative',
                ['ledger'], 'Balances remain >= 0', ['balance', 'amount']
            );
            """
        )
        conn.execute(
            "INSERT INTO repos (repo_id, url, primary_lang, license) "
            "VALUES ('r1', 'https://github.com/ex/r1', 'Rust', 'MIT')"
        )
        preds = []
        for i in range(10):
            p = enrich_predicate(
                MinedPredicate(
                    predicate_id=f"p-bal-{i}",
                    repo_id="r1",
                    file_path=f"src/f{i}.rs",
                    line_start=i + 1,
                    line_end=i + 1,
                    source_kind="runtime_guard",
                    language="Rust",
                    raw_expression=f"assert!(account_balance >= transfer_amount + {i})",
                )
            )
            preds.append(p)
        for i in range(10):
            p = enrich_predicate(
                MinedPredicate(
                    predicate_id=f"p-nonce-{i}",
                    repo_id="r1",
                    file_path=f"src/n{i}.rs",
                    line_start=i + 1,
                    line_end=i + 1,
                    source_kind="runtime_guard",
                    language="Rust",
                    raw_expression=f"assert!(request_nonce > prev_nonce + {i})",
                )
            )
            preds.append(p)

        insert_predicates(conn, preds)
        stats = embed_and_cluster_db(conn, n_components=16, min_cluster_size=4)
        assert stats["embedded_predicates"] == 20
        assert stats["clusters"] >= 1
        assert stats["memberships"] > 0
    finally:
        conn.close()
