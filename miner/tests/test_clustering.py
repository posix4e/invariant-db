"""Tests for normalizer, clustering synthesizer, dedupe, HDBSCAN/Leiden, and linking."""

from __future__ import annotations

import inspect

import numpy as np
import pytest

from invariant_miner.clustering import (
    DeterministicClusterSynthesizer,
    assign_to_existing_clusters,
    cluster_predicates_leiden,
    dedupe_for_clustering,
)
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


def test_synthesizer_large_cluster_ignores_stray_conserved_tokens() -> None:
    """Stray `total`/`net`/`sum` tokens in large clusters must not mislabel them `Conserved`."""
    synth = DeterministicClusterSynthesizer()

    # Large expected/actual/got cluster (300 members) with a few stray total/supply tokens
    expected_actual = synth.synthesize(
        member_vars=["expected"] * 295 + ["actual"] * 120 + ["got"] * 20 + ["total"] * 4 + ["net"],
        sample_exprs=["if actual != expected { return Err }"] * 6,
        source_kinds=["runtime_guard"] * 300,
    )
    assert expected_actual["structural_hint"] == "Bounded"
    assert expected_actual["label"].startswith("Unreviewed: Bounded guard on ")
    assert expected_actual["domain_hints"] == ["general"]

    # Large HTTP status cluster (250 members) with a single stray `net` and `sum`
    http_status = synth.synthesize(
        member_vars=["status"] * 245 + ["code"] * 240 + ["http"] * 235 + ["sum", "net", "owner"],
        sample_exprs=["if resp.StatusCode != http.StatusOK { return err }"] * 6,
        source_kinds=["runtime_guard"] * 250,
    )
    assert http_status["structural_hint"] == "Bounded"
    assert http_status["label"].startswith("Unreviewed:")
    assert http_status["domain_hints"] == ["workflow"]

    # Even if a direct caller passes a single source_kind entry, top token count scales the floor.
    short_kinds = synth.synthesize(
        member_vars=["expected", "actual"] * 80 + ["total"],
        sample_exprs=["assert actual == expected"],
        source_kinds=["runtime_guard"],
    )
    assert short_kinds["structural_hint"] == "Bounded"


def test_synthesizer_dominant_rule_beats_earlier_minority_rule() -> None:
    """Frequency-weighted scoring beats `_STRUCTURAL_RULES` order when a later cue dominates."""
    synth = DeterministicClusterSynthesizer()

    # Both `slot` (DisjointAlloc) and `total` (Conserved) exceed 10%, but `slot` dominates.
    slots = synth.synthesize(
        member_vars=["slot"] * 180 + ["block"] * 40 + ["total"] * 25,
        sample_exprs=["if slot >= max_slots { return Err }"] * 6,
        source_kinds=["runtime_guard"] * 200,
    )
    assert slots["structural_hint"] == "DisjointAlloc"
    assert slots["domain_hints"] == ["allocation"]

    # Genuine Conserved cluster still receives `Conserved`.
    supply = synth.synthesize(
        member_vars=["total"] * 80 + ["supply"] * 65 + ["sum"] * 30 + ["balance"] * 25,
        sample_exprs=["assert total_supply == sum(balances)"] * 6,
        source_kinds=["formal_spec"] * 100,
    )
    assert supply["structural_hint"] == "Conserved"
    assert supply["domain_hints"] == ["ledger"]


def test_synthesizer_domain_hints_frequency_ranking_and_whole_tokens() -> None:
    """Domain hints are ranked by frequency (not dict order), drop noise, and match whole tokens."""
    synth = DeterministicClusterSynthesizer()

    # 100-member cluster: storage (80) > workflow (40) > consensus (15); stray ledger (1) dropped.
    ranked = synth.synthesize(
        member_vars=["offset"] * 80 + ["status"] * 40 + ["epoch"] * 15 + ["balance"],
        sample_exprs=["assert offset >= prev_offset"] * 6,
        source_kinds=["runtime_guard"] * 100,
    )
    assert ranked["domain_hints"] == ["storage", "workflow", "consensus"]
    assert ranked["structural_hint"] == "Monotonic"

    # Domain ties break deterministically by DOMAIN_SIGNAL_KEYWORDS insertion order (`ledger` < `auth`).
    tied_doms = synth.synthesize(
        member_vars=["role"] * 5 + ["fee"] * 5,
        sample_exprs=["assert fee == role_fee"] * 5,
        source_kinds=["runtime_guard"] * 5,
    )
    assert tied_doms["domain_hints"] == ["ledger", "auth"]

    # Cap at 4 domain hints when 5+ domains meet the support floor.
    many_doms = synth.synthesize(
        member_vars=(
            ["offset"] * 6
            + ["quorum"] * 5
            + ["status"] * 4
            + ["quota"] * 3
            + ["rbac"] * 2
            + ["debit"] * 1
        ),
        sample_exprs=["assert ok"] * 6,
        source_kinds=["runtime_guard"] * 6,
    )
    assert many_doms["domain_hints"] == ["storage", "consensus", "workflow", "allocation"]

    # Substrings of identifiers never match word cues (only whole tokens).
    substrings = synth.synthesize(
        member_vars=["borrow_rate", "subtotal", "subnet", "non_owner"] * 20,
        sample_exprs=["assert borrow_rate == subtotal"] * 6,
        source_kinds=["runtime_guard"] * 20,
    )
    assert substrings["structural_hint"] == "Bounded"
    assert substrings["domain_hints"] == ["general"]


def test_synthesizer_small_clusters_operator_cues_and_ties() -> None:
    """Tiny clusters (1-5 members), operator cues, empty inputs, and ties behave cleanly."""
    synth = DeterministicClusterSynthesizer()

    # Empty fallback
    empty = synth.synthesize(member_vars=[], sample_exprs=[], source_kinds=[])
    assert empty["structural_hint"] == "Bounded"
    assert empty["domain_hints"] == ["general"]
    assert empty["label"] == "Unreviewed: Bounded guard on state fields"

    # 1-member Conserved
    single = synth.synthesize(
        member_vars=["total", "supply"],
        sample_exprs=["assert total == supply"],
        source_kinds=["runtime_guard"],
    )
    assert single["structural_hint"] == "Conserved"
    assert single["domain_hints"] == ["ledger"]

    # 1-member NonNegative via operator cue alone
    op_single = synth.synthesize(
        member_vars=["x"],
        sample_exprs=["assert x >= 0"],
        source_kinds=["runtime_guard"],
    )
    assert op_single["structural_hint"] == "NonNegative"

    # 3-member RoundTrip & 5-member Exclusive
    rt = synth.synthesize(
        member_vars=["encode", "decode", "payload"],
        sample_exprs=["assert decode(encode(payload)) == payload"] * 3,
        source_kinds=["property_test"] * 3,
    )
    assert rt["structural_hint"] == "RoundTrip"
    assert rt["domain_hints"] == ["storage"]

    excl = synth.synthesize(
        member_vars=["owner", "caller", "sender", "target", "msg"],
        sample_exprs=["require(owner == caller)"] * 5,
        source_kinds=["runtime_guard"] * 5,
    )
    assert excl["structural_hint"] == "Exclusive"
    assert excl["domain_hints"] == ["auth"]

    # 1/6 stray `> 0` sample is below the 25% operator floor; 2/6 crosses it.
    stray_op = synth.synthesize(
        member_vars=["count", "value"] * 50,
        sample_exprs=["assert count > 0"] + ["assert count == value"] * 5,
        source_kinds=["runtime_guard"] * 50,
    )
    assert stray_op["structural_hint"] == "Bounded"

    repeated_op = synth.synthesize(
        member_vars=["count", "value"] * 50,
        sample_exprs=["assert count > 0", "assert value >= 0"] + ["assert count == value"] * 4,
        source_kinds=["runtime_guard"] * 50,
    )
    assert repeated_op["structural_hint"] == "NonNegative"

    # Exact score tie breaks deterministically by `_STRUCTURAL_RULES` order (Conserved before Monotonic).
    tied = synth.synthesize(
        member_vars=["epoch", "total"] * 3,
        sample_exprs=["assert epoch == total"] * 3,
        source_kinds=["runtime_guard"] * 3,
    )
    assert tied["structural_hint"] == "Conserved"


def test_dedupe_for_clustering_adr7_variable_names_and_leiden_defaults() -> None:
    """`dedupe_for_clustering` stays backward-compatible and separates ADR-7 shapes via `variable_names`."""
    mat = np.array([[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]], dtype=np.float32)

    # Default (no variable_names): identical abstracted shapes collapse together.
    plain = dedupe_for_clustering(
        ["p1", "p2", "p3"],
        ["r1", "r2", "r3"],
        ["v1 < <NUM>", "v1 < <NUM>", "V1 < <NUM>"],
        mat,
    )
    assert plain.keys == ["v1 < <num>"]
    assert plain.member_groups == [[0, 1, 2]]

    # With variable_names: distinct identifier bags stay separate, identical bags still collapse.
    scoped = dedupe_for_clustering(
        ["p1", "p2", "p3"],
        ["r1", "r2", "r3"],
        ["v1 < <NUM>", "v1 < <NUM>", "V1 < <NUM>"],
        mat,
        variable_names=[["balance", "amount"], ["retry", "count"], ["Amount", "balance"]],
    )
    assert len(scoped.keys) == 2
    assert scoped.member_groups == [[0, 2], [1]]

    with pytest.raises(ValueError, match="variable_names length"):
        dedupe_for_clustering(["p1"], ["r1"], ["v1 < <NUM>"], mat[:1], variable_names=[])

    # Confirm cluster_predicates_leiden preserves its documented cross-repo noise gating defaults.
    sig = inspect.signature(cluster_predicates_leiden)
    assert sig.parameters["min_cluster_size"].default == 5
    assert sig.parameters["min_repos"].default == 2
    assert sig.parameters["min_distinct_exprs"].default == 3


def test_assign_to_existing_clusters_dimension_validation_and_id_stability() -> None:
    """`assign_to_existing_clusters` raises clear ValueError on mismatched dims and keeps IDs/centroids."""
    pytest.importorskip("hnswlib")

    conn = init_db(":memory:")
    try:
        conn.execute(
            "INSERT INTO repos (repo_id, url, license) "
            "VALUES ('gh:a/b', 'https://github.com/a/b', 'MIT')"
        )
        orig_centroid = [1.0, 0.0, 0.0, 0.0]
        conn.execute(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, structural_hint, domain_hints, member_count, centroid
            )
            VALUES ('cluster:fixed123', 'leiden', 'Unreviewed: Bounded guard on x',
                    'Bounded', ['general'], 5, ?)
            """,
            [orig_centroid],
        )
        conn.execute(
            """
            INSERT INTO mined_predicates (
                predicate_id, repo_id, file_path, source_kind, language,
                raw_expression, normalized_expr, variable_names, embedding_model, embedding
            )
            VALUES ('p_bad_dim', 'gh:a/b', 'src/a.rs', 'runtime_guard', 'Rust',
                    'x < 10', 'x < <NUM>', ['x'], 'other-model', [1.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            """
        )

        # Stored centroid dim (4) vs unclustered predicate dim (6)
        with pytest.raises(ValueError, match="Embedding dimension mismatch.*4.*6"):
            assign_to_existing_clusters(conn, assign_threshold=0.85)
        assert conn.execute("SELECT COUNT(*) FROM cluster_memberships").fetchone() == (0,)
        assert conn.execute(
            "SELECT member_count FROM invariant_clusters WHERE cluster_id = 'cluster:fixed123'"
        ).fetchone() == (5,)

        # Ragged unclustered embeddings (4 and 6)
        conn.execute(
            """
            INSERT INTO mined_predicates (
                predicate_id, repo_id, file_path, source_kind, language,
                raw_expression, normalized_expr, variable_names, embedding_model, embedding
            )
            VALUES ('p_good_dim', 'gh:a/b', 'src/b.rs', 'runtime_guard', 'Rust',
                    'y < 10', 'y < <NUM>', ['y'], 'test-model', [0.99, 0.14, 0.0, 0.0])
            """
        )
        with pytest.raises(ValueError, match="Inconsistent unclustered predicate embedding"):
            assign_to_existing_clusters(conn, assign_threshold=0.85)

        # Remove mismatched predicate -> valid assignment preserves cluster_id and centroid
        conn.execute("DELETE FROM mined_predicates WHERE predicate_id = 'p_bad_dim'")
        result = assign_to_existing_clusters(conn, assign_threshold=0.85)
        assert result == {"assigned": 1, "unassigned": 0}
        row = conn.execute(
            "SELECT cluster_id, member_count, centroid FROM invariant_clusters"
        ).fetchone()
        assert row is not None
        assert row[0] == "cluster:fixed123"
        assert row[1] == 6
        assert np.allclose(row[2], orig_centroid)

        # Ragged stored centroids (4 and 2)
        conn.execute(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, structural_hint, domain_hints, member_count, centroid
            )
            VALUES ('cluster:ragged', 'leiden', 'Unreviewed: Bounded guard on z',
                    'Bounded', ['general'], 2, [1.0, 0.0])
            """
        )
        conn.execute(
            """
            INSERT INTO mined_predicates (
                predicate_id, repo_id, file_path, source_kind, language,
                raw_expression, normalized_expr, variable_names, embedding_model, embedding
            )
            VALUES ('p_next', 'gh:a/b', 'src/c.rs', 'runtime_guard', 'Rust',
                    'z < 10', 'z < <NUM>', ['z'], 'test-model', [1.0, 0.0, 0.0, 0.0])
            """
        )
        with pytest.raises(ValueError, match="Inconsistent stored cluster centroid dimensions"):
            assign_to_existing_clusters(conn, assign_threshold=0.85)

        # Empty centroid (dim 0)
        conn.execute("DELETE FROM cluster_memberships")
        conn.execute("DELETE FROM invariant_clusters")
        conn.execute(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, structural_hint, domain_hints, member_count, centroid
            )
            VALUES ('cluster:empty', 'leiden', 'Unreviewed: Bounded guard on z',
                    'Bounded', ['general'], 2, [])
            """
        )
        with pytest.raises(ValueError, match="cannot be empty"):
            assign_to_existing_clusters(conn, assign_threshold=0.85)
    finally:
        conn.close()


def test_leiden_disambiguates_adr7_abstracted_shapes() -> None:
    """`cluster_predicates_leiden` does not collapse ADR-7 rows with different identifier bags."""
    pytest.importorskip("hnswlib")
    pytest.importorskip("igraph")
    pytest.importorskip("leidenalg")

    conn = init_db(":memory:")
    try:
        conn.execute(
            "INSERT INTO repos (repo_id, url, license) "
            "VALUES ('gh:np/a', 'https://github.com/np/a', 'GPL-3.0')"
        )
        rows = [
            ("adr7_1", ["amount", "balance"], [1.0, 0.0]),
            ("adr7_2", ["balance", "amount"], [1.0, 0.0]),
            ("adr7_3", ["retry", "count"], [0.0, 1.0]),
        ]
        for pid, vnames, vec in rows:
            conn.execute(
                """
                INSERT INTO mined_predicates (
                    predicate_id, repo_id, file_path, source_kind, language,
                    raw_expression, normalized_expr, variable_names, embedding_model, embedding
                )
                VALUES (?, 'gh:np/a', 'src/a.rs', 'runtime_guard', 'Rust',
                        NULL, 'v1 < <NUM>', ?, 'test', ?)
                """,
                [pid, vnames, vec],
            )
        stats = cluster_predicates_leiden(conn, min_cluster_size=5)
        assert stats["predicates"] == 3
        assert stats["unique_signatures"] == 2
    finally:
        conn.close()
